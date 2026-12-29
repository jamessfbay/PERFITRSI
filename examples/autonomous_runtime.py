"""Synthesize routing terms from failures, then remove false matches after rollback."""
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_rsi import verified_native
from runtime_host import HostLedger, call, drive_once


def phrases(text):
    words = text.split()
    return {" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}


class Router(HostLedger):
    simulated = True
    history = {"lost-1": "invoice charge", "lost-2": "account charge"}
    outcomes = {}

    def propose(self, job):
        # This simulated adapter may inspect labeled failures and closed
        # canaries. It has no access to future evaluation labels.
        if job["generator"]["protocol"] != "ticket-phrases/v1":
            raise ValueError("unexpected proposal protocol")
        errors = (job["prior_outcome"] or {}).get("regressed_cases") or []
        negatives = set().union(*(phrases(self.outcomes[k]) for k in errors))
        positives = [phrases(v) for v in self.history.values()]
        terms = []
        while positives:
            vocabulary = set.union(*positives) - negatives
            if not vocabulary:
                raise ValueError("need new labeled examples")
            best = min(vocabulary, key=lambda term: (-sum(term in item for item in positives), len(term), term))
            terms.append(best)
            positives = [item for item in positives if best not in item]
        return dict(on=["failure", "regression"], family="phrase-cover", patch={"terms": terms},
                    goal="Recover billing tickets using phrases from labeled failures.",
                    falsifier="Reject if routing utility or a channel guard fails.")

    def freeze(self, job):
        return {"snapshot": job["job_id"]}

    def pairs(self, job, frozen, scenario):
        terms = job["candidate"]["patch"]["terms"]
        if not terms or any(not isinstance(term, str) or not term.strip() for term in terms):
            raise ValueError("invalid rule")
        rows = []
        for i in range(80):
            case = f"{job['job_id']}-{i}"
            billing = i < 48
            text = ("invoice charge" if i % 2 else "account charge") if billing else "device offline"
            if job["action"] == "observed" and not billing:
                text = "device cannot charge"
                self.outcomes[case] = text
            chosen = any(t in phrases(text) for t in terms)
            row = dict(case_id=case, execution_id=case, snapshot_id=frozen["snapshot"],
                       group="chat" if i % 2 else "email")
            for arm, version, correct in (("baseline", job["baseline"], not billing),
                                          ("candidate", job["candidate"]["version"], chosen == billing)):
                row[arm] = dict(strategy_version=version, evidence_id=case + arm,
                                utility=[.9, 1, .95] if correct else [0, .1, .05],
                                judge_version="simulated/v1", latency_ms=10, cost=1,
                                policy_violations=0, contract_passed=True)
            rows.append(row)
        return rows


def run(binary, folder):
    scope = dict(tenant="demo", project="adaptive-router", profile="ticket-utility/v1")
    db = folder / "state.db"
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))

    def send(op, token=host, **fields):
        return call(binary, db, scope, op, token, **fields)

    with patch.dict(os.environ, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer):
        send("init", owner, simulated=True, owner="operator", baseline="general", budget=8, max_stalled=3,
             canary_percent=5, window_seconds=1, metrics=dict(primary="utility", protected={}),
             policy=dict(measurement=dict(repeats=3, judge_version="simulated/v1", latency_metric="latency_ms",
                                          groups=["chat", "email"], min_group_pairs=20)),
             generator=dict(kind="adapter", protocol="ticket-phrases/v1"), limits=dict(patch_keys=["terms"]))
    adapter = Router(folder / "effects.db", scope)
    adapter.register("general", "demo-epoch")
    send("bind", active="general", simulated=True, canary=None, epoch="demo-epoch")
    for key in adapter.history:
        send("signal", signal=dict(event_id=key, evidence_id=key, kind="failure", version="general", case_id=key))
    proposals, phases = [], []
    for _ in range(24):
        state = drive_once(send, adapter)["state"]
        phase = state["phase"]
        phases.append(phase)
        if phase == "freeze":
            proposals.append(state["candidate"]["patch"])
        if phase == "approval" and state["simulated"]:
            send("approve", reviewer, reviewer="release-reviewer", binding=state["approval"]["binding"])
        if phase == "observe":
            time.sleep(max(0, state["due"] - time.time()) + .05)
        if phase == "idle" and not state["pending"]:
            break
    actual = adapter.binding()[1]
    paid = adapter.paid()
    adapter.db.close()
    if ("rollback" not in phases or "promote" not in phases or len(proposals) != 2
            or proposals[0] == proposals[1] or actual["active"] != state["candidate"]["version"]
            or state["spent"] != paid or paid != 6):
        raise RuntimeError(phases)
    return dict(simulated=True, proposals=proposals, paid_jobs=paid, phases=phases,
                review=state["review"]["review"]["score_diagnostics"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(run(verified_native(sys.argv[1]), Path(directory)), indent=2))

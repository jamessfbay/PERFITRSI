"""Standalone support routing client and executable adapter for the Rust runtime."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
from native_rsi import verified_native
from runtime_host import HostLedger, call

CONFIG = json.loads(HERE.with_name("support-runtime.json").read_text())
SCOPE = {name: CONFIG[name] for name in ("tenant", "project", "profile")}


class SupportHost(HostLedger):
    simulated = True

    def freeze(self, request):
        return {"snapshot": "ticket-panel-" + request["job_id"]}

    def pairs(self, request, frozen, scenario):
        # The canary mix includes technical requests containing the word "charge".
        tickets = [("refund please", "billing")] * 8 + [("login failed", "technical")] * 8
        if request["action"] == "observed":
            tickets += [("device will not charge", "technical")] * 24
        else:
            tickets += [("invoice charge", "billing")] * 24
        results = []
        terms = request["candidate"]["patch"]["billing_terms"]
        for index, (text, expected) in enumerate(tickets):
            key = f"{request['job_id']}/{index}"
            choice = "billing" if any(term in text for term in terms) else "technical"
            row = dict(case_id=str(index), snapshot_id=frozen["snapshot"], execution_id=key)
            for arm, version, decision in (("baseline", request["baseline"], "technical"),
                                           ("candidate", request["candidate"]["version"], choice)):
                row[arm] = dict(strategy_version=version, evidence_id=key + "/" + arm,
                                correct_route=decision == expected, transfer_count=int(decision != expected),
                                coverage=1, contract_passed=True, policy_violations=0, cost=1)
            results.append(row)
        return results


def adapter(database):
    if any(key in os.environ for key in ("RSI_TOKEN", "RSI_HOST_TOKEN", "RSI_REVIEW_TOKEN")):
        raise RuntimeError("adapter received a runtime credential")
    host = SupportHost(database, SCOPE)
    request = json.load(sys.stdin)
    receipt = host.execute(request)
    print(json.dumps(receipt if receipt is not None else {"absent": request["job_id"]}))


def run(binary, directory):
    binary = verified_native(binary)
    database = directory / "runtime.db"
    effects = directory / "adapter.db"
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))

    def send(op, token=host, **fields):
        return call(binary, database, SCOPE, op, token, **fields)["state"]

    with patch.dict(os.environ, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer):
        call(binary, database, SCOPE, "init", owner,
             **{k: v for k, v in CONFIG.items() if k not in SCOPE and k != "op"})
    ledger = SupportHost(effects, SCOPE)
    registration = ledger.register(CONFIG["baseline"], secrets.token_hex(16))
    send("bind", active=registration["active"], epoch=registration["epoch"], simulated=True, canary=None)
    send("signal", signal=dict(event_id="event-1", evidence_id="case-1", case_id="ticket-1",
                               kind="misrouted_ticket", version=CONFIG["baseline"]))
    worker = [binary, "worker", "--once", database, SCOPE["tenant"], SCOPE["project"],
              SCOPE["profile"], sys.executable, HERE, "--adapter", effects]
    track = []
    for _ in range(20):
        subprocess.run(worker, env=dict(os.environ, RSI_TOKEN=host), stdout=subprocess.PIPE, check=True)
        state = send("status")
        track.append(state["phase"])
        if state["phase"] == "approval":
            # Independent test credential restricted to this simulated project.
            if not state["simulated"]:
                raise RuntimeError("demo requires an isolated simulation")
            send("approve", reviewer, reviewer="release-reviewer", binding=state["approval"]["binding"])
        elif state["phase"] == "observe":
            time.sleep(max(0, state["due"] - time.time()) + 0.05)
        elif state["phase"] == "idle" and not state["pending"]:
            break
    actual = ledger.binding()[1]
    paid = ledger.paid()
    ledger.db.close()
    if ("rollback" not in track or state["round"] != 2 or state["phase"] != "idle"
            or actual["active"] != state["candidate"]["version"] or actual["canary"] is not None
            or paid != state["spent"] or paid != 4):
        raise RuntimeError(f"unexpected rollout history {track}")
    return dict(**SCOPE, simulated=True, phases=track, rounds=state["round"], paid_jobs=paid,
                active=actual["active"], patch=state["candidate"]["patch"],
                online_counts=state["review"]["review"]["score_diagnostics"]["counts"])


if __name__ == "__main__":
    if sys.argv[1] == "--adapter":
        adapter(sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as root:
            print(json.dumps(run(Path(sys.argv[1]).resolve(), Path(root)), indent=2))

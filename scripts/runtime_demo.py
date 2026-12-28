"""Exercise the Rust runtime across independent processes and an isolated host database."""
import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from unittest.mock import patch

from runtime_host import SimulatedHost, call, drive_once

BI = "bi-handoff/v1"
CTO = "ctoloop-repair/v1"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Fixture:
    def __init__(self, binary, root, profile=BI, tenant="demo", budget=6, bi=None, cto=None, host=None):
        self.binary = binary
        self.scope = dict(tenant=tenant, profile=profile)
        self.path = root / "runtime.db"
        self.host_path = root / "host.db"
        self.host = host or SimulatedHost(self.host_path, self.scope, bi=bi, cto=cto)
        self.owner, self.worker, self.reviewer = (secrets.token_hex(32) for _ in range(3))
        with patch.dict(os.environ, RSI_HOST_TOKEN=self.worker, RSI_REVIEW_TOKEN=self.reviewer):
            self.send("init", self.owner, simulated=self.host.simulated, owner="operator", budget=budget,
                      canary_percent=5, window_seconds=1, max_stalled=2)

    def send(self, op, token=None, **fields):
        return call(self.binary, self.path, self.scope, op, token or self.worker, **fields)

    def takeover(self):
        signal = dict(event_id="nox-1", case_id="failure-1", kind="failure", version="A", evidence_id="e-1")
        self.send("signal", signal=signal)
        require(self.send("tick")["dispatch"] is None, "observer dispatched")
        manifest = self.host.fence(1, nox_ids=["nox-old"])
        fenced = self.send("fence", manifest=manifest)["state"]
        self.send("takeover", self.owner, sha256=fenced["handover"]["sha256"])
        self.send("signal", signal=signal)
        self.send("signal", signal=dict(signal, event_id="nox-old", evidence_id="old", case_id="old"))
        require(len(self.send("status")["state"]["pending"]) == 1, "NOX event counted twice")

    def approve(self):
        binding = self.send("status")["state"]["approval"]["binding"]
        return self.send("approve", self.reviewer, reviewer="simulated-release-reviewer", binding=binding)

    def step(self, scenario="pass"):
        return drive_once(self.send, self.host, scenario)["state"]


def demonstrate(binary, root, profile=BI, bi=None, cto=None, success=False):
    f = Fixture(binary, root, profile, bi=bi, cto=cto)
    f.takeover()
    require(f.step()["phase"] == "replay", "snapshot failed")
    job = f.send("tick")["dispatch"]
    require(f.send("tick")["dispatch"] is None, "lease duplicated")
    first = f.host.execute(job)
    require(first == f.host.execute(job) and f.host.paid() == 1, "duplicate billing")
    f.send("receipt", receipt=first)
    state = f.send("receipt", receipt=first)["state"]
    if bi:
        require(state["phase"] == "evidence", "BI archive must stay offline")
        f.host.db.close()
        return {"profile": profile, "phase": state["phase"], "active": state["confirmed"]["active"],
                "counts": state["review"]["review"]["score_diagnostics"]["counts"],
                "verdict": state["review"]["review"]["verdict"]}
    require(state["phase"] == "shadow", "replay must lead to shadow")
    state = f.step()
    require(state["phase"] == "approval" and f.send("tick")["dispatch"] is None, "review bypass")
    f.approve()
    canary = f.step()
    require(canary["phase"] == "observe", "canary missing")
    time.sleep(max(0, canary["due"] - time.time()) + 0.05)
    outcome = f.step("pass" if success else "regress")
    summary = {"profile": profile, "simulated": True, "duplicate_deliveries": 1,
               "paid_jobs": f.host.paid(), "reserved_units": outcome["spent"],
               "offline_verdict": state["review"]["review"]["verdict"],
               "online_verdict": outcome["review"]["review"]["verdict"]}
    require(f.host.paid() == outcome["spent"] == 2, "unexpected charges")
    if success:
        require(outcome["phase"] == "promote", "positive observation failed")
        active = f.step()["baseline"]
        require(active == canary["candidate"]["version"], "release not confirmed")
        f.host.db.close()
        return dict(summary, active=active)
    require(outcome["phase"] == "rollback", "regression failed to trigger rollback")
    rollback = f.send("tick")["dispatch"]
    f.host.execute(rollback)  # Drop the receipt after the host transaction commits.
    f.host.db.close()
    f.host = SimulatedHost(f.host_path, f.scope)
    pending = f.send("status")["state"]
    require(pending["phase"] == "rollback" and pending["confirmed"]["canary"],
            "rollback assumed without host confirmation")
    recovered = drive_once(f.send, f.host, reconcile=True)["state"]
    require(recovered["confirmed"]["active"] == "A" and recovered["confirmed"]["canary"] is None,
            "missing host readback")
    following = f.step()
    require(following["round"] == 2 and following["candidate"]["patch"] != canary["candidate"]["patch"]
            and following["candidate"]["prior_outcome"]["regressed_cases"], "missing feedback")
    paid_after_restart = f.host.paid()
    f.host.db.close()
    return dict(summary, dropped_rollback_receipt=True, recovered=recovered["confirmed"],
                prior_patch=canary["candidate"]["patch"], next_patch=following["candidate"]["patch"],
                next_round=following["round"], paid_after_restart=paid_after_restart)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--bi", type=Path, help="BI checkout with app.handoff_replay for archive-only verification")
    parser.add_argument("--cto", type=Path, help="CTOLoopRust checkout to check the bounded config patch")
    parser.add_argument("--profile", choices=[BI, CTO], default=BI)
    parser.add_argument("--success", action="store_true")
    args = parser.parse_args()
    if args.bi and args.cto:
        parser.error("choose one host")
    with tempfile.TemporaryDirectory() as directory:
        profile = CTO if args.cto else BI if args.bi else args.profile
        print(json.dumps(demonstrate(args.binary, Path(directory), profile, args.bi, args.cto, args.success), indent=2))

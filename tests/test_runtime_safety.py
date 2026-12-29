"""Fault injection against the compiled binary and disposable SQLite databases."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from runtime_demo import Fixture
from runtime_host import call
from runtime_adapters import simulated_pairs

BINARY = Path(os.environ.get("RSI_NATIVE_BIN", ROOT / "target/release/rsi")).resolve()


@unittest.skipUnless(BINARY.exists(), "build the release binary first")
class RuntimeSafetyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.f = Fixture(BINARY, self.root)
        self.addCleanup(self.f.host.db.close)
        self.f.takeover()

    def configure(self, **fields):
        return self.f.send("configure", self.f.owner, **fields)["state"]

    def mutate_state(self, **changes):
        db = sqlite3.connect(self.f.path)
        with db:
            state = json.loads(db.execute("SELECT state FROM scopes").fetchone()[0])
            db.execute("UPDATE scopes SET state=?", [json.dumps(dict(state, **changes))])
        db.close()

    def canary(self, **limits):
        f = self.f
        self.configure(window_seconds=180, limits=limits)
        self.assertEqual(f.step()["phase"], "replay")
        self.assertEqual(f.step()["phase"], "shadow")
        state = f.step()
        self.assertEqual(state["review"]["review"]["admission"]["alpha"], .025)
        with self.assertRaises(ValueError):
            f.send("approve", f.reviewer, reviewer="impersonated", binding=state["approval"]["binding"])
        f.approve()
        state = f.step()
        self.assertEqual(state["phase"], "observe")
        fields = {k: state[k] for k in ("epoch", "baseline", "canary_percent", "snapshot")}
        fields.update(window_start=state["due"] - state["window_seconds"],
                      version=state["candidate"]["version"], look_id="early")
        pairs = simulated_pairs(dict(state, action="observed", job_id="live"), "regress")
        return fields, pairs[20:] + pairs[:20]

    def test_signal_identity_queue_and_redaction(self):
        f = self.f
        self.configure(limits=dict(max_pending=2, batch_size=1))
        signal = dict(event_id="x", case_id="p", version="A", kind="cost",
                      evidence_id="paid", private_note="SECRET-CUSTOMER")
        f.send("signal", signal=dict(signal, version="stale"))
        state = f.send("signal", signal=signal)["state"]
        self.assertEqual(len(state["pending"]), 2)
        self.assertEqual(state, f.send("signal", signal=signal)["state"])
        with self.assertRaisesRegex(ValueError, "conflicting event"):
            f.send("signal", signal=dict(signal, private_note="changed"))
        extra = dict(signal, event_id="new", case_id="other", evidence_id="next")
        with self.assertRaisesRegex(ValueError, "queue full"):
            f.send("signal", signal=extra)
        job = f.send("tick")["dispatch"]
        self.assertEqual([s["event_id"] for s in job["candidate"]["target_failures"]], ["nox-1"])
        self.assertEqual(len(f.send("signal", signal=extra)["state"]["pending"]), 2)
        self.assertNotIn("SECRET-CUSTOMER", json.dumps(f.send("audit")))

    def test_early_harm_rollback_escalation_and_readback(self):
        f = self.f
        fields, pairs = self.canary()
        first = f.send("monitor", **fields, pairs=pairs[:4])["state"]
        self.assertEqual(first["phase"], "observe")
        self.assertEqual(first, f.send("monitor", **fields, pairs=pairs[:4])["state"])
        fields["look_id"] = "second"
        with self.assertRaisesRegex(ValueError, "changed prior"):
            f.send("monitor", **fields, pairs=pairs[1:12])
        state = f.send("monitor", **fields, pairs=pairs[:12])["state"]
        self.assertLess(time.time(), state["due"])
        self.assertEqual(state["phase"], "rollback")
        self.assertAlmostEqual(state["monitor"]["p_harm"], 1 / 4096)
        rollback = f.send("tick")["dispatch"]
        f.host.execute(rollback)
        self.mutate_state(rollback_deadline=1)
        stalled = f.send("tick")
        self.assertEqual(stalled["next"], "operator_reconciliation")
        self.assertIsNone(stalled["dispatch"])
        self.assertTrue(f.send("health")["health"]["rollback_overdue"])
        receipt = f.host.execute(f.send("lookup")["dispatch"])
        restored = f.send("receipt", receipt=receipt)["state"]
        self.assertFalse(restored["escalated"])
        self.assertIsNone(restored["confirmed"]["canary"])
        self.assertEqual(f.host.paid(), 2)

    def test_good_look_never_promotes_and_final_prefix_is_counted_once(self):
        fields, pairs = self.canary()
        for pair in pairs:
            pair["candidate"]["correct_handoff"] = True
            pair["baseline"]["correct_handoff"] = False
        seen = self.f.send("monitor", **fields, pairs=pairs[:20])["state"]
        self.assertEqual(seen["phase"], "observe")
        # Advance a disposable scope to the final read without sleeping three minutes.
        self.mutate_state(due=int(time.time()), window_seconds=1)
        job = self.f.send("tick")["dispatch"]
        reply = self.f.host.execute(job)
        reply["pairs"] = pairs
        state = self.f.send("receipt", receipt=reply)["state"]
        self.assertEqual(state["phase"], "promote")
        self.assertEqual(state["review"]["review"]["paired"]["improved"], len(pairs))

    def test_milestone_loss_survives_rollback_even_when_primary_improves(self):
        f = self.f
        self.configure(window_seconds=180, policy=dict(measurement=dict(preserve_level=4)))
        self.assertEqual(f.step()["phase"], "replay")
        for phase in ("shadow", "approval"):
            reply = f.host.execute(f.send("tick")["dispatch"])
            for pair in reply["pairs"]:
                for arm in ("baseline", "candidate"):
                    pair[arm]["milestone"] = 4
            self.assertEqual(f.send("receipt", receipt=reply)["state"]["phase"], phase)
        f.approve()
        state = f.step()
        fields = {k: state[k] for k in ("epoch", "baseline", "canary_percent", "snapshot")}
        pairs = simulated_pairs(dict(state, action="observed", job_id="online"), "pass")[:10]
        for pair in pairs:
            pair["baseline"].update(milestone=4, correct_handoff=False)
            pair["candidate"].update(milestone=4, correct_handoff=True)
        pairs[0]["candidate"]["milestone"] = 3
        seen = f.send("monitor", **fields, look_id="m1", pairs=pairs,
                      window_start=state["due"] - state["window_seconds"],
                      version=state["candidate"]["version"])["state"]
        self.assertEqual(seen["phase"], "rollback")
        self.assertEqual(seen["monitor"]["counts"]["improved"], 10)
        self.assertEqual(f.step()["confirmed"]["active"], "A")
        feedback = f.step()["candidate"]["prior_outcome"]
        self.assertEqual(feedback["milestone"]["lost_cases"], [pairs[0]["case_id"]])

    def test_case_loss_alone_triggers_rollback_before_aggregate_harm(self):
        self.configure(policy=dict(measurement=dict(max_case_loss_ppm=0)))
        fields, pairs = self.canary()
        for pair in pairs:
            pair["candidate"]["correct_handoff"] = True
            pair["baseline"]["correct_handoff"] = False
        pairs[0]["candidate"]["correct_handoff"] = False
        pairs[0]["baseline"]["correct_handoff"] = True
        state = self.f.send("monitor", **fields, pairs=pairs[:10])["state"]
        self.assertEqual(state["phase"], "rollback")
        self.assertEqual(state["monitor"]["counts"]["improved"], 9)
        self.assertEqual(state["feedback"]["case_loss"]["lost_cases"], [pairs[0]["case_id"]])

    def test_contract_failure_stops_on_one_observation(self):
        fields, pairs = self.canary()
        pairs[0]["candidate"]["contract_passed"] = False
        state = self.f.send("monitor", **fields, pairs=pairs[:1])["state"]
        self.assertTrue(state["monitor"]["hard_veto"])
        self.assertEqual(state["phase"], "rollback")

    def test_protected_guard_stops_even_without_primary_losses(self):
        fields, pairs = self.canary()
        for pair in pairs:
            pair["candidate"]["correct_handoff"] = True
            pair["candidate"]["missed_research"] = True
        state = self.f.send("monitor", **fields, pairs=pairs[:10])["state"]
        self.assertTrue(state["monitor"]["protected_breach"])
        self.assertEqual(state["phase"], "rollback")

    def test_allocation_alarm(self):
        fields, pairs = self.canary(require_allocation=True)
        state = self.f.send("monitor", **fields, pairs=pairs[:2],
                            allocation=dict(canary=500, control=500))["state"]
        self.assertFalse(state["monitor"]["allocation_ok"])
        self.assertEqual(state["phase"], "rollback")

    def test_clock_regression_and_missing_heartbeats_fail_closed(self):
        self.canary()
        self.mutate_state(last_time=int(time.time()) + 60)
        self.assertTrue(self.f.send("health")["health"]["clock_regression"])
        self.assertEqual(self.f.send("tick")["dispatch"]["action"], "rollback")

    def test_missing_heartbeat_rolls_back_before_due(self):
        self.canary(monitor_seconds=5)
        self.mutate_state(due=int(time.time()) + 100)
        self.assertEqual(self.f.send("tick")["dispatch"]["action"], "rollback")

    def test_quota_reservation_refund_and_stop_reopen(self):
        f = self.f
        cap = dict(cases=50, tokens=200, micros=500)
        self.configure(limits=dict(quota=dict(total=cap, per_job=cap)))
        f.step()
        job = f.send("tick")["dispatch"]
        self.assertEqual(job["resource_cap"], cap)
        result = f.host.execute(job)
        with self.assertRaisesRegex(ValueError, "resource cap"):
            f.send("receipt", receipt=dict(result, usage=dict(cap, tokens=201, cases=40)))
        used = dict(cases=40, tokens=100, micros=300)
        f.send("receipt", receipt=dict(result, usage=used))
        blocked = f.send("tick")["state"]
        self.assertEqual(blocked["phase"], "stopped")
        self.assertEqual(blocked["usage"], used)
        state = self.configure(restart=True, limits=dict(quota=dict(per_job=cap,
            total=dict(cases=100, tokens=500, micros=1500))))
        self.assertEqual((state["phase"], state["spent"]), ("idle", 1))
        self.assertEqual(f.host.paid(), 1)

    def test_weak_shadow_is_blocked_and_retry_spends_alpha(self):
        f = self.f
        f.step()
        f.step()
        job = f.send("tick")["dispatch"]
        response = f.host.execute(job)
        weak = deepcopy(response)
        weak["pairs"] = weak["pairs"][:30]
        for pair in weak["pairs"][21:]:
            pair["candidate"]["correct_handoff"] = False
        state = f.send("receipt", receipt=weak)["state"]
        self.assertEqual(state["phase"], "evidence")
        self.assertEqual(state["review"]["review"]["admission"]["p_value"], .5)
        f.send("retry", f.owner, new_input_id="fresh")
        f.step()
        retried = f.step()
        self.assertEqual(retried["phase"], "approval")
        self.assertAlmostEqual(retried["review"]["review"]["admission"]["alpha"], .05 / 6)

    def test_rotation_expiry_pagination_backup_and_corruption(self):
        f = self.f
        page = f.send("audit", limit=2)
        self.assertTrue(page["has_more"])
        nxt = f.send("audit", limit=2, after=page["after"])
        self.assertGreater(nxt["events"][0]["seq"], page["after"])
        self.assertEqual(f.send("prune_audit", f.owner, through=page["after"])["deleted"], 2)
        new_key = "fresh-review-key-" * 3
        with patch.dict(os.environ, RSI_NEW_TOKEN=new_key):
            f.send("rotate", f.owner, role="reviewer", reviewer_id="alice", expires_at=int(time.time()) + 100)
        self.assertEqual(f.send("status", new_key)["state"]["reviewer_id"], "alice")
        with self.assertRaises(ValueError):
            f.send("status", f.reviewer)
        f.send("rotate", f.owner, role="reviewer", revoke=True)
        with self.assertRaises(ValueError):
            f.send("status", new_key)
        backup, restored = self.root / "backup.db", self.root / "restored.db"
        for op, source, dest in (("backup", f.path, backup), ("restore", backup, restored)):
            subprocess.run([BINARY, op, source, dest], check=True, capture_output=True)
            self.assertNotEqual(subprocess.run([BINARY, op, source, dest], capture_output=True).returncode, 0)
        self.assertEqual(call(BINARY, restored, f.scope, "status", f.owner), f.send("status"))
        if os.name == "posix":
            self.assertEqual(restored.stat().st_mode & 0o777, 0o600)
            restored.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "0600"):
                call(BINARY, restored, f.scope, "health", f.owner)
            restored.chmod(0o600)
        restored.write_bytes(b"corrupt database")
        with self.assertRaisesRegex(ValueError, "storage"):
            call(BINARY, restored, f.scope, "health", f.owner)

    def test_native_worker_lease_excludes_second_process_and_strips_environment(self):
        f = self.f
        f.step()
        marker = self.root / "adapter.started"
        script = self.root / "adapter.py"
        script.write_text(
            "import json, os, pathlib, sys, time\n"
            "assert 'PRIVATE_SECRET' not in os.environ and 'RSI_TOKEN' not in os.environ\n"
            "req = json.load(sys.stdin)\n"
            "pathlib.Path(sys.argv[1]).write_text(json.dumps(req))\n"
            "time.sleep(3)\n")
        args = [BINARY, "worker", "--once", f.path, "demo", "--legacy", f.scope["profile"],
                sys.executable, script, marker]
        env = dict(os.environ, RSI_TOKEN=f.worker, PRIVATE_SECRET="hidden", RSI_ADAPTER_TIMEOUT="1")
        with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
            for _ in range(150):
                if marker.exists() and marker.stat().st_size:
                    break
                time.sleep(.01)
            first = json.loads(marker.read_text())
            second = subprocess.run(args, env=env, capture_output=True)
            self.assertEqual(second.returncode, 6)
            self.assertIn("lease_conflict", second.stderr.decode())
            self.assertIn("timeout", worker.communicate(timeout=5)[1].decode())
        self.assertEqual(first["action"], "replay")
        self.assertGreater(first["worker_fence"], 0)
        self.assertEqual(f.send("status")["state"]["spent"], 1)
        f.host.execute(dict(first, worker_fence=first["worker_fence"] + 1, action="lookup"))
        with self.assertRaisesRegex(ValueError, "stale worker"):
            f.host.execute(first)
        self.assertEqual(f.host.paid(), 0)

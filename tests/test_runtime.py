"""Restart, concurrency and isolation tests against the compiled runtime CLI."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from runtime_demo import BI, CTO, Fixture, demonstrate
from runtime_host import drive_once
from runtime_bi import HandoffHost

BINARY = Path(os.environ.get("RSI_NATIVE_BIN", ROOT / "target/release/rsi"))


@unittest.skipUnless(BINARY.exists(), "build the release binary or run scripts/check_target.py")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def fixture(self, **kwargs):
        f = Fixture(BINARY, self.root, **kwargs)
        self.addCleanup(f.host.db.close)
        f.takeover()
        return f

    def test_recovery_and_next_generation(self):
        result = demonstrate(BINARY, self.root)
        self.assertEqual(result["paid_after_restart"], 2)
        self.assertEqual(result["next_round"], 2)
        self.assertEqual(result["recovered"]["active"], "A")

    def test_cto_uses_same_release_path(self):
        result = demonstrate(BINARY, self.root, CTO, success=True)
        self.assertNotEqual(result["active"], "A")

    def test_concurrent_claim_and_crash_before_delivery(self):
        f = self.fixture()
        f.step()
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(lambda _: f.send("tick")["dispatch"], range(6)))
        self.assertEqual(sum(job is not None for job in jobs), 1)
        state = drive_once(f.send, f.host, reconcile=True)["state"]
        self.assertEqual((state["phase"], state["spent"], f.host.paid()), ("shadow", 1, 1))

    def test_foreign_receipt_reuse_and_approval_scope(self):
        f = self.fixture()
        other = self.fixture(tenant="other")
        with self.assertRaises(ValueError):
            other.send("status", f.owner)
        f.step()
        job = f.send("tick")["dispatch"]
        replay = f.host.execute(job)
        with self.assertRaises(ValueError):
            other.send("receipt", receipt=replay)
        f.send("receipt", receipt=replay)
        with self.assertRaises(ValueError):
            f.send("receipt", receipt=dict(replay, units=0))
        job = f.send("tick")["dispatch"]
        shadow = f.host.execute(job)
        with self.assertRaises(ValueError):
            f.send("receipt", receipt=dict(shadow, pairs=replay["pairs"]))
        approval = f.send("receipt", receipt=shadow)["state"]["approval"]
        with self.assertRaises(ValueError):
            f.send("approve", f.owner, reviewer="owner", binding=approval["binding"])
        with self.assertRaises(ValueError):
            f.send("approve", f.reviewer, reviewer="other", binding="unblind")
        self.assertEqual(f.send("status")["state"]["phase"], "approval")
        f.approve()
        with self.assertRaises(ValueError):
            f.approve()
        f.step()
        f.send("pause", f.owner)
        self.assertEqual(f.step()["confirmed"]["active"], "A")
        self.assertIsNone(f.send("tick")["dispatch"])
        self.assertEqual(other.send("status")["state"]["round"], 0)

    def test_pause_budget_and_legacy_fence(self):
        f = self.fixture(budget=1)
        for op in ("scan", "dispatch", "promotion"):
            self.assertFalse(f.host.legacy_allowed(op))
        f.send("pause", f.owner)
        self.assertIsNone(f.send("tick")["dispatch"])
        self.assertEqual(f.host.binding()[1]["active"], "A")
        f.send("resume", f.owner)
        f.step()
        f.step()
        self.assertEqual(f.step()["phase"], "stopped")
        self.assertEqual(f.host.paid(), 1)

    def test_gate_reject_fault_and_insufficient_evidence(self):
        for scenario, expected in (("regress", "idle"), ("small", "evidence"), ("invalid", "evaluator_fault")):
            with self.subTest(scenario=scenario):
                f = self.fixture(tenant=scenario)
                f.step()
                response = f.host.execute(f.send("tick")["dispatch"], scenario)
                if scenario == "small":
                    response["pairs"] = response["pairs"][:1]
                elif scenario == "invalid":
                    response["pairs"][0]["candidate"]["cost"] = "unknown"
                state = f.send("receipt", receipt=response)["state"]
                self.assertEqual(state["phase"], expected)
                self.assertIsNone(f.send("tick")["dispatch"])
                if scenario != "regress":
                    f.send("retry", f.owner, new_input_id="additional-panel")
                    self.assertEqual(f.step()["phase"], "replay")
                    self.assertEqual(f.step()["phase"], "shadow")

    def test_host_fence_import_and_duplicate_nox(self):
        f = Fixture(BINARY, self.root, BI)
        self.addCleanup(f.host.db.close)
        signal = dict(event_id="pending", evidence_id="existing", kind="cost", case_id="old", version="A")
        inflight = [dict(parent="A", round_id="old-round", settled=True, signal=signal)]
        manifest = f.host.fence(1, inflight=inflight, nox_ids=["already-seen"])
        with self.assertRaises(ValueError):
            f.send("fence", manifest=dict(manifest, unsettled_jobs=1))
        state = f.send("fence", manifest=manifest)["state"]
        f.send("takeover", f.owner, sha256=state["handover"]["sha256"])
        f.send("signal", signal=signal)
        f.send("signal", signal=dict(signal, event_id="already-seen", case_id="stale"))
        state = f.step()
        self.assertEqual(len(state["triggers"]), 1)
        self.assertEqual(state["candidate"]["patch"]["guard"], "no_new_sources")
        self.assertEqual(state["baseline"], "A")
        self.assertTrue(f.send("audit")["events"])

    def test_local_bi_advice_uses_actual_binding_and_independent_labels(self):
        host = HandoffHost(self.root / "bi.db", "demo")
        self.addCleanup(host.db.close)
        f = Fixture(BINARY, self.root, host=host)
        original = {"stage": "validation", "action": "Test with a customer"}
        history = [{"unknowns": ["Which public source?"], "new_sources": ["report"]}]
        self.assertEqual(host.advise("project", "initial", original, history), (original, "A"))
        f.send("signal", signal=dict(event_id="e", case_id="p", evidence_id="obs", version="A", kind="failure"))
        manifest = host.transfer(dict(**f.scope, simulated=False, epoch="isolated-test", active="A", legacy_scan=False,
                                      legacy_dispatch=False, legacy_promotion=False, observed_events=1,
                                      unsettled_jobs=0, versions={"A": {"host_id": "BI"}}, nox_ids=[], inflight=[]))
        with self.assertRaises(ValueError):
            with host.legacy_write("promotion"):
                self.fail("legacy write allowed")
        state = f.send("fence", manifest=manifest)["state"]
        f.send("takeover", f.owner, sha256=state["handover"]["sha256"])
        freeze = f.send("tick")["dispatch"]
        version = freeze["candidate"]["version"]
        checks = {"cost": 1, "contract_passed": True, "policy_violations": 0}
        rows = [dict(project=str(i), execution=f"archived-{i}", original=original, research=history,
                     label=["research" if i >= 10 else "validation", checks, checks]) for i in range(40)]
        host.stage_history(version, "frozen-panel", rows)
        env = dict(os.environ, RSI_TOKEN=f.worker, BI_HANDOFF_DB=str(self.root / "bi.db"), BI_WORKSPACE="demo")
        subprocess.run([sys.executable, ROOT / "scripts/runtime_worker.py", BINARY.resolve(), f.path,
                        "demo", BI, ROOT / "scripts/runtime_bi.py", "--once"],
                       env=env, check=True, stdout=subprocess.PIPE)
        self.assertEqual(f.send("status")["state"]["phase"], "replay")
        self.assertEqual(f.step()["phase"], "shadow")
        with self.assertRaisesRegex(ValueError, "waiting for independent"):
            f.step()
        for i in range(40):
            execution = f"shadow-{i}"
            self.assertEqual(host.advise(str(i), execution, original, history)[1], "A")
            host.label(execution, rows[i]["label"][0], checks, checks)
        approved = drive_once(f.send, host, reconcile=True)["state"]
        self.assertEqual(approved["phase"], "approval")
        f.approve()
        canary = f.step()
        selected = []
        for i in range(150):
            advice, actual = host.advise(str(i), f"live-{i}", original, history)
            if actual == version:
                self.assertEqual(advice["stage"], "research")
                selected.append(i)
                host.label(f"live-{i}", "validation", checks, checks)
            else:
                self.assertEqual(advice, original)
        self.assertTrue(selected)
        time.sleep(max(0, canary["due"] - time.time()) + 0.05)
        self.assertEqual(f.step()["phase"], "rollback")
        f.step()
        self.assertEqual(host.advise(str(selected[0]), "after", original, history), (original, "A"))

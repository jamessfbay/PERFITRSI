"""Persistent protocol recovery and supported candidate behavior on synthetic cases."""
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_rsi import session
from runtime_host import call

BINARY = Path(os.environ.get("RSI_NATIVE_BIN", ROOT / "target/release/rsi")).resolve()


@unittest.skipUnless(BINARY.exists(), "build the native rsi executable first")
class SessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.host, self.owner, self.reviewer = (secrets.token_hex(32) for _ in range(3))
        self.scope = dict(tenant="test", project="requests", profile="route/v1")

    def init(self, name, **params):
        db = self.folder / name
        with patch.dict(os.environ, RSI_HOST_TOKEN=self.host, RSI_REVIEW_TOKEN=self.reviewer):
            call(BINARY, db, self.scope, "init", self.owner, simulated=True, owner="operator",
                 baseline="v1", budget=4, max_stalled=3, canary_percent=5, window_seconds=1,
                 metrics=dict(primary="ok", protected={}), limits=dict(patch_keys=["override"]),
                 generator=dict(kind="learn", features=["invoice", "refund", "serial"],
                                actions=["billing", "support"], **params))
        call(BINARY, db, self.scope, "bind", self.host, active="v1", canary=None, simulated=True, epoch="test")
        return db

    def test_session_rolls_back_bad_batch_then_checks_revocation(self):
        db = self.init("db")
        event = dict(event_id="e", case_id="c", evidence_id="r", kind="failure", version="v1",
                     features=dict(invoice=True), desired_action="billing")
        with session(BINARY, "runtime-session", db, env=dict(os.environ, RSI_TOKEN=self.host)) as send:
            def batch(*signals):
                return send(json.dumps(dict(self.scope, op="signals", signals=signals)).encode())

            bad = batch(event, dict(event, evidence_id="r2"))
            self.assertIn("conflicting event", bad["error"])
            self.assertEqual(batch(event, event)["batch"], {"accepted": 1, "ignored": 1})
            self.assertEqual(send(b"{")["code"], "invalid_request")
            self.assertEqual(batch(event)["batch"]["ignored"], 1)
            call(BINARY, db, self.scope, "rotate", self.owner, role="host", revoke=True)
            self.assertEqual(batch(event)["code"], "authentication")
        with sqlite3.connect(db) as conn:
            events = [json.loads(row[0]) for row in conn.execute("SELECT body FROM audit")]
        conn.close()
        self.assertEqual([r["batch"] for r in events if r["op"] == "signals"], [{"accepted": 1, "ignored": 1}])

    def test_cascade_recovers_after_malformed_input(self):
        raw = (ROOT / "examples/cascade.json").read_bytes()
        one = json.loads(subprocess.check_output([BINARY, "cascade", "-"], input=raw))
        with session(BINARY, "cascade-session") as send:
            self.assertEqual(send(b'{"mode":0,"mode":1}')["code"], "invalid_request")
            self.assertEqual(send(json.dumps(json.loads(raw)).encode()), one)

    def test_support_filter_avoids_serial_number_on_new_tickets(self):
        # A deliberate stress case for greedy feature choice. No serial is repeated.
        def propose(name, **params):
            db = self.init(name, **params)
            signals = []
            for i, (invoice, refund) in enumerate([(True, True)] * 6 + [(True, False), (False, True)]):
                signals.append(dict(event_id=f"e{i}", evidence_id=f"r{i}", case_id=f"c{i}", kind="failure",
                                    version="v1", features=dict(invoice=invoice, refund=refund, serial=i),
                                    desired_action="billing" if invoice and refund else "support"))
            call(BINARY, db, self.scope, "signals", self.host, signals=signals)
            job = call(BINARY, db, self.scope, "tick", self.host)["dispatch"]
            return job["candidate"]["patch"]["override"]

        def correct(rule):
            count = 0
            for i in range(120):
                ticket = dict(invoice=bool(i & 1), refund=bool(i & 2), serial=100 + i)
                matches = all(ticket[k] == v for k, v in rule["when"].items())
                predicted = rule["action"] if matches else "support"
                expected = "billing" if ticket["invoice"] and ticket["refund"] else "support"
                count += predicted == expected
            return count

        self.assertEqual(correct(propose("greedy")), 90)
        self.assertEqual(correct(propose("supported", min_support=3)), 120)

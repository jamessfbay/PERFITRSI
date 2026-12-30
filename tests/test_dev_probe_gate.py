import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.dev_probe_gate import evaluate


CLI = Path(__file__).resolve().parents[1] / "tools/dev_probe_gate.py"
ACTIVE = dict.fromkeys(("available_total", "none", "single", "pair", "dense_context", "dense"),
                       "adaptive")
CANDIDATE = dict(ACTIVE, single="lead")


def panel(phase="shadow", n=100):
    trial = dict(policy=CANDIDATE, phase=phase, scope="single", training_fixes=2, training_cases=20)
    state = dict(active=ACTIVE, ancestors=[], trial=None, denied=[])
    rows = [dict(scope="single", arms=[0, int(i == 0), 0]) for i in range(n)]
    return dict(state=state, trial=trial, rows=rows)


def run_cli(raw):
    process = subprocess.run([sys.executable, str(CLI)], input=raw, text=True,
                             capture_output=True, timeout=5)
    return process.returncode, json.loads(process.stdout)


class DevProbeGateTests(unittest.TestCase):
    def check(self, data, result):
        original = copy.deepcopy(data)
        report = evaluate(data)
        self.assertEqual(report["result"], result)
        self.assertEqual(data, original)
        self.assertTrue(report["dev_only"])
        self.assertFalse(report["production_authorized"])
        return report

    def test_shadow_and_canary_do_not_require_significance(self):
        for phase, expected in [("shadow", "canary_scheduled"), ("canary", "promoted_dev")]:
            data = panel(phase)
            report = self.check(data, expected)
            self.assertEqual(report["uncertainty"]["comparison"]["sign_p_two_sided"], 1)
            self.assertEqual(run_cli(json.dumps(data)), (0, report))

    def test_parent_precedes_challenger_and_collection(self):
        data = panel("canary")
        data["rows"][1]["arms"] = [0, 0, 1]
        self.check(data, "promoted_dev")
        data["state"]["ancestors"] = [dict(ACTIVE, single="keep")]
        report = self.check(data, "rolled_back")
        self.assertEqual(report["parent_check"], dict(cases=100, baseline_hits=1,
                         candidate_hits=0, fixed=0, lost=1))
        data["trial"] = None
        self.check(data, "rolled_back")

    def test_small_panel_regression_and_paired_uncertainty(self):
        data = panel(n=9)
        for row in data["rows"][:7]:
            row["arms"] = [0, 1, 0]
        data["rows"][7]["arms"] = [1, 0, 1]
        report = self.check(data, "rejected_regression")
        self.assertEqual(report["comparison"], dict(cases=9, baseline_hits=1,
                         candidate_hits=7, fixed=7, lost=1))
        self.assertEqual(report["uncertainty"]["comparison"],
                         dict(discordant=8, hit_rate_delta=6/9, sign_p_two_sided=18/256))

    def test_panel_scope_ties_and_collection(self):
        self.check(panel(n=99), "insufficient")
        data = panel()
        for row in data["rows"]:
            row["scope"] = "pair"
        self.check(data, "insufficient")
        data["rows"][0] = dict(scope="single", arms=[1, 1, 1])
        self.check(data, "no_gain")
        data.update(trial=None, rows=[])
        report = self.check(data, "collecting")
        self.assertIsNone(report["uncertainty"]["comparison"]["hit_rate_delta"])

    def test_denied_key_blocks_only_at_promotion(self):
        data = panel()
        encoded = json.dumps(CANDIDATE, sort_keys=True, separators=(",", ":")).encode()
        data["state"]["denied"].append(hashlib.sha256(encoded).hexdigest())
        self.check(data, "canary_scheduled")
        data["trial"]["phase"] = "canary"
        original = copy.deepcopy(data)
        self.assertEqual(run_cli(json.dumps(data)), (2, {"error": "invalid canary"}))
        with self.assertRaisesRegex(ValueError, "invalid canary"):
            evaluate(data)
        self.assertEqual(data, original)
        data["rows"][1]["arms"] = [1, 0, 1]
        self.check(data, "rejected_regression")

    def test_invalid_inputs_fail_closed(self):
        data = panel(n=1)
        for arms in ([True, 1, 0], [0, 1.0, 0], [0, "1", 0], [0, 2, 0], [0, 1], "010"):
            with self.subTest(arms=arms), self.assertRaises(ValueError):
                evaluate(dict(data, rows=[dict(scope="single", arms=arms)]))
        for invalid in (dict(data, state=[]), dict(data, trial=False), dict(data, rows={}),
                        dict(data, trial=dict(data["trial"], phase="live")),
                        dict(data, state=dict(data["state"], denied="")),
                        dict(data, state=dict(data["state"], ancestors=[None]))):
            with self.assertRaises(ValueError):
                evaluate(invalid)
        for raw in ("{", "{} {}", '{"a":1,"a":2}', json.dumps(dict(data, trial=[]))):
            status, report = run_cli(raw)
            self.assertNotEqual(status, 0)
            self.assertEqual(set(report), {"error"})

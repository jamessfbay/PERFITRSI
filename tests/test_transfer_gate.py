import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.transfer_gate import evaluate


CLI = Path(__file__).resolve().parents[1] / "tools" / "transfer_gate.py"


def panel(n=100, **overrides):
    rows = [
        dict(id=f"case/{i}", group=("A", "a")[i % 2],
             hits=dict(baseline=0, lexical=0, structure=0, hybrid=int(i == 0), coverage=0))
        for i in range(n)
    ]
    data = dict(rows=rows, active="lexical", candidate="hybrid", parent=None, phase="shadow")
    data.update(overrides)
    return data


def run_cli(raw):
    proc = subprocess.run([sys.executable, "-B", str(CLI)], input=raw, text=True,
                          capture_output=True, timeout=5)
    return proc.returncode, json.loads(proc.stdout)


class TransferGateTests(unittest.TestCase):
    def test_one_win_in_two_groups_is_enough_for_both_phases(self):
        for phase, result in (("shadow", "canary_scheduled"), ("canary", "promoted_dev")):
            status, report = run_cli(json.dumps(panel(phase=phase)))
            self.assertEqual(status, 0)
            self.assertEqual(report["result"], result)
            self.assertEqual(report["uncertainty"]["comparison"],
                             dict(sign_p_two_sided=1, winning_groups=1))

    def test_parent_loss_overrides_net_gain_regression_and_collection(self):
        data = panel(3, parent="structure")
        data["rows"][0]["hits"]["structure"] = 1
        for row in data["rows"][1:]:
            row["hits"]["lexical"] = 1
        report = evaluate(data)
        self.assertEqual(report["result"], "rolled_back")
        self.assertEqual(report["parent_check"], dict(cases=3, baseline_hits=1,
                         candidate_hits=2, fixed=2, lost=1))
        self.assertEqual(report["uncertainty"]["parent_check"]["winning_groups"], 2)
        data["candidate"] = None
        self.assertEqual(evaluate(data)["result"], "rolled_back")

    def test_null_arms_compare_active_to_itself(self):
        data = panel(1, candidate=None)
        data["rows"][0]["hits"]["lexical"] = 1
        report = evaluate(data)
        self.assertEqual(report["result"], "collecting")
        for key in ("comparison", "parent_check"):
            self.assertEqual(report[key], dict(cases=1, baseline_hits=1,
                             candidate_hits=1, fixed=0, lost=0))
            self.assertEqual(report["uncertainty"][key], dict(sign_p_two_sided=1, winning_groups=0))

    def test_regression_precedes_size_and_sign_test_ignores_ties(self):
        data = panel(10, active="coverage", candidate="baseline")
        for row in data["rows"][:7]:
            row["hits"]["baseline"] = 1
        data["rows"][7]["hits"]["coverage"] = 1
        data["rows"][8]["hits"].update(coverage=1, baseline=1)
        report = evaluate(data)
        self.assertEqual(report["result"], "rejected_regression")
        self.assertEqual(report["comparison"], dict(cases=10, baseline_hits=2,
                         candidate_hits=8, fixed=7, lost=1))
        self.assertEqual(report["uncertainty"]["comparison"],
                         dict(sign_p_two_sided=18 / 256, winning_groups=2))

    def test_support_checks_precede_no_gain(self):
        for n in (0, 99):
            self.assertEqual(evaluate(panel(n))["result"], "insufficient")
        data = panel()
        for row in data["rows"]:
            row["group"] = "same"
        self.assertEqual(evaluate(data)["result"], "insufficient")
        data["rows"][0]["hits"]["hybrid"] = 0
        self.assertEqual(evaluate(data)["result"], "insufficient")
        data["rows"][0]["group"] = "another"
        self.assertEqual(evaluate(data)["result"], "no_gain")

    def test_invalid_inputs_even_when_collecting(self):
        data = panel(1, candidate=None)
        row = data["rows"][0]
        for bad in ([], {}, dict(data, extra=1), dict(data, rows={}), dict(data, active=None),
                    dict(data, candidate="unknown"), dict(data, parent=[]), dict(data, phase="prod"),
                    dict(data, rows=[row, row])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(bad)
        invalid_hits = [dict(row["hits"], coverage=v) for v in (True, 1.0, "1", -1, 2, None)]
        invalid_hits.extend([{}, dict(row["hits"], extra=0), []])
        for bad in (None, dict(row, id=""), dict(row, group=""), dict(row, id=7),
                    dict(row, group=False), dict(row, extra=1),
                    *(dict(row, hits=hits) for hits in invalid_hits)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(dict(data, rows=[bad]))

    def test_cli_rejects_malformed_duplicate_and_invalid_json(self):
        raw = json.dumps(panel(1))
        duplicate = raw.replace('"coverage": 0', '"coverage": 1, "coverage": 0')
        for invalid in ("{", raw + raw, duplicate, json.dumps(panel(1, phase=None))):
            status, report = run_cli(invalid)
            self.assertNotEqual(status, 0)
            self.assertEqual(set(report), {"error"})

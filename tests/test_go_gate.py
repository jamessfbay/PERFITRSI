import json
from math import comb
from pathlib import Path
import subprocess
import sys
import unittest

from tools.go_gate import evaluate, sign_p


CLI = Path(__file__).resolve().parents[1] / "tools" / "go_gate.py"


def panel(candidate="anchor", n=100, repos=10, fixes=5):
    rows = []
    for i in range(n):
        hits = dict(lexical=0, hybrid=0, structure=0, rrf=0, anchor=0)
        hits[candidate] = int(i < fixes)
        rows.append(dict(id=str(i), group=f"repo/{i % repos}", scorable=True, hits=hits))
    return dict(candidate=candidate, rows=rows)


def run_cli(raw):
    proc = subprocess.run([sys.executable, "-B", str(CLI)], input=raw, text=True,
                          capture_output=True, timeout=5)
    return proc.returncode, json.loads(proc.stdout)


class GoGateTests(unittest.TestCase):
    def test_cli_review_at_minimum_support_and_five_fixes(self):
        for candidate in ("anchor", "rrf", "structure"):
            data = panel(candidate)
            for row in data["rows"][2:5]:
                row["group"] = "repo/0"
            status, report = run_cli(json.dumps(data))
            self.assertEqual(status, 0)
            self.assertEqual(report["decision"], "eligible_for_review")
            self.assertIs(report["production_authorized"], False)
            self.assertEqual(report["blockers"], [])
            self.assertEqual(set(report["comparisons"]), {"lexical", "hybrid"})
            for metrics in report["comparisons"].values():
                self.assertEqual(metrics, dict(fixed=5, lost=0, net=5, ties=95,
                                               winning_repos=2, sign_p_one_sided=1/32))

    def test_exact_upper_tail_including_no_discordant_pairs(self):
        for n in range(21):
            for fixed in range(n + 1):
                expected = sum(comb(n, k) for k in range(fixed, n + 1)) / 2**n
                self.assertEqual(sign_p(fixed, n - fixed), expected)

    def test_hybrid_is_valid_but_ties_itself(self):
        status, report = run_cli(json.dumps(panel("hybrid")))
        self.assertEqual(status, 0)
        self.assertEqual(report["decision"], "hold")
        self.assertIs(report["production_authorized"], False)
        self.assertIn("hybrid:nonpositive_net", report["blockers"])
        self.assertEqual(report["comparisons"]["hybrid"]["ties"], 100)

    def test_unscorable_rows_are_ties_and_cannot_pad_support(self):
        for n, repos, reason in ((99, 10, "insufficient_scorable"), (100, 9, "insufficient_repos")):
            data = panel(n=n, repos=repos)
            for i in (0, 1):
                data["rows"].append(dict(id=f"x{i}", group="extra", scorable=False,
                                         hits=dict(anchor=i, rrf=0, structure=0,
                                                   hybrid=1-i, lexical=1-i)))
            report = evaluate(data)
            self.assertEqual(report["decision"], "hold")
            self.assertEqual(report["blockers"], [reason])
            for metrics in report["comparisons"].values():
                self.assertEqual((metrics["fixed"], metrics["lost"], metrics["ties"]),
                                 (5, 0, n - 5 + 2))

    def test_four_fixes_fail_significance_against_either_control(self):
        for control in ("lexical", "hybrid"):
            data = panel()
            data["rows"][0]["hits"][control] = 1
            report = evaluate(data)
            self.assertEqual(report["blockers"], [f"{control}:not_significant"])
            self.assertEqual(report["comparisons"][control]["sign_p_one_sided"], 1/16)

    def test_each_control_vetoes_one_loss_despite_significance(self):
        for control in ("lexical", "hybrid"):
            data = panel(fixes=7)
            data["rows"][10]["hits"][control] = 1
            report = evaluate(data)
            self.assertEqual(report["decision"], "hold")
            self.assertEqual(report["blockers"], [f"{control}:losses"])
            self.assertEqual(report["comparisons"][control],
                             dict(fixed=7, lost=1, net=6, ties=92, winning_repos=6,
                                  sign_p_one_sided=9/256))

    def test_winning_repos_required_for_each_control(self):
        for control in ("lexical", "hybrid"):
            data = panel(fixes=6)
            for row in data["rows"][:5]:
                row["group"] = "repo/0"
            data["rows"][5]["hits"][control] = 1
            report = evaluate(data)
            self.assertEqual(report["blockers"], [f"{control}:insufficient_winning_repos"])

    def test_strict_schema_even_for_unscorable_rows(self):
        data = panel(n=1)
        row = data["rows"][0]
        row["scorable"] = False
        for bad in (None, {}, dict(data, extra=1), dict(data, rows={}),
                    dict(data, candidate="lexical"), dict(data, candidate=[])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(bad)
        bad_hits = [dict(row["hits"], rrf=v) for v in (True, 1.0, "1", -1, 2, None)]
        bad_hits.extend([{}, [], dict(row["hits"], extra=0)])
        for bad in (None, dict(row, id=""), dict(row, group=" "), dict(row, group=2),
                    dict(row, extra=1), dict(row, scorable=1), dict(row, scorable="false"),
                    *(dict(row, hits=h) for h in bad_hits)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(dict(data, rows=[bad]))

    def test_cli_fails_closed_on_invalid_json_duplicate_keys_or_reused_ids(self):
        data = panel(n=2)
        raw = json.dumps(data)
        data["rows"][1]["id"] = data["rows"][0]["id"]
        for bad in ("{", raw + raw, raw.replace('"rrf": 0', '"rrf": 0, "rrf": 0'),
                    raw.replace('"rrf": 0', '"rrf": NaN'), json.dumps(data)):
            status, report = run_cli(bad)
            self.assertEqual(status, 2)
            self.assertEqual(set(report), {"error"})

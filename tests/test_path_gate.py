import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.path_gate import evaluate


CLI = Path(__file__).resolve().parents[1] / "tools" / "path_gate.py"
BASELINES = ("explicit", "frequency", "lexical")


def panel(n=100, repos=10, candidate="hybrid"):
    rows = []
    for i in range(n):
        hits = dict(explicit=0, frequency=0, lexical=0, structure=0, hybrid=0)
        hits[candidate] = int(i < 2)
        rows.append(dict(id=f"case/{i}", group=f"repo/{i % repos}", hits=hits, scorable=True))
    return dict(rows=rows, candidate=candidate)


def run_cli(raw):
    proc = subprocess.run([sys.executable, "-B", str(CLI)], input=raw, text=True,
                          capture_output=True, timeout=5)
    return proc.returncode, json.loads(proc.stdout)


class PathGateTests(unittest.TestCase):
    def test_cli_accepts_both_candidates_at_exact_thresholds(self):
        for candidate in ("structure", "hybrid"):
            status, report = run_cli(json.dumps(panel(candidate=candidate)))
            self.assertEqual(status, 0)
            self.assertEqual(report["decision"], "eligible_for_canary")
            self.assertEqual(report["blockers"], [])
            self.assertIs(report["production_authorized"], False)
            self.assertEqual(list(report["comparisons"]), list(BASELINES))
            for metrics in report["comparisons"].values():
                self.assertEqual(metrics, dict(cases=100, baseline_hits=0, candidate_hits=2,
                                               fixed=2, lost=0, net=2, winning_groups=2))

    def test_minimum_cases_and_repos_are_independent(self):
        for data, reason in ((panel(99), "insufficient_cases"),
                             (panel(repos=9), "insufficient_repos")):
            report = evaluate(data)
            self.assertEqual(report["decision"], "hold")
            self.assertEqual(report["blockers"], [reason])
            self.assertIs(report["production_authorized"], False)

    def test_each_baseline_can_veto_despite_positive_net_and_support(self):
        for baseline in BASELINES:
            data = panel()
            data["rows"][2]["hits"][baseline] = 1
            report = evaluate(data)
            self.assertEqual(report["decision"], "hold")
            self.assertEqual(report["blockers"], [f"{baseline}:losses"])
            self.assertEqual(report["comparisons"][baseline]["net"], 1)

    def test_group_support_counts_positive_net_not_any_fix(self):
        data = panel()
        data["rows"][10]["hits"]["explicit"] = 1  # Cancels repo/0's fix.
        data["rows"][0]["hits"]["frequency"] = 1
        data["rows"][0]["hits"]["lexical"] = 1
        data["rows"][1]["hits"]["lexical"] = 1
        report = evaluate(data)
        self.assertEqual(report["blockers"], [
            "explicit:losses", "explicit:insufficient_winning_groups",
            "frequency:insufficient_winning_groups",
            "lexical:nonpositive_net", "lexical:insufficient_winning_groups",
        ])
        self.assertEqual(report["comparisons"]["explicit"]["winning_groups"], 1)

    def test_unscorable_rows_remain_in_panel_as_misses_for_every_arm(self):
        data = panel()
        for row in data["rows"][2:]:
            row["scorable"] = False
            row["hits"].update(explicit=1, frequency=1, lexical=1)
        data["rows"][2]["hits"].update(explicit=0, hybrid=1)
        report = evaluate(data)
        self.assertEqual(report["decision"], "eligible_for_canary")
        self.assertEqual((report["cases"], report["repos"], report["unscorable"]), (100, 10, 98))
        for metrics in report["comparisons"].values():
            self.assertEqual(metrics, dict(cases=100, baseline_hits=0, candidate_hits=2,
                                           fixed=2, lost=0, net=2, winning_groups=2))

    def test_rejects_invalid_shapes_and_types_even_for_unscorable_rows(self):
        data = panel(1)
        row = data["rows"][0]
        row["scorable"] = False
        for bad in ([], {}, dict(data, extra=True), dict(data, rows={}),
                    dict(data, candidate="lexical"), dict(data, candidate=[])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(bad)
        bad_hits = [dict(row["hits"], structure=v) for v in (True, 1.0, "0", -1, 2, None)]
        bad_hits.extend([{}, [], dict(row["hits"], extra=0)])
        for bad in (None, dict(row, extra=1), dict(row, id=""), dict(row, group=" "),
                    dict(row, id=1), dict(row, group=False), dict(row, scorable=0),
                    dict(row, scorable="false"), *(dict(row, hits=h) for h in bad_hits)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(dict(data, rows=[bad]))

    def test_cli_rejects_malformed_json_duplicate_keys_and_cross_repo_duplicate_ids(self):
        data = panel(2)
        raw = json.dumps(data)
        data["rows"][1]["id"] = data["rows"][0]["id"]
        for bad in ("{", raw + raw, raw.replace('"hits":', '"hits": {}, "hits":'), json.dumps(data)):
            status, report = run_cli(bad)
            self.assertEqual(status, 2)
            self.assertEqual(set(report), {"error"})

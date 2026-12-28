import copy
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from perfit_rsi import evaluate


def cohort(host="cto", size=30, mode="shadow"):
    doc = json.loads((ROOT / "examples" / (host + ".json")).read_text())
    doc["evidence_kind"] = mode
    template = doc["pairs"].pop()
    for i in range(size):
        pair = copy.deepcopy(template)
        pair["case_id"] += f"-{i}"
        pair["snapshot_id"] += f"-{i}"
        for arm in ("baseline", "candidate"):
            pair[arm]["evidence_id"] += f"-{i}"
        doc["pairs"].append(pair)
    return doc


class ExperimentTests(unittest.TestCase):
    def test_both_hosts_use_same_interface(self):
        for host in ("bi", "cto"):
            with self.subTest(host=host):
                doc = cohort(host)
                self.assertEqual(evaluate(doc)["verdict"], "recommend_review")
                self.assertEqual(evaluate(doc), evaluate(copy.deepcopy(doc)))

    def test_incomplete_cohort(self):
        for n in (0, 1, 29):
            self.assertEqual(evaluate(cohort(size=n))["verdict"], "insufficient_evidence")

    def test_offline_results_are_advisory(self):
        for mode in ("synthetic", "replay"):
            self.assertEqual(evaluate(cohort(mode=mode))["verdict"], "test_further")

    def test_unknown_cost_is_not_free(self):
        doc = cohort()
        del doc["pairs"][0]["baseline"]["cost"]
        result = evaluate(doc)
        self.assertEqual(result["verdict"], "insufficient_evidence")
        self.assertIn("issue-1-0.baseline.cost", result["missing"])

    def test_hard_veto_even_without_enough_evidence(self):
        doc = cohort(size=1)
        row = doc["pairs"][0]["candidate"]
        row["contract_passed"] = False
        del row["cost"]
        self.assertEqual(evaluate(doc)["verdict"], "reject")

    def test_regression_and_weak_primary_gain(self):
        for field, new_value in (("accepted", False), ("elapsed_ms", 1040), ("repair_attempts", 2)):
            with self.subTest(field=field):
                doc = cohort()
                for pair in doc["pairs"]:
                    pair["candidate"][field] = new_value
                self.assertEqual(evaluate(doc)["verdict"], "reject")

    def test_reject_ambiguous_or_misattributed_pairs(self):
        for key in ("case_id", "evidence_id", "strategy_version"):
            with self.subTest(key=key):
                doc = cohort()
                a, b = doc["pairs"][:2]
                if key == "case_id":
                    b[key] = a[key]
                elif key == "evidence_id":
                    b["candidate"][key] = a["baseline"][key]
                else:
                    b["candidate"][key] = a["baseline"][key]
                with self.assertRaises(ValueError):
                    evaluate(doc)

    def test_cli_file_and_stdin_match(self):
        for host in ("cto", "bi"):
            path = ROOT / "examples" / (host + ".json")
            cmd = [os.environ.get("RSI_NATIVE_BIN", str(ROOT / "rsi")), "evaluate"]
            def run(pathname, data=None):
                return subprocess.run(cmd + [pathname], input=data, capture_output=True, text=True)
            self.assertEqual(run(str(path)).stdout, run("-", path.read_text()).stdout)
            self.assertEqual(json.loads(run(str(path)).stdout)["verdict"], "insufficient_evidence")
            bad = run("-", '{"schema":"example","schema":"other"}')
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(bad.stdout, "")
            self.assertIn("duplicate", json.loads(bad.stderr)["error"])

import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import audit_blind
from benchmark_blind import FILES, MODEL, SOURCE, new_cases, summary


class BlindAuditTests(unittest.TestCase):
    def test_costs_reprice_prompt_cache_and_do_not_round_up_at_threshold(self):
        rows = [
            dict(prompt=100, completion=10, local=True),
            dict(prompt=100, completion=10, local=False),
        ]
        self.assertTrue(audit_blind.price(rows, 1, 1)["price_test_met"])
        rows[1].update(prompt=101, completion=9)
        self.assertFalse(audit_blind.price(rows, 1, 0)["price_test_met"])
        self.assertTrue(audit_blind.price(rows, 1, 2)["price_test_met"])
        self.assertFalse(audit_blind.price(rows, 1, 0, 101)["price_test_met"])
        with self.assertRaises(ValueError):
            audit_blind.price(rows, -1, 1)

    def test_fresh_cases_reproduce_by_seed(self):
        rows = list(new_cases("sample"))
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows, list(new_cases("sample")))
        self.assertNotEqual(rows, list(new_cases("other")))

    def test_missing_model_rows_and_changed_local_grades_are_rejected(self):
        inputs = {f"bbh/{name}/2": "prompt" for name in FILES}
        inputs["fresh/word_sorting/0"] = "input"
        local = {"fresh/word_sorting/0": "valid"}
        labels = {k: "valid" for k in inputs}
        records = {k: dict(local=k in local, a=True, b=True, prompt=80, completion=10)
                   for k in inputs}
        report = dict(source=SOURCE, model=MODEL, seed="test", plan_sha256="plan",
                      records=records)
        groups = {key.rsplit("/", 1)[0]: summary([row]) for key, row in records.items()}
        groups["bbh"] = groups["balanced"] = summary([v for k, v in records.items() if k not in local])
        groups["fresh"] = groups["fresh/word_sorting"]
        report["groups"] = groups

        def verify():
            with patch.object(audit_blind, "dataset", side_effect=[inputs, labels]), \
                    patch.object(audit_blind, "route", return_value=("plan", local)):
                return audit_blind.verify(None, report, None, False, (1, 1, 0))

        self.assertEqual(verify()["fresh"]["local_errors"], 0)
        records["fresh/word_sorting/0"]["b"] = False
        with self.assertRaisesRegex(ValueError, "local grade"):
            verify()
        records.pop("fresh/word_sorting/0")
        with self.assertRaisesRegex(ValueError, "incomplete cohort"):
            verify()

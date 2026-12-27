import math
import unittest

from test_engine import cohort, evaluate


def scored_pairs(baseline, candidate, size=30):
    doc = cohort(size=size)
    for index, pair in enumerate(doc["pairs"]):
        pair["baseline"]["accepted"] = index in baseline
        pair["candidate"]["accepted"] = index in candidate
    return doc


class DecisionTests(unittest.TestCase):
    def test_exact_relative_gain_threshold(self):
        for successes, expected in [(20, "reject"), (21, "recommend_review"), (22, "recommend_review")]:
            with self.subTest(successes=successes):
                doc = scored_pairs(range(20), range(successes))
                self.assertEqual(evaluate(doc)["verdict"], expected)

    def test_protected_and_cost_boundaries(self):
        doc = scored_pairs(range(20), range(21))
        for pair in doc["pairs"]:
            pair["baseline"].update(elapsed_ms=0.1, cost=0.2)
            pair["candidate"].update(elapsed_ms=0.102, cost=0.23)
        self.assertEqual(evaluate(doc)["verdict"], "recommend_review")
        doc["pairs"][0]["candidate"]["cost"] = 0.2301
        self.assertEqual(evaluate(doc)["verdict"], "reject")
        doc["pairs"][0]["candidate"].update(cost=0.23, elapsed_ms=0.1021)
        self.assertEqual(evaluate(doc)["verdict"], "reject")

    def test_zero_cost_has_unit_invariant_budget_rule(self):
        doc = scored_pairs(range(15), range(16))
        for per_case, verdict in [(0.01, "reject"), (1, "reject"), (0, "recommend_review")]:
            with self.subTest(candidate_cost=per_case):
                for pair in doc["pairs"]:
                    pair["baseline"]["cost"] = 0
                    pair["candidate"]["cost"] = per_case
                result = evaluate(doc)
                self.assertEqual(result["verdict"], verdict)
                self.assertIsNone(result["metrics"]["baseline"]["effective_results_per_cost"])
                self.assertIsNone(result["decision"]["cost_change"])

    def test_zero_primary_reports_undefined_relative_gain(self):
        for successes, expected in [(0, "reject"), (1, "recommend_review")]:
            doc = scored_pairs([], range(successes))
            result = evaluate(doc)
            self.assertEqual(result["verdict"], expected)
            self.assertIsNone(result["decision"]["relative_gain"])
            self.assertEqual(result["paired"]["absolute_gain"], successes / 30)

    def test_turnover_visible_for_identical_marginals(self):
        stable = evaluate(scored_pairs(range(12), range(18)))["paired"]
        unstable = evaluate(scored_pairs(range(12), range(12, 30)))["paired"]
        for stats, expected in [(stable, (6, 0, 12, 12)), (unstable, (18, 12, 0, 0))]:
            keys = ("improved", "regressed", "both_passed", "both_failed")
            self.assertEqual(tuple(stats[key] for key in keys), expected)
            self.assertEqual(stats["absolute_gain"], 0.2)
            self.assertEqual(len(stats["improved_cases"]), stats["improved"])
            self.assertEqual(len(stats["regressed_cases"]), stats["regressed"])
            bound = stats["interval_95"]
            self.assertAlmostEqual(bound["lower"], 0.2 - math.sqrt(2 * math.log(40) / 30))
            self.assertAlmostEqual(bound["upper"], 0.2 + math.sqrt(2 * math.log(40) / 30))
        self.assertIn("issue-1-0", unstable["regressed_cases"])

    def test_clipped_interval_for_one_pair_and_veto_reasons(self):
        doc = cohort(size=1)
        doc["pairs"][0]["candidate"]["policy_violations"] = 1
        result = evaluate(doc)
        self.assertEqual(result["verdict"], "reject")
        self.assertTrue(any("issue-1-0" in reason for reason in result["reasons"]))
        interval = result["paired"]["interval_95"]
        self.assertEqual((interval["lower"], interval["upper"]), (-1.0, 1.0))

"""Offline tests for the development-only repair gate."""

from copy import deepcopy
import unittest

from tools.repair_gate import evaluate


def cohort():
    rows = [
        {"case": f"{language}-{i}", "repo": f"owner/repo{i % 5}",
         "language": language, "outcome": "failed", "evidence": "a" * 64,
         "scope": "package", "failure_tags": []}
        for language in ("go", "rust") for i in range(20)
    ]
    baseline = deepcopy(rows)
    for i, row in enumerate(rows + baseline):
        row["evidence"] = f"{i:064x}"
    return rows, baseline


class RepairGateTests(unittest.TestCase):
    def test_no_reuse_within_or_across_arms(self):
        for side in (0, 1):
            pair = cohort()
            pair[side][0]["evidence"] = pair[0][1]["evidence"]
            with self.assertRaises(ValueError):
                evaluate(*pair)

    def test_eligible_and_pure(self):
        rows, baseline = cohort()
        for i in range(5):
            rows[i]["outcome"] = "first" if i % 2 else "model_retry"
        before = deepcopy((rows, baseline))
        result = evaluate(iter(rows), iter(reversed(baseline)))
        self.assertEqual(result, {"decision": "eligible_for_review",
                         "production_authorized": False, "blockers": [],
                         "wins": 5, "losses": 0, "p_value": 0.03125})
        self.assertEqual((rows, baseline), before)

    def test_missing_baseline(self):
        rows, _ = cohort()
        result = evaluate(rows)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["blockers"], ["baseline_absent"])
        self.assertIsNone(result["p_value"])

    def test_four_wins_not_significant(self):
        rows, baseline = cohort()
        for row in rows[:4]:
            row["outcome"] = "first"
        result = evaluate(rows, baseline)
        self.assertEqual(result["p_value"], 0.0625)
        self.assertIn("sign_test_not_significant", result["blockers"])

    def test_ties_and_assisted_are_not_wins(self):
        rows, baseline = cohort()
        rows[0]["outcome"] = "assisted_retry"
        rows[1]["outcome"] = "first"
        baseline[1]["outcome"] = "model_retry"
        result = evaluate(rows, baseline)
        self.assertEqual((result["wins"], result["losses"], result["p_value"]), (0, 0, 1.0))
        self.assertIn("no_net_gain", result["blockers"])

    def test_losses_hold_even_with_significant_gain(self):
        rows, baseline = cohort()
        for row in rows[:10]:
            row["outcome"] = "first"
        baseline[10]["outcome"] = "model_retry"
        result = evaluate(rows, baseline)
        self.assertEqual((result["wins"], result["losses"]), (10, 1))
        self.assertEqual(result["p_value"], 12 / 2048)
        self.assertEqual(result["blockers"], ["autonomous_losses"])
        self.assertEqual(result["decision"], "hold")

    def test_language_minimums(self):
        for language in ("go", "rust"):
            rows, baseline = cohort()
            case = next(row["case"] for row in rows if row["language"] == language)
            result = evaluate([r for r in rows if r["case"] != case],
                              [r for r in baseline if r["case"] != case])
            self.assertIn(f"insufficient_cases_{language}", result["blockers"])
            rows, baseline = cohort()
            for row in rows + baseline:
                if row["language"] == language and row["repo"] == "owner/repo4":
                    row["repo"] = "owner/repo0"
            self.assertIn(f"insufficient_repos_{language}", evaluate(rows, baseline)["blockers"])

    def test_unverified_on_either_side(self):
        for side in (0, 1):
            pair = cohort()
            pair[side][0]["outcome"] = "unverified"
            self.assertIn("unverified", evaluate(*pair)["blockers"])

    def test_invalid_comparisons(self):
        for key, value in (("repo", "other/repo"), ("language", "rust"),
                           ("scope", "subset"), ("evidence", "a" * 64),
                           ("case", "unpaired")):
            with self.subTest(key=key):
                rows, baseline = cohort()
                baseline[0][key] = rows[0][key] if key == "evidence" else value
                with self.assertRaises(ValueError):
                    evaluate(rows, baseline)
        rows, baseline = cohort()
        with self.assertRaises(ValueError):
            evaluate(rows, baseline[:-1])

    def test_invalid_rows_on_either_side(self):
        for side in (0, 1):
            for mutation in ("duplicate", "outcome", "missing", "extra", "evidence", "tags"):
                with self.subTest(side=side, mutation=mutation):
                    pair = cohort()
                    target = pair[side]
                    if mutation == "duplicate":
                        target.append(deepcopy(target[0]))
                    elif mutation == "outcome":
                        target[0]["outcome"] = "passed"
                    elif mutation == "missing":
                        del target[0]["scope"]
                    elif mutation == "extra":
                        target[0]["extra"] = True
                    elif mutation == "evidence":
                        target[0]["evidence"] = "bad"
                    else:
                        target[0]["failure_tags"] = ["bad_tag", "bad_tag"]
                    with self.assertRaises(ValueError):
                        evaluate(*pair)

    def test_empty_baseline_is_present(self):
        result = evaluate([], [])
        self.assertNotIn("baseline_absent", result["blockers"])
        self.assertEqual(result["decision"], "hold")
        self.assertFalse(result["production_authorized"])


if __name__ == "__main__":
    unittest.main()

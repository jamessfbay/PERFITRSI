"""Focused offline tests for paired ranking comparisons."""

import importlib.util
import unittest

from tools.accuracy_pairs import compare


@unittest.skipUnless(importlib.util.find_spec("numpy"), "NumPy is unavailable")
class AccuracyPairsTests(unittest.TestCase):
    def setUp(self):
        self.scores = [index / 19 for index in range(20)]
        self.labels = [index % 2 for index in range(20)]
        self.groups = [index // 2 for index in range(20)]

    def test_identical_rankings(self):
        result = compare(self.scores, self.scores, self.labels, self.groups, 2)
        self.assertEqual(result, {"delta": 0.0, "lower": 0.0, "upper": 0.0,
                                  "draws": 2000, "clusters": 10})
        transformed = [value ** 2 for value in self.scores]
        self.assertEqual(compare(self.scores, transformed, self.labels,
                                 self.groups, 2), result)

    def test_fractional_cutoff_ties(self):
        baseline = [0.5] * 20
        candidate = [1.0] + [0.5] * 18 + [0.0]
        labels = [1] + [0] * 18 + [1]
        result = compare(baseline, candidate, labels, self.groups, 3)
        self.assertAlmostEqual(result["delta"], 1 / 6 - 2 / 20)
        # A tie with only some positive outcomes must receive fractional credit.
        labels = [1, 1] + [0] * 17 + [1]
        result = compare(baseline, candidate, labels, self.groups, 3)
        self.assertAlmostEqual(result["delta"], (1 + 5 / 18) / 6 - 3 / 20)

    def test_grouping_matches_explicit_resampling(self):
        import numpy as np

        # Unequal sizes, ties, and mixed outcomes exercise whole-cluster repeats
        # and a different floor(n / divisor) on each bootstrap sample.
        groups = [100 - cluster * 11 for cluster in range(10)
                  for _ in range(cluster % 4 + 1)]
        labels = [int(index % 3 == 0) for index in range(len(groups))]
        baseline = [(index % 5) / 4 for index in range(len(groups))]
        candidate = [(index % 7) / 6 for index in range(len(groups))]

        def precision(scores, rows):
            slots = len(rows) // 3
            ranked = sorted(rows, key=lambda row: scores[row], reverse=True)
            cutoff = scores[ranked[slots - 1]]
            above = [row for row in rows if scores[row] > cutoff]
            tied = [row for row in rows if scores[row] == cutoff]
            hits = sum(labels[row] for row in above)
            hits += (slots - len(above)) * sum(labels[row] for row in tied) / len(tied)
            return hits / slots

        members = [[row for row, value in enumerate(groups) if value == group]
                   for group in dict.fromkeys(groups)]
        rng = np.random.default_rng(417)
        draws = []
        for _ in range(2000):
            rows = [row for cluster in rng.integers(10, size=10)
                    for row in members[cluster]]
            draws.append(precision(candidate, rows) - precision(baseline, rows))
        result = compare(baseline, candidate, labels, groups, 3)
        expected = np.percentile(draws, [2.5, 97.5], method="linear")
        self.assertAlmostEqual(result["delta"], precision(candidate, list(range(len(groups))))
                               - precision(baseline, list(range(len(groups)))))
        self.assertAlmostEqual(result["lower"], expected[0])
        self.assertAlmostEqual(result["upper"], expected[1])
        self.assertEqual(result, compare(baseline, candidate, labels, groups, 3))
        reverse = compare(candidate, baseline, labels, groups, 3)
        self.assertAlmostEqual(reverse["lower"], -result["upper"])
        self.assertAlmostEqual(reverse["upper"], -result["lower"])

    def test_invalid_inputs(self):
        valid = [self.scores, self.scores, self.labels, self.groups, 2]
        cases = [(0, (0.5,) * 20), (0, []), (1, self.scores[:-1]),
                 (2, self.labels[:-1]), (3, self.groups[:-1]),
                 (3, [0] * 20), (4, 1), (4, 2.0), (4, True), (4, 21)]
        for value in (float("nan"), float("inf"), -0.1, 1.1, "0.5", True, None):
            cases.extend((index, [value] + self.scores[1:]) for index in (0, 1))
        for value in (2, -1, 0.0, True, "1", None):
            cases.append((2, [value] + self.labels[1:]))
        for value in (0.0, True, "1", None):
            cases.append((3, [value] + self.groups[1:]))
        for index, value in cases:
            with self.subTest(index=index, value=value):
                arguments = valid.copy()
                arguments[index] = value
                with self.assertRaises(ValueError):
                    compare(*arguments)
        with self.assertRaises(ValueError):
            compare([], [], [], [], 2)

    def test_zero_slot_bootstrap_sample(self):
        groups = [0] * 100 + list(range(1, 10))
        with self.assertRaisesRegex(ValueError, "Bootstrap sample has zero"):
            compare([0.5] * 109, [0.5] * 109, [1] * 109, groups, 20)


if __name__ == "__main__":
    unittest.main()

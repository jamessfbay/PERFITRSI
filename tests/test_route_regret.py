"""Offline tests for retrospective fixed-route summaries."""

from copy import deepcopy
import unittest

from tools.route_regret import summarize


def row(case="domain", dataset="a" * 64, selected="baseline", slots=10,
        baseline_hits=6, candidate_hits=8):
    return dict(case=case, dataset=dataset, selected=selected, slots=slots,
                baseline_hits=baseline_hits, candidate_hits=candidate_hits)


class RouteRegretTests(unittest.TestCase):
    def test_mixed_routes_and_fractional_ties(self):
        rows = [
            row("z", "0" * 64, "candidate", 10, 8, 3),
            row("b", "1" * 64, "baseline", 10, 2.5, 7.5),
            row("a", "2" * 64, "candidate", 10, 7, 6),
            row("saved", "3" * 64, "baseline", 10, 9, 4),
            row("gain", "4" * 64, "candidate", 10, 1, 8),
            row("tie", "5" * 64, "baseline", 2, 0.5, 0.5),
        ]
        original = deepcopy(rows)
        expected = dict(slots=52, baseline_hits=28, candidate_hits=29,
                        routed_hits=29, oracle_hits=40, avoided_loss=0,
                        regret=11, regressions=["a", "z"],
                        missed_gains=["a", "b", "z"],
                        production_authorized=False)
        self.assertEqual(summarize(rows), expected)
        self.assertEqual(rows, original)
        self.assertEqual(summarize(list(reversed(rows))), expected)
        self.assertIs(summarize(rows)["production_authorized"], False)

    def test_empty(self):
        self.assertEqual(summarize([]), dict(
            slots=0, baseline_hits=0, candidate_hits=0, routed_hits=0,
            oracle_hits=0, avoided_loss=0, regret=0, regressions=[],
            missed_gains=[], production_authorized=False))

    def test_avoided_loss_can_be_positive_or_negative(self):
        self.assertEqual(summarize([row(baseline_hits=9)])["avoided_loss"], 1)
        self.assertEqual(summarize([row()])["avoided_loss"], -2)
        result = summarize([row(selected="candidate")])
        self.assertEqual(result["avoided_loss"], 0)
        self.assertEqual(result["regret"], 0)

    def test_precise_sums_and_small_regret(self):
        rows = [row("large", "0" * 64, slots=10**16,
                    baseline_hits=10**16, candidate_hits=10**16)]
        rows += [row(str(i), str(i) * 64, slots=1,
                     baseline_hits=0, candidate_hits=1) for i in (1, 2)]
        result = summarize(rows)
        self.assertEqual(result["candidate_hits"], 10000000000000002.0)
        self.assertEqual(result["regret"], 2)
        self.assertEqual(result["avoided_loss"], -2)

    def test_invalid_containers_and_keys(self):
        for rows in (None, {}, (), "rows", [None], [[]], [{}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                summarize(rows)
        for key in row():
            invalid = row()
            del invalid[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                summarize([invalid])
        with self.assertRaises(ValueError):
            summarize([dict(row(), raw_data=[])])

    def test_invalid_values(self):
        invalid = {
            "case": ["", "   ", None, 1, []],
            "dataset": ["A" * 64, "g" * 64, "a" * 63, "a" * 65,
                        "a" * 64 + "\n", "", None, 1, []],
            "selected": ["oracle", "Baseline", "", None, True, []],
            "slots": [0, -1, 1.5, 10.0, True, "10", None],
        }
        for key in ("baseline_hits", "candidate_hits"):
            invalid[key] = [-1, 10.1, float("nan"), float("inf"),
                            -float("inf"), True, "1", None, 1j, []]
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        summarize([dict(row(), **{key: value})])

    def test_duplicate_identifiers(self):
        for second in (row(dataset="b" * 64), row(case="other"), row()):
            with self.subTest(second=second), self.assertRaises(ValueError):
                summarize([row(), second])

    def test_zero_and_full_hits(self):
        result = summarize([row(slots=1, baseline_hits=0, candidate_hits=1)])
        self.assertEqual(result["regret"], 1)
        self.assertEqual(result["missed_gains"], ["domain"])
        self.assertEqual(result["regressions"], [])


if __name__ == "__main__":
    unittest.main()

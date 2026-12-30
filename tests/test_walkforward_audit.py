"""Offline tests for time-forward monthly policy audits."""

from copy import deepcopy
import random
import unittest

from tools.walkforward_audit import summarize


def months(n):
    receipts = [f"{i:064x}" for i in range(n)]
    return [
        dict(period=f"{2024 + (10 + i) // 12}-{(10 + i) % 12 + 1:02d}",
             slots=10, baseline_hits=6.0, static_hits=4.0, guarded_hits=7.0,
             selected="baseline", adaptive_hits=6.0, receipt=receipts[i],
             evidence=receipts[max(0, i - 3):i])
        for i in range(n)
    ]


class WalkforwardAuditTests(unittest.TestCase):
    def test_prehistory_is_validated_but_never_scored(self):
        rows = months(8)
        rows[0].update(slots=500, static_hits=500.0)
        result = summarize(rows, warmup=3)
        self.assertEqual(result["slots"], 50)
        self.assertEqual(result["static_hits"], 20)
        self.assertIsNone(result["interval"])
        for count in (True, -1, 8, 2.5):
            with self.assertRaises(ValueError):
                summarize(rows, warmup=count)
        rows[3]["evidence"] = []
        with self.assertRaises(ValueError):
            summarize(rows, warmup=3)

    def test_pooled_precision_and_monthly_losses_across_year_boundary(self):
        rows = months(5)
        rows[0].update(selected="guarded", adaptive_hits=7.0)
        rows[1].update(selected="guarded", guarded_hits=3.5, adaptive_hits=3.5)
        rows[2].update(slots=60, selected="guarded", guarded_hits=0.0, adaptive_hits=0.0)
        original = deepcopy(rows)
        result = summarize(rows)
        self.assertEqual(rows, original)
        self.assertEqual(result["slots"], 100)
        for strategy, hits in (("baseline", 30), ("static", 20),
                               ("guarded", 24.5), ("adaptive", 22.5)):
            self.assertEqual(result[strategy + "_hits"], hits)
            self.assertEqual(result[strategy + "_precision"], hits / 100)
        self.assertEqual(result["adaptive_minus_static"], 0.025)
        self.assertEqual(result["worst_period"], "2024-12")
        self.assertEqual(result["worst_delta_vs_baseline"], -0.25)
        self.assertEqual(result["losses_vs_baseline"], 2)
        self.assertEqual(result["interval_status"], "insufficient")
        self.assertIsNone(result["interval"])
        self.assertIs(result["production_authorized"], False)

    def test_six_months_preserve_paired_constant_difference(self):
        rows = months(6)
        for i, row in enumerate(rows):
            row.update(baseline_hits=i + 2.0, adaptive_hits=i + 2.0, static_hits=float(i))
        result = summarize(rows)
        self.assertEqual(result["interval_status"], "descriptive")
        self.assertEqual(result["interval"], dict(lower=0.2, upper=0.2, draws=2000,
                                                  seed=417, block_months=2))
        self.assertEqual(result["losses_vs_baseline"], 0)
        self.assertEqual(result["worst_period"], rows[0]["period"])
        self.assertIs(result["production_authorized"], False)

    def test_odd_length_moving_blocks_use_resampled_slots_and_local_rng(self):
        rows = months(7)
        for i, delta in enumerate([3, -1, 6, -5, 2, -3, 4]):
            rows[i].update(slots=10 * (i + 1), static_hits=6.0 - delta)
        state = random.getstate()
        result = summarize(rows)
        self.assertEqual(result, summarize(rows))
        self.assertEqual(random.getstate(), state)
        self.assertAlmostEqual(result["interval"]["lower"], -8 / 310)
        self.assertAlmostEqual(result["interval"]["upper"], 11 / 150)

    def test_rejects_bad_history(self):
        rows = months(5)
        a, b, c, d, e = [row["receipt"] for row in rows]
        for i, evidence in ((0, [b]), (1, []), (2, [a, d]), (3, [a, b, c, d]),
                            (4, [b, c, e]), (4, [b, b, d]), (4, [a, c, d]),
                            (4, [b, d]), (4, [d, c, b]), (4, [a, b, c, d])):
            invalid = deepcopy(rows)
            invalid[i]["evidence"] = evidence
            with self.subTest(i=i, evidence=evidence), self.assertRaises(ValueError):
                summarize(invalid)
        rows[-1]["receipt"] = a
        with self.assertRaises(ValueError):
            summarize(rows)

    def test_rejects_duplicate_reversed_and_skipped_months(self):
        for period in ("2024-11", "2024-10", "2025-01"):
            rows = months(2)
            rows[1]["period"] = period
            with self.subTest(period=period), self.assertRaises(ValueError):
                summarize(rows)

    def test_requires_nonempty_rows_with_exact_keys(self):
        row = months(1)[0]
        for rows in ([], None, {}, (row,), [None], [dict(row, extra=True)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                summarize(rows)
        for key in row:
            with self.subTest(key=key), self.assertRaises(ValueError):
                summarize([{k: v for k, v in row.items() if k != key}])

    def test_rejects_invalid_fields_and_selection_mismatches(self):
        invalid = {
            "period": ["0000-01", "2024-00", "2024-13", "2024-2", "2024-11\n", None],
            "receipt": ["A" * 64, "g" * 64, "a" * 63, "a" * 65, None],
            "evidence": [None, (), ""],
            "slots": [0, -1, True, 10.0, "10"],
            "selected": ["static", "guarded", None],
            "adaptive_hits": [6.00000001, 7.0],
        }
        for name in ("baseline", "guarded", "static", "adaptive"):
            invalid.setdefault(name + "_hits", []).extend(
                [-0.1, 10.1, 6, True, "1", None, float("nan"), float("inf"), -float("inf")])
        for key, values in invalid.items():
            for value in values:
                rows = months(1)
                rows[0][key] = value
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    summarize(rows)


if __name__ == "__main__":
    unittest.main()

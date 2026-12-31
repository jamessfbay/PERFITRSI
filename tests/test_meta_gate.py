from itertools import product
import unittest

from tools.meta_gate import evaluate


def panel(winning=10, sizes=(10,) * 10):
    groups = [str(i) for i, size in enumerate(sizes) for _ in range(size)]
    candidate = [int(i < winning and j < 2)
                 for i, size in enumerate(sizes) for j in range(size)]
    return [0] * len(groups), candidate, groups


class MetaGateTests(unittest.TestCase):
    def assert_hold(self, report, blocker):
        self.assertEqual(report["decision"], "hold")
        self.assertIn(blocker, report["blockers"])
        self.assertIs(report["production_authorized"], False)

    def test_three_look_boundary_and_group_ties(self):
        report = evaluate(*panel(5))
        self.assert_hold(report, "not_significant")
        self.assertEqual(report["blockers"], ["not_significant"])
        self.assertEqual(report["p_value"], 1 / 32)
        self.assertEqual(report["adjusted_p_value"], 3 / 32)

        report = evaluate(*panel(6))
        self.assertEqual(report["decision"], "replicate")
        self.assertEqual(report["blockers"], [])
        self.assertIs(report["production_authorized"], False)
        self.assertEqual((report["wins"], report["losses"]), (12, 0))
        self.assertEqual(report["p_value"], 1 / 64)
        self.assertEqual(report["adjusted_p_value"], 3 / 64)
        self.assertEqual(report["worst_group_delta"], 0)

    def test_many_wins_in_one_cluster_are_one_vote(self):
        parent, candidate, groups = panel(0, (1000,) + (10,) * 9)
        candidate[:1000] = [1] * 1000
        report = evaluate(parent, candidate, groups)
        self.assert_hold(report, "not_significant")
        self.assertEqual(report["wins"], 1000)
        self.assertEqual(report["p_value"], 0.5)

    def test_each_support_floor_vetoes_significant_results(self):
        for sizes, reason in (
            ((9,) + (10,) * 9, "insufficient_cases"),
            ((12,) * 9, "insufficient_groups"),
            ((4, 16) + (10,) * 8, "insufficient_group_support"),
        ):
            with self.subTest(reason=reason):
                report = evaluate(*panel(sizes=sizes))
                self.assert_hold(report, reason)
                self.assertEqual(report["blockers"], [reason])

        parent, candidate, groups = panel(0, (5, 15) + (10,) * 8)
        for group in range(9):
            candidate[groups.index(str(group))] = 1
        report = evaluate(parent, candidate, groups)
        self.assert_hold(report, "insufficient_discordant_pairs")
        self.assertEqual(report["blockers"], ["insufficient_discordant_pairs"])
        candidate[groups.index("9")] = 1
        self.assertEqual(evaluate(parent, candidate, groups)["decision"], "replicate")

    def test_worst_group_regression_despite_significant_overall_gain(self):
        parent, candidate, groups = panel(9, (15,) + (10,) * 8 + (5,))
        parent[-1] = 1
        report = evaluate(parent, candidate, groups)
        self.assert_hold(report, "worst_group_regression")
        self.assertEqual(report["worst_group_delta"], -0.2)
        self.assertEqual((report["wins"], report["losses"]), (18, 1))
        self.assertEqual(report["p_value"], 11 / 1024)
        self.assertNotIn("not_significant", report["blockers"])

    def test_loss_cannot_be_offset_by_wins_in_same_group(self):
        parent, candidate, groups = panel()
        parent[2] = 1
        report = evaluate(parent, candidate, groups)
        self.assert_hold(report, "losses")
        self.assertEqual(report["blockers"], ["losses"])
        self.assertEqual(report["worst_group_delta"], 0.1)
        parent[3] = 1
        self.assertEqual(evaluate(parent, candidate, groups)["p_value"], 1 / 512)

    def test_exact_tail_matches_enumeration_including_all_ties(self):
        for n in range(9):
            outcomes = list(product((0, 1), repeat=n))
            for wins in range(n + 1):
                candidate = [1] * wins + [0] * (n - wins)
                parent = [1 - bit for bit in candidate]
                report = evaluate(parent + [1], candidate + [1], list(map(str, range(n + 1))))
                expected = sum(sum(bits) >= wins for bits in outcomes) / len(outcomes)
                self.assertEqual(report["p_value"], expected)
                self.assertEqual(report["adjusted_p_value"], min(1, 3 * expected))
                if wins * 2 <= n:
                    self.assert_hold(report, "no_net_gain")

    def test_invalid_inputs_never_use_partial_evidence(self):
        p, c, g = panel()
        bad = [([], [], []), (None, c, g), (p, tuple(c), g), (p, c, "g" * 100),
               (p[:-1], c, g), (p, c[:-1], g), (p, c, g[:-1])]
        for bit in (True, False, 1.0, "0", -1, 2, None, []):
            bad.extend([(p[:-1] + [bit], c, g), (p, c[:-1] + [bit], g)])
        for group in (None, 1, [], "", "  ", " padded"):
            bad.append((p, c, g[:-1] + [group]))
        for i, inputs in enumerate(bad):
            with self.subTest(i=i):
                report = evaluate(*inputs)
                self.assert_hold(report, "invalid_input")
                self.assertEqual((report["wins"], report["losses"]), (0, 0))
                self.assertEqual(report["p_value"], 1.0)

    def test_order_independent_and_read_only(self):
        inputs = panel(6)
        original = [values[:] for values in inputs]
        result = evaluate(*inputs)
        self.assertEqual(list(inputs), original)
        self.assertEqual(result, evaluate(*(values[::-1] for values in inputs)))

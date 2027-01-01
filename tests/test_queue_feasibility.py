from itertools import combinations, product
import unittest
from tools.queue_feasibility import capacity_bound


class CapacityTests(unittest.TestCase):
    def test_against_exhaustive_oracle(self):
        for slots in range(5):
            queues = [set(q) for q in combinations(range(4),slots)]
            for labels in product((0,1),repeat=4):
                for controls in product(queues,repeat=3):
                    oracle = min(sum((i in q)!=y and any((i in c)==y for c in controls)
                                     for i,y in enumerate(labels)) for q in queues)
                    self.assertEqual(capacity_bound(list(labels),controls,slots)["minimum_regressed_cases"],oracle)

    def test_missing_or_misaligned_controls(self):
        for controls in ([],[{0},set()],[{2}],[{True}]):
            with self.assertRaises(ValueError):
                capacity_bound([0,1],controls,1)

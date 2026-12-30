import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

from perfit_rsi.stream import advance


class StreamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "experiment.sqlite"
        self.config = dict(domain="scheduling",revision="v1",actions=["a","b"],
                           baseline="a",window=2,support=3)

    def append(self, batch, parent=None, reverse=False, block=None):
        rows = [dict(id=f"{batch}-{i}",block=block or batch,features={"size":"m"},
                     scores={"a":int(reverse),"b":int(not reverse)},costs={"a":1,"b":1})
                for i in range(5)]
        return advance(self.db,config=self.config,batch_id=batch,rows=rows,parent=parent)

    def test_fresh_confirmation_then_regression_rolls_back(self):
        first = self.append("1")
        second = self.append("2", first["digest"])
        self.assertEqual(second["status"], "pending_confirmation")
        self.assertEqual(second["champion"]["rules"], [])
        third = self.append("3", second["digest"])
        self.assertEqual(third["status"], "confirmed_shadow")
        self.assertTrue(third["champion"]["rules"])
        self.assertFalse(third["production_authorized"])
        with self.assertRaises(ValueError):
            self.append("4",third["digest"],block="1")
        fourth = self.append("4",third["digest"],reverse=True)
        self.assertEqual(fourth["status"],"rolled_back")
        self.assertEqual(fourth["champion"],first["champion"])
        self.assertEqual(first,self.append("1"))

    def test_pending_rule_fails_confirmation(self):
        one = self.append("1")
        two = self.append("2",one["digest"])
        held = self.append("3",two["digest"],reverse=True)
        self.assertEqual(held["status"],"confirmation_hold")
        self.assertIsNone(held["pending"])
        self.assertEqual(held["champion"],one["champion"])

    def test_concurrent_replay_and_invalid_checkpoint(self):
        with ThreadPoolExecutor(2) as pool:
            a,b = pool.map(self.append, ["1","1"])
        self.assertEqual(a,b)
        with self.assertRaises(ValueError):
            self.append("1",reverse=True)
        with self.assertRaises(ValueError):
            self.append("2")
        self.config["revision"]="v2"
        with self.assertRaises(ValueError):
            self.append("2",a["digest"])
        self.config["revision"]="v1"
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        with db:
            db.execute("UPDATE batches SET cohort='[]'")
        with self.assertRaises(ValueError):
            self.append("2",a["digest"])

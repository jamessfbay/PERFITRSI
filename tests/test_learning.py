import unittest
from perfit_rsi.learning import learn, route, compare, fingerprint


def rows(tag):
    return [dict(id=f"{tag}-{i}", block=tag, features={"kind": "x" if i < 4 else "y"},
                 scores={"base":0, "a":int(i<4), "b":int(i>=4)},
                 costs={"base":1,"a":1,"b":1}) for i in range(7)]


def train(a,b):
    return learn("test",a,b,baseline="base",actions=["base","a","b"],support=2)


class RuleTests(unittest.TestCase):
    def test_hold_does_not_replace_parent(self):
        dev, check = rows("a"), rows("b")
        for r in dev + check:
            if r["features"]["kind"]=="x":
                r["costs"]["b"]=2
            else:
                r["costs"]["a"]=2
        check[0]["scores"].update(base=1, a=0)
        result=train(dev,check)
        self.assertEqual([s["inherited"] for s in result["history"]],[False,True])
        self.assertEqual(result["history"][0]["parent"],result["history"][1]["parent"])
        policy=result["policy"]
        self.assertEqual(fingerprint(policy),result["history"][1]["candidate"])
        self.assertEqual(route(policy,{"kind":"y"},policy["actions"]),"b")
        self.assertEqual(route(policy,{},policy["actions"]),"base")
        self.assertFalse(policy["production_authorized"])
        with self.assertRaises(ValueError):
            route(policy,{},["base"])

    def test_disjoint_groups_and_complete_feedback_required(self):
        with self.assertRaises(ValueError):
            train(rows("x"), rows("x"))
        for field in ("scores","costs"):
            data=rows("a")
            del data[1][field]["a"]
            with self.assertRaises(ValueError):
                train(data,rows("b"))

    def test_counterfactual_scores_and_rollback(self):
        data=rows("a")
        for r in data:
            r["scores"]["a"]=157
            r["scores"]["b"]=128
        valid=rows("b")
        for r in valid:
            r["scores"]["a"]=30
        result=train(data,valid)
        self.assertEqual(result["history"][0]["training_gain"],1099)
        child=result["policy"]
        parent=dict(child,rules=[])
        self.assertEqual(compare(valid,parent,child)["gain"],210)
        self.assertEqual(compare(valid,child,parent)["lost"],7)
        self.assertEqual(train(data,valid),result)

    def test_no_bypass_of_cost_limit(self):
        data=rows("a")
        for r in data:
            r["costs"]["base"]=0
        self.assertEqual(train(data,rows("b"))["history"],[])
        with self.assertRaises(ValueError):
            learn("test",data,rows("b"),actions=["a","b","base"],baseline="base",rounds=6)

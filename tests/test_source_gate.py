"""Run with python3 -I -m unittest discover -s tests -p test_source_gate.py."""

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "source_gate.py"
SPEC = importlib.util.spec_from_file_location("source_gate", SCRIPT)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def fixture(wins=5, losses=0):
    rows = [
        {"id": str(i), "group": "repo" + str(i % 10), "scorable": True,
         "hits": {arm: 0 for arm in gate.ARMS}}
        for i in range(136)
    ]
    for row in rows[:wins]:
        row["hits"]["routed"] = 1
    for row in rows[wins:wins + losses]:
        row["hits"]["hybrid"] = 1
    return {"rows": rows, "indexed": [str(i) for i in range(100)]}


class SourceGateTests(unittest.TestCase):
    def test_eligible_and_panels(self):
        result = gate.evaluate(fixture())
        self.assertEqual(result["decision"], "eligible_for_review")
        self.assertFalse(result["production_authorized"])
        self.assertEqual(result["blockers"], [])
        for name, count in (("full", 136), ("indexed", 100)):
            panel = result[name]
            self.assertEqual((panel["fixed"], panel["lost"], panel["net"]), (5, 0, 5))
            self.assertEqual(panel["rows"], count)
            self.assertEqual(panel["p_value"], 1 / 32)
            self.assertEqual(sum(panel["wins_by_repo"].values()), 5)

    def test_sign_test_and_ties(self):
        panel = gate.evaluate(fixture(3, 1))["full"]
        self.assertEqual(panel["p_value"], 5 / 16)
        self.assertEqual(panel["net"], 2)
        self.assertEqual(gate.evaluate(fixture(0))["full"]["p_value"], 1)

    def test_holds(self):
        cases = [fixture(4), fixture(0), fixture(20, 1), fixture(1, 2)]
        small = fixture()
        small["indexed"].pop()
        cases.append(small)
        few_repos = fixture()
        for row in few_repos["rows"][:100]:
            row["group"] = "one"
        cases.append(few_repos)
        unscorable = fixture()
        unscorable["rows"][99]["scorable"] = False
        cases.append(unscorable)
        empty = fixture(0)
        empty["indexed"] = []
        cases.append(empty)
        for payload in cases:
            with self.subTest(payload=cases.index(payload)):
                result = gate.evaluate(payload)
                self.assertEqual(result["decision"], "hold")
                self.assertTrue(result["blockers"])
                self.assertFalse(result["production_authorized"])

    def test_invalid_inputs(self):
        mutations = [
            lambda p: p["rows"].pop(),
            lambda p: p.update(extra=1),
            lambda p: p["rows"][0].update(extra=1),
            lambda p: p["rows"][0].update(id="1"),
            lambda p: p["rows"][0].update(group=""),
            lambda p: p["rows"][0].update(scorable=1),
            lambda p: p["rows"][0].update(scorable=False),
            lambda p: p["rows"][0]["hits"].update(routed=True),
            lambda p: p["rows"][0]["hits"].update(routed=2),
            lambda p: p["rows"][0]["hits"].update(routed=1.0),
            lambda p: p["rows"][0]["hits"].pop("graph"),
            lambda p: p["rows"][0]["hits"].update(other=0),
            lambda p: p["indexed"].append("unknown"),
            lambda p: p["indexed"].append("0"),
            lambda p: p["indexed"].append([]),
            lambda p: p["rows"][135]["hits"].update(routed=1),
            lambda p: p["rows"][135]["hits"].update(hybrid=1),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                payload = copy.deepcopy(fixture())
                mutate(payload)
                with self.assertRaises(ValueError):
                    gate.evaluate(payload)
        for payload in (None, [], {}, {"rows": [], "indexed": {}}):
            with self.assertRaises(ValueError):
                gate.evaluate(payload)

    def test_cli(self):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT)],
                                input=json.dumps(fixture()), text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), gate.evaluate(fixture()))
        self.assertEqual(result.stderr, "")

    def test_cli_rejects_invalid_json_and_schema(self):
        for value in ('{', '{}', '{"rows":[],"rows":[]}', 'NaN'):
            with self.subTest(value=value):
                result = subprocess.run([sys.executable, "-I", str(SCRIPT)],
                                        input=value, text=True, capture_output=True,
                                        timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("error", json.loads(result.stderr))


if __name__ == "__main__":
    unittest.main()

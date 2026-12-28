import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from perfit_rsi import evaluate


def example(name):
    return json.loads((ROOT / "examples" / name).read_text())


def routing_experiment():
    doc = example("generic.json")
    template = doc["pairs"].pop()
    for i in range(30):
        pair = copy.deepcopy(template)
        pair["case_id"] = f"ticket-{i}"
        pair["snapshot_id"] = f"ticket-{i}-snapshot"
        for arm in ("baseline", "candidate"):
            pair[arm]["evidence_id"] = f"receipt-{i}-{arm}"
        doc["pairs"].append(pair)
    return doc


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.manifest = example("generic-profiles.json")
        self.doc = routing_experiment()

    def test_applies_project_metrics_in_both_directions(self):
        self.assertEqual(evaluate(self.doc, profiles=self.manifest)["verdict"], "test_further")
        for metric, worse in [("coverage", 0.3), ("transfer_count", 3)]:
            with self.subTest(metric=metric):
                doc = copy.deepcopy(self.doc)
                for pair in doc["pairs"]:
                    pair["candidate"][metric] = worse
                self.assertEqual(evaluate(doc, profiles=self.manifest)["verdict"], "reject")

    def test_configuration_stays_separate_from_the_experiment(self):
        self.doc["profiles"] = self.manifest
        with self.assertRaises(ValueError):
            evaluate(self.doc)
        evaluate(self.doc, profiles=self.manifest)
        with self.assertRaises(ValueError):
            evaluate(self.doc)

    def test_rejects_incompatible_and_ambiguous_definitions(self):
        spec = self.manifest["profiles"]["support-routing/v1"]
        for patch in [
            {"primary": "evidence_id"}, {"primary": "cost"}, {"primary": "invalid name"},
            {"protected": {"coverage": "equal"}}, {"protected": {"correct_route": "higher"}},
            {"protected": {"policy_violations": "higher"}}, {"protected": ["coverage"]},
            {"min_cases": 1},
        ]:
            with self.subTest(patch=patch):
                manifest = copy.deepcopy(self.manifest)
                manifest["profiles"]["support-routing/v1"] = {**spec, **patch}
                with self.assertRaises(ValueError):
                    evaluate(self.doc, profiles=manifest)
        for name in ["ctoloop-repair/v1", "bi-handoff/v1", "support"]:
            with self.subTest(name=name):
                manifest = copy.deepcopy(self.manifest)
                manifest["profiles"][name] = spec
                with self.assertRaises(ValueError):
                    evaluate(self.doc, profiles=manifest)

    def test_fingerprint_tracks_only_selected_metric_definition(self):
        a = evaluate(self.doc, profiles=self.manifest)
        manifest = copy.deepcopy(self.manifest)
        spec = manifest["profiles"]["support-routing/v1"]
        spec["protected"] = dict(reversed(spec["protected"].items()))
        manifest["profiles"]["unrelated/v2"] = {"primary": "ok", "protected": {}}
        self.assertEqual(evaluate(self.doc, profiles=manifest), a)
        spec["protected"]["coverage"] = "lower"
        b = evaluate(self.doc, profiles=manifest)
        self.assertNotEqual(a["profile_sha256"], b["profile_sha256"])
        self.assertEqual(a["input_sha256"], b["input_sha256"])
        self.assertEqual(evaluate(example("cto.json")), evaluate(example("cto.json"), profiles=manifest))

    def test_cli_stdin_matches_python_and_diagnoses_bad_config(self):
        args = [os.environ.get("RSI_NATIVE_BIN", str(ROOT / "rsi")), "evaluate", "-", "--profiles"]
        payload = json.dumps(self.doc)
        result = subprocess.run(args + [str(ROOT / "examples/generic-profiles.json")],
                                input=payload, capture_output=True, text=True, check=True)
        expected = json.loads(json.dumps(evaluate(self.doc, profiles=self.manifest)))
        self.assertEqual(json.loads(result.stdout), expected)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text('{"profiles":{},"profiles":{}}')
            result = subprocess.run(args + [str(path)], input=payload, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("duplicate", json.loads(result.stderr)["error"])

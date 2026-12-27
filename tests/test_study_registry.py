"""Exercise the durable approval boundary through independent command invocations."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_study import experiment

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "study_registry.py"
KEYS = ("case_id", "snapshot_id", "unit_id")


def cohort(prefix, wins=30, mode="shadow"):
    doc = experiment(prefix, successes=wins, mode=mode)
    for row in doc["pairs"]:
        row["unit_id"] = "issue/" + row["case_id"]
    return doc


class StudyRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "RSI_NATIVE_BIN" in os.environ:
            cls.binary = os.environ["RSI_NATIVE_BIN"]
            return
        built = subprocess.check_output(["cargo", "build", "--locked", "--bin", "rsi", "--message-format=json"],
                                        cwd=ROOT, text=True)
        cls.binary = next(msg["executable"] for msg in map(json.loads, built.splitlines())
                          if msg.get("executable") and msg["target"]["name"] == "rsi")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.invoke("init")

    def invoke(self, *args, code=0):
        process = subprocess.run([sys.executable, SCRIPT, "--registry", self.path / "registry.db", *args],
                                 text=True, capture_output=True)
        self.assertEqual(process.returncode, code, process.stderr or process.stdout)
        return json.loads(process.stdout or process.stderr)

    def write(self, name, doc):
        path = self.path / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def prepare(self, study_id, training, held, *, code=0, extras=None):
        roster = [{k: r[k] for k in KEYS} for r in held["pairs"]]
        frozen = json.loads(subprocess.check_output([self.binary, "roster", "-"],
                            text=True, input=json.dumps(roster)))["confirmation_cases_sha256"]
        plan = {"schema": "perfit-rsi-study/v2", "sampling_design": "fixed_iid_pairs", "case_unit": "issue",
                "study_id": study_id, "budget_id": "budget", "cost_unit": "calls", "acceptance_contract": "v1",
                "confirmation_cases_sha256": frozen, "development": [training], **(extras or {})}
        return self.invoke("prepare", "--binary", self.binary, self.write("plan.json", plan),
                           self.write("roster.json", roster), code=code)

    def test_approval_resumes_and_replays_first_scored_result(self):
        held = cohort("held", wins=1)
        dev = cohort("dev", mode="synthetic")
        result = self.prepare("trial", dev, held)
        sha = result["selection_sha256"]
        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertEqual(self.invoke("show", "trial")["report"], result)
        path = self.write("outcomes.json", held)
        cmd = ("confirm", "--binary", self.binary, "trial", path)
        self.invoke(*cmd, code=2)
        self.invoke("approve", "trial", "wrong", code=2)
        self.assertEqual(self.invoke("approve", "trial", sha)["workflow_state"], "approved_for_confirmation")
        self.assertEqual(self.invoke("approve", "trial", sha)["selection_sha256"], sha)
        bad = self.write("unplanned.json", cohort("another"))
        self.invoke("confirm", "--binary", self.binary, "trial", bad, code=2)
        blocked = self.invoke(*cmd, code=1)
        self.assertEqual(blocked["status"], "insufficient_evidence")
        self.assertEqual(self.invoke(*cmd, code=1), blocked)
        self.assertEqual(self.invoke("show", "trial")["report"], blocked)
        self.write("outcomes.json", cohort("held"))
        self.invoke(*cmd, code=2)
        self.assertEqual(self.prepare("trial", dev, held, code=1), blocked)
        self.prepare("trial", dev, held, extras={"budget_id": "new-budget"}, code=2)
        self.invoke("init", code=2)

    def test_partial_overlaps_and_role_reversal_stay_blocked(self):
        self.prepare("first", cohort("dev"), cohort("held"))
        for key in KEYS:
            with self.subTest(key=key):
                other = cohort("other")
                other["pairs"][0][key] = cohort("held")["pairs"][0][key]
                self.assertIn(key, self.prepare("next", cohort("dev"), other, code=2)["error"])
        self.prepare("next", cohort("held"), cohort("fresh"), code=2)
        self.prepare("next", cohort("new"), cohort("dev"), code=2)
        self.prepare("next", cohort("dev"), cohort("dev"), code=2)
        self.prepare("next", cohort("dev"), cohort("fresh"))

    def test_only_a_confirmed_recommendation_can_clear_the_final_step(self):
        for i, (wins, kind, status) in enumerate(((30, "shadow", "recommend_review"),
                                                  (0, "shadow", "reject"), (30, "replay", "test_further"))):
            with self.subTest(status=status):
                study_id = f"gate-{i}"
                held = cohort(study_id, wins=wins, mode=kind)
                frozen = self.prepare(study_id, cohort("dev"), held)
                self.invoke("approve", study_id, frozen["selection_sha256"])
                final = self.invoke("confirm", "--binary", self.binary, study_id, self.write("out.json", held),
                                    code=int(status != "recommend_review"))
                self.assertEqual(final["status"], status)

    def test_no_candidate_cannot_unblind_and_concurrent_outcomes_cannot_replace_winner(self):
        held = cohort("independent")
        result = self.prepare("rejected", cohort("training", wins=0), held, code=1)
        self.assertEqual(result["status"], "no_eligible_candidate")
        self.invoke("approve", "rejected", result["selection_sha256"], code=2)
        ready = self.prepare("new", cohort("training"), held)
        self.invoke("approve", "new", ready["selection_sha256"])
        paths = [self.write(f"{wins}.json", cohort("independent", wins=wins)) for wins in (0, 30)]
        def compete(path):
            return subprocess.run([sys.executable, SCRIPT, "--registry", self.path / "registry.db", "confirm",
                                   "--binary", self.binary, "new", path], text=True, capture_output=True)
        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(compete, paths))
        self.assertEqual(sum(proc.returncode == 2 for proc in runs), 1)
        saved = self.invoke("show", "new")["report"]
        finished = next(proc for proc in runs if proc.returncode != 2)
        self.assertEqual(json.loads(finished.stdout), saved)
        self.assertIn(saved["status"], ("reject", "recommend_review"))
        self.assertEqual(finished.returncode, int(saved["status"] != "recommend_review"))

    def test_documented_routing_example_uses_frozen_custom_profile_and_synthetic_evidence(self):
        example = self.path / "fixtures"
        subprocess.run([sys.executable, ROOT / "examples/registry_inputs.py", "--binary", self.binary, example],
                       check=True, capture_output=True)
        manifest = self.path / "profiles.json"
        manifest.write_bytes((ROOT / "examples/generic-profiles.json").read_bytes())
        chosen = self.invoke("prepare", "--binary", self.binary, "--profiles", manifest,
                             example / "plan.json", example / "roster.json")
        self.assertEqual(chosen["selected_version"], "intent-router/v2")
        self.assertEqual(chosen["status"], "awaiting_confirmation")
        manifest.unlink()  # Confirmation must use the stored profile, even after the original moves.
        self.invoke("approve", "routing-example", chosen["selection_sha256"])
        final = self.invoke("confirm", "--binary", self.binary, "routing-example",
                            example / "confirmation.json", code=1)
        self.assertEqual(final["status"], "test_further")

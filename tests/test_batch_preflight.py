import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import batch_preflight


class BatchPreflightTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads((ROOT / "examples/batch-preflight.json").read_text())
        self.binary = Path(os.environ.get("RSI_NATIVE_BIN", ROOT / "target/release/rsi"))
        self.table = batch_preflight.frozen_table(self.fixture["plan"], self.fixture["table"])

    def require_native(self):
        if "RSI_NATIVE_BIN" not in os.environ and not self.binary.exists():
            self.skipTest("build the release binary for native integration")
        batch_preflight.verified_native(self.binary)

    def test_reordered_and_width_dependent_scores_block(self):
        def sorts_indices(context, arm, split, indices):
            return self.table(context, arm, split, sorted(indices))

        def changes_in_batch(context, arm, split, indices):
            values = self.table(context, arm, split, indices)
            return [not v for v in values] if len(indices) > 1 else values

        for scorer in (sorts_indices, changes_in_batch):
            with self.subTest(scorer=scorer.__name__), \
                    patch.object(batch_preflight, "verified_native", return_value=self.binary), \
                    patch.object(batch_preflight, "validate_native_plan"), \
                    self.assertRaisesRegex(ValueError, "score changed"):
                batch_preflight.preflight(self.binary, {"plan": self.fixture["plan"]}, scorer)

    def test_missing_abstained_and_numeric_receipts_block(self):
        for answer in ([], [None], [0]):
            with self.subTest(answer=answer), self.assertRaisesRegex(ValueError, "one explicit boolean"):
                batch_preflight.read_scores(lambda *args: answer, "context", "arm", "control", [0])
        self.assertEqual(batch_preflight.read_scores(lambda *args: [False], "ctx", "arm", "control", [0]), [False])

    def test_fixture_and_native_modes_select_first_qualifier(self):
        self.require_native()
        result = batch_preflight.preflight(self.binary, self.fixture)
        self.assertEqual((result["candidate"], result["terminal"]), ("C", "qualified"))
        self.assertLess(result["batch_host_calls"], result["scalar_host_calls"])
        self.fixture["plan"]["requirements"]["required"] = 0
        self.assertEqual(batch_preflight.preflight(self.binary, self.fixture)["candidate"], "B")
        self.fixture["plan"]["candidates"].reverse()
        self.assertEqual(batch_preflight.preflight(self.binary, self.fixture)["candidate"], "C")

    def test_exhausted_budget_cannot_verify_a_decision(self):
        self.require_native()
        self.fixture["plan"]["budget"] = 0
        with self.assertRaisesRegex(ValueError, "budget exhausted"):
            batch_preflight.preflight(self.binary, self.fixture)

    def test_cli_invokes_local_adapter_without_a_score_table(self):
        self.require_native()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "plan.json"
            path.write_text(json.dumps({"plan": self.fixture["plan"]}))
            adapter = directory / "host.py"
            adapter.write_text(
                "def score(context_id, version, split, indices):\n"
                "    return [version == 'C' for index in indices]\n"
            )
            command = [sys.executable, str(ROOT / "scripts/batch_preflight.py"), str(self.binary),
                       str(path), "--scorer", str(adapter)]
            good = subprocess.run(command, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(good.stdout)["candidate"], "C")
            adapter.write_text("def score(*args):\n    return [None]\n")
            bad = subprocess.run(command, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(json.loads(bad.stderr)["status"], "blocked")

    def test_native_range_check_precedes_loading_adapter(self):
        self.require_native()
        self.fixture["plan"]["requirements"]["control"] = 2 ** 70
        with patch.object(batch_preflight.runpy, "run_path") as load, \
                self.assertRaisesRegex(ValueError, "native plan rejected"):
            batch_preflight.preflight(self.binary, self.fixture, adapter_path=Path("host.py"))
        load.assert_not_called()

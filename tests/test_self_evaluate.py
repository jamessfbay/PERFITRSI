import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from perfit_rsi import selftest


class SelfEvaluationTests(unittest.TestCase):
    def test_self_evaluation_returns_machine_readable_success(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = selftest.main()
        report = json.loads(output.getvalue())
        self.assertEqual([check for check in report["checks"] if not check["passed"]], [])
        self.assertEqual(status, 0)
        self.assertEqual(report["passed"], report["total"])
        self.assertEqual(report["evidence"], "synthetic")

    def test_wrong_expected_verdict_produces_failure(self):
        case = selftest.scenario("sentinel", "cto", 20, 20, "recommend_review")
        output = io.StringIO()
        with patch.object(selftest, "scenarios", return_value=[case]), contextlib.redirect_stdout(output):
            status = selftest.main()
        self.assertEqual(status, 1)
        check = json.loads(output.getvalue())["checks"][0]
        self.assertFalse(check["passed"])
        self.assertEqual(check["actual"]["verdict"], "reject")

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_rsi import EXPECTED_VERSION, verified_native


class NativeExecutableTests(unittest.TestCase):
    def test_bare_name_cannot_use_path(self):
        with self.assertRaisesRegex(ValueError, "absolute path"):
            verified_native("rsi")

    def test_explicit_stale_executable_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrong = Path(tmp) / "rsi"
            wrong.write_text("#!/bin/sh\necho 'rsi 0.2.0'\n")
            wrong.chmod(0o700)
            with self.assertRaisesRegex(ValueError, EXPECTED_VERSION):
                verified_native(wrong)

    def test_version_matches_crate(self):
        self.assertIn(f'version = "{EXPECTED_VERSION.split()[1]}"', (ROOT / "Cargo.toml").read_text())
        if "RSI_NATIVE_BIN" in os.environ:
            binary = Path(os.environ["RSI_NATIVE_BIN"])
            self.assertEqual(verified_native(binary), binary.resolve())

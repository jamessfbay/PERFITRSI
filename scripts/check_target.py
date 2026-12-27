"""Run locked tests and native/reference acceptance checks on this machine."""
import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from native_rsi import EXPECTED_VERSION, verified_native

ROOT = Path(__file__).resolve().parents[1]


def release_executable():
    build = subprocess.run(
        ["cargo", "build", "--release", "--locked", "--bin", "rsi", "--message-format=json-render-diagnostics"],
        cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True,
    )
    for line in build.stdout.splitlines():
        item = json.loads(line)
        if (item.get("reason") == "compiler-artifact" and item["target"]["name"] == "rsi"
                and item.get("executable")):
            return Path(item["executable"])
    raise ValueError("Cargo did not report an rsi executable")


def check_target(binary):
    subprocess.run(["cargo", "test", "--locked"], cwd=ROOT, check=True, stdout=sys.stderr)
    binary = verified_native(binary if binary is not None else release_executable())
    env = dict(os.environ, RSI_NATIVE_BIN=str(binary))
    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
        cwd=ROOT, check=True, env=env, stdout=sys.stderr,
    )
    subprocess.run([binary, "self-test"], check=True, stdout=subprocess.DEVNULL)
    parity = json.loads(subprocess.check_output(
        [sys.executable, ROOT / "scripts/compare_rust.py", binary], text=True
    ))
    return {
        "status": "passed",
        "os": platform.system(), "architecture": platform.machine(),
        "rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(),
        "runtime": EXPECTED_VERSION, "binary": str(binary),
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "cargo_lock_sha256": hashlib.sha256((ROOT / "Cargo.lock").read_bytes()).hexdigest(),
        "reference_cases_matched": parity["matched"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, help="absolute deployed binary path (default: build the locked release)")
    args = parser.parse_args()
    try:
        print(json.dumps(check_target(args.binary), indent=2))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Target verification failed: {error}\n")

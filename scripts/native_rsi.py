"""Resolve the explicit native executable used by host acceptance checks."""
import argparse
from contextlib import contextmanager
import json
import subprocess
from pathlib import Path

EXPECTED_VERSION = "rsi 0.15.0"


def verified_native(path):
    binary = Path(path)
    if not binary.is_absolute():
        raise ValueError("provide the absolute path to the compiled Rust rsi executable")
    try:
        binary = binary.resolve(strict=True)
        if not binary.is_file():
            raise ValueError(f"expected an executable file at {binary}")
        result = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise ValueError(f"could not verify {binary}: {error}") from error
    if result.returncode or result.stdout.strip() != EXPECTED_VERSION:
        raise ValueError(f"{binary} must report {EXPECTED_VERSION!r} from --version")
    return binary


@contextmanager
def session(binary, *args, env=None):
    """Use one request and one reply per line. The caller reconciles any lost reply."""
    with subprocess.Popen([binary, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as p:
        try:
            def send(raw):
                if b"\n" in raw:
                    raise ValueError("expected a single JSON line")
                p.stdin.write(raw + b"\n")
                p.stdin.flush()
                line = p.stdout.readline()
                if not line:
                    raise RuntimeError("session closed without a reply, reconcile before retrying")
                return json.loads(line)
            yield send
        finally:
            p.stdin.close()
            if p.wait(timeout=10):
                raise RuntimeError("session exited abnormally")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    try:
        print(verified_native(args.binary))
    except ValueError as error:
        parser.exit(2, f"{error}\n")

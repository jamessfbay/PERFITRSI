"""Resolve the explicit native executable used by host acceptance checks."""
import argparse
import subprocess
from pathlib import Path

EXPECTED_VERSION = "rsi 0.14.0"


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    try:
        print(verified_native(args.binary))
    except ValueError as error:
        parser.exit(2, f"{error}\n")

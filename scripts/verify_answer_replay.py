"""Reproduce the published answer-quality reports from content-pinned inputs."""
import argparse
import json
import sys
from pathlib import Path

from benchmark_additional_evidence import ARCHIVES4, compare as additional_report
from benchmark_answer_quality import run as answer_report
from benchmark_scope_transfer import replay as scope_report
from compare_answer_gates import compare as gate_report
from native_rsi import EXPECTED_VERSION, verified_native

ROOT = Path(__file__).resolve().parents[1]


def verify(binary, cache, fetch):
    binary = verified_native(binary)
    if not fetch:
        inputs = [name for name, _ in ARCHIVES4.values()] + ["branchcert-sigma.py"]
        missing = [name for name in inputs if not (cache / name).is_file()]
        if missing:
            raise ValueError(f"missing cached inputs (use --fetch to download): {', '.join(missing)}")
    reports = [
        ("RSI_ANSWER_QUALITY.json", answer_report),
        ("RSI_ADDITIONAL_EVIDENCE.json", additional_report),
        ("RSI_ANSWER_GATE_COMPARISON.json", gate_report),
        ("RSI_SCOPE_TRANSFER.json", scope_report),
    ]
    matched = []
    for filename, replay in reports:
        expected = json.loads((ROOT / filename).read_text())
        actual = replay(binary, cache)
        if filename == "RSI_ANSWER_QUALITY.json":
            # The historical artifact records the release that produced it.
            if actual.get("engine_version") != EXPECTED_VERSION:
                raise ValueError("the replay used an unexpected executable")
            actual["engine_version"] = expected["engine_version"]
        if filename == "RSI_SCOPE_TRANSFER.json":
            if actual.get("runtime") != EXPECTED_VERSION:
                raise ValueError("the replay used an unexpected executable")
            actual["runtime"] = expected["runtime"]
        if actual != expected:
            raise ValueError(f"replay differs from {filename}")
        matched.append(filename)
    return {"runtime": EXPECTED_VERSION, "matched_reports": matched}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--fetch", action="store_true", help="download missing pinned inputs")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.binary, args.cache, args.fetch), indent=2))
    except (OSError, ValueError) as error:
        sys.exit(str(error))

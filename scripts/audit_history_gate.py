"""Replay the four-model History vote through review-gate and emit its case-level audit.

Usage: python3 scripts/audit_history_gate.py ABSOLUTE_PATH_TO_RSI CACHE_DIR
The exit status is the native CI verdict. This retrospective archive blocks with 1.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from benchmark_additional_evidence import ARCHIVES4, FOURTH, TEST
from benchmark_answer_quality import REVISION, load
from compare_answer_gates import ensemble_predictions, fit_policy
from native_rsi import verified_native


def observation(version, case_id, correct):
    return {
        "strategy_version": version,
        "evidence_id": f"{REVISION}/{case_id}/{version}",
        "answer_correct": correct,
        # The published model predictions do not record these deployment measurements.
        "contract_passed": None,
        "policy_violations": None,
        "cost": None,
    }


def experiment(binary, cache):
    fit, test, _ = load(cache, test_subject=TEST, archives=ARCHIVES4, split_archives=(FOURTH,))
    policy = fit_policy(binary, list(ARCHIVES4), fit)
    baseline = policy["best_member"]
    candidate = f"weighted/{policy['policy_sha256']}"
    answers = ensemble_predictions(binary, policy, test)
    pairs = []
    for row, answer in zip(test, answers, strict=True):
        case_id = row["id"]
        pairs.append({
            "case_id": case_id,
            "snapshot_id": f"{REVISION}/{case_id}",
            "baseline": observation(baseline, case_id, row["answers"][baseline] == row["label"]),
            "candidate": observation(candidate, case_id, answer == row["label"]),
        })
    return {
        "schema": "perfit-rsi/v1",
        "profile": "answer-quality/v1",
        "scope": "mmlu-pro/history",
        "evidence_kind": "replay",
        "baseline_version": baseline,
        "candidate_version": candidate,
        "pairs": pairs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    profile = Path(__file__).resolve().parents[1] / "examples" / "answer-quality-profiles.json"
    try:
        binary = verified_native(args.binary)
        return subprocess.run(
            [binary, "review-gate", "--profiles", profile, "-"],
            input=json.dumps(experiment(binary, args.cache)),
            text=True,
            check=False,
        ).returncode
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())

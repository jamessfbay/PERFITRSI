"""Test a fixed fourth member on the History split after the primary three-member experiment.

Usage: python3 scripts/benchmark_additional_evidence.py PATH_TO_RSI CACHE_DIR
"""
import argparse
import hashlib
import json
from pathlib import Path

from benchmark_answer_quality import (
    ARCHIVES, CHOICES, MEMBERS, REPOSITORY, REVISION, TRAINING, calibration, check,
    invoke, load, measure, paired, vote,
)

FOURTH = "Gemini-3.1-Pro"
ARCHIVES4 = {**ARCHIVES, FOURTH: (
    "model_outputs_gemini-3.1-pro_5-shots.zip",
    "e396a355dbff60c2dce377d2f7f6b6c21421ce5abe88ea4b5286a7c712517ed5",
)}
TEST = "history"


def compare(binary, cache):
    summaries = {}
    predictions = {}
    cohorts = {}
    for name, archives in (("original", ARCHIVES), ("expanded", ARCHIVES4)):
        members = list(archives)
        fit, holdout, coverage = load(cache, test_subject=TEST, archives=archives, split_archives=(FOURTH,))
        policy = invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-fit/v1", "choices": CHOICES,
                                            "members": members, "cases": fit})
        summaries[name] = measure(binary, policy, fit, holdout, coverage, members)
        cohorts[name] = holdout
        best, odds = calibration(fit, members)
        predictions[name] = [vote(row, best, odds) for row in holdout]
    old, expanded = cohorts["original"], cohorts["expanded"]
    check(len(old) == len(expanded) > 0, "the fourth archive changed the denominator")
    for left, right in zip(old, expanded):
        check(all(left[k] == right[k] for k in ("id", "label", "allowed_choices")), "unmatched question")
        check(all(left["answers"][m] == right["answers"][m] for m in MEMBERS), "original vote changed")
    labels = [r["label"] for r in expanded]
    rescued = sum(r["answers"][FOURTH] == r["label"] and
                  all(r["answers"][m] != r["label"] for m in MEMBERS) for r in expanded)
    recovered_by_vote = sum(pred["weighted"] == row["label"] and
                            all(row["answers"][m] != row["label"] for m in MEMBERS)
                            for row, pred in zip(expanded, predictions["expanded"]))
    old_floor = summaries["original"]["selection_oracle"]["questions_with_no_correct_member"]
    new_floor = summaries["expanded"]["selection_oracle"]["questions_with_no_correct_member"]
    check(old_floor == new_floor + rescued, "oracle improvement does not match novel answers")
    def comparison(a, b):
        return paired([r[a] for r in predictions["original"]], [r[b] for r in predictions["expanded"]], labels)
    return {
        "schema": "perfit-additional-evidence/v1", "repository": REPOSITORY, "revision": REVISION,
        "archive_sha256": {name: digest for name, digest in ARCHIVES4.values()},
        "scripts_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (
            Path(__file__), Path(__file__).with_name("benchmark_answer_quality.py"))},
        "protocol": {"fit": list(TRAINING), "test": TEST, "member_order": list(ARCHIVES4),
                     "design": "Additional member and new subject chosen after observing the primary and "
                               "secondary three-member results, before examining History grades. No new tuning. "
                               "History questions, keys, options and original model answers align across both "
                               "cohorts. No questions or raw generations are distributed.",
                     "primary_fair_comparison": "expanded weighted vs expanded calibration-best single",
                     "same_input_control": "expanded weighted vs expanded unweighted plurality",
                     "response_source": "The archive filename identifies the fourth member and reported five-shot "
                                        "configuration. The experiment uses the published pred field. "
                                        "Its provider configuration and original inference were not independently run."},
        "cohorts": summaries,
        "original_all_wrong_fixed_by_new_member": rescued,
        "original_all_wrong_fixed_by_expanded_vote": recovered_by_vote,
        "original_single_vs_expanded_single": comparison("single","single"),
        "original_weighted_vs_expanded_weighted": comparison("weighted","weighted"),
        "original_single_vs_expanded_weighted": comparison("single","weighted"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.binary.resolve(), args.cache), indent=2, allow_nan=False))

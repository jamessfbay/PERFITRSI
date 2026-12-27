"""Compare the published BranchCert full-table rule and Rust on identical development scores.

Use a fixed parent, candidate order and admission thresholds. Also measure the
selected versions on the common Psychology holdout. Reuse the same development
gate for a retrospective four-member check on History. No fresh inference is needed.
"""
import argparse
from fractions import Fraction
import json
import math
from pathlib import Path

from benchmark_answer_quality import CHOICES, MEMBERS, REVISION, TRAINING, check, invoke, load
from benchmark_additional_evidence import ARCHIVES4, FOURTH, TEST
from benchmark_screen import REV, SIGMA_SHA, checked_source, official_inputs, official_qualifying

ENSEMBLE = "perfit-reliability-weighted"
THRESHOLDS = (Fraction(2, 100), Fraction(-2, 100))


def fit_policy(binary, members, rows):
    cases = [{key: r[key] for key in ("id", "answers", "allowed_choices", "label")} for r in rows]
    return invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-fit/v1", "choices": CHOICES,
                                       "members": members, "cases": cases})


def ensemble_predictions(binary, policy, rows):
    cases = [{key: r[key] for key in ("id", "answers", "allowed_choices")} for r in rows]
    predictions = invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-apply/v1",
                                              "policy": policy, "cases": cases})["predictions"]
    check([p["id"] for p in predictions] == [r["id"] for r in rows], "prediction IDs changed")
    return [p["weighted"] for p in predictions]


def gate_cohort(binary, qualify, members, dev, test, subject_name):
    full_policy = fit_policy(binary, members, dev)
    parent = full_policy["best_member"]
    parts = {s: [row for row in dev if row["subject"] == s] for s in TRAINING}
    # Show the scorer only the other subject's labels. Fit the deployed ensemble
    # on both subjects and score the holdout after admission decisions are frozen.
    columns = {v: {} for v in [*members, ENSEMBLE]}
    gates = {}
    for subject, other, split, threshold in zip(TRAINING, reversed(TRAINING), ("required", "control"), THRESHOLDS):
        panel = parts[subject]
        gates[split] = math.ceil(len(panel) * threshold)
        ensemble = ensemble_predictions(binary, fit_policy(binary, members, parts[other]), panel)
        for v in columns:
            predictions = ensemble if v == ENSEMBLE else [r["answers"][v] for r in panel]
            columns[v][split] = "".join("1" if a == r["label"] else "0" for a, r in zip(predictions, panel))
    challengers = [m for m in members if m != parent]
    rosters = {}
    for name, candidates in (("members_only", challengers), ("members_then_ensemble", [*challengers, ENSEMBLE])):
        scores = {"parent": columns[parent], **{v: columns[v] for v in candidates}}
        doc = {"schema": "perfit-rsi-score-tables/v1",
               "rounds": [{"id": name, "requirements": gates, "table": scores}]}
        table, official_scores = official_inputs(doc)[0]
        qualified = qualify(table, official_scores)
        native = invoke(binary, "screen", doc)["rounds"][0]
        check(qualified == set(native["qualifying"]), "qualification set differs")
        first = next((v for v in candidates if v in qualified), parent)
        rosters[name] = {"priority": candidates, "qualifying": sorted(qualified),
                         "chosen_by_both": first, "development_net_changes": native["candidates"]}
    calculated = ensemble_predictions(binary, full_policy, test)
    errors = {v: sum((a if v == ENSEMBLE else r["answers"][v]) != r["label"]
                     for r, a in zip(test, calculated)) for v in columns}
    for result in rosters.values():
        chosen = result["chosen_by_both"]
        result["holdout_errors"] = errors[chosen]
        result["holdout_error_rate"] = errors[chosen] / len(test)
    return {"parent": parent, "development_cases": {s: len(rs) for s, rs in parts.items()},
            "minimum_net_changes": gates, "holdout_subject": subject_name, "holdout_cases": len(test),
            "holdout_errors_by_policy": errors, "rosters": rosters}


def compare(binary, cache):
    source = checked_source(cache, "branchcert-sigma.py", "branchcert/sigma.py", SIGMA_SHA)
    qualify = official_qualifying(source)
    dev, test, _ = load(cache, include_subject=True)
    primary = gate_cohort(binary, qualify, MEMBERS, dev, test, "psychology")
    check(primary["parent"] == MEMBERS[0], "primary calibration-best parent changed")

    dev, test, _ = load(cache, test_subject=TEST, archives=ARCHIVES4, split_archives=(FOURTH,),
                        include_subject=True)
    secondary = gate_cohort(binary, qualify, list(ARCHIVES4), dev, test, TEST)
    secondary["design"] = (
        "Retrospective application of the pre-existing +2/-2 percentage-point development gate after "
        "the History outcomes were known. The parent is the four-member panel's calibration-best "
        "single member on Business and Economics. All challengers are scored against that fixed parent; "
        "the ensemble predicts each development subject using only the other subject's calibration rows. "
        "History labels do not enter fitting or admission. No new prospective trial is claimed."
    )
    return {"schema": "perfit-answer-gate-comparison/v1", "mmlu_pro_revision": REVISION,
            "branchcert_revision": REV, "branchcert_qualifying_source_sha256": SIGMA_SHA,
            "scope": "Archived full-table qualification. Both gates see the same out-of-fold candidate development scores. "
                     "First qualifying candidate in declared order wins; retain parent if none qualify. "
                     "This replay does not run either system's candidate generation or sequential scorer.",
            **primary, "secondary": secondary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.binary.resolve(), args.cache), indent=2, allow_nan=False))

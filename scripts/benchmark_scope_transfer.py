"""Evaluate a development-fitted agreement router once on archived MMLU-Pro law.

Usage: python3 scripts/benchmark_scope_transfer.py /absolute/path/to/rsi CACHE
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import zipfile

from benchmark_additional_evidence import ARCHIVES4, FOURTH
from benchmark_answer_quality import ARCHIVES, REVISION, TRAINING, cache_file, check, invoke, load
from compare_answer_gates import ensemble_predictions, fit_policy
from native_rsi import EXPECTED_VERSION, verified_native

MEMBERS = list(ARCHIVES4)
TEST = "law"


def public_rows(cache, member):
    filename, digest = ARCHIVES4[member]
    with zipfile.ZipFile(cache_file(cache, filename, digest)) as archive:
        if member == FOURTH:
            files = [f"eval_results/{subject}_result.json" for subject in (*TRAINING, TEST)]
        else:
            files = [name for name in archive.namelist() if name.endswith(".json")]
            check(len(files) == 1, "expected one combined archive")
        rows = {}
        for name in files:
            with archive.open(name) as src:
                for row in json.load(src):
                    if row["category"] not in (*TRAINING, TEST):
                        continue
                    case_id = f"mmlu-pro/{row['question_id']}"
                    check(case_id not in rows, "duplicate case ID in source")
                    rows[case_id] = row
    return rows


def aligned_panels(cache):
    # The original three agree on their task metadata. Freeze their full roster.
    dev, test, coverage = load(cache, test_subject=TEST, archives=ARCHIVES)
    canonical = public_rows(cache, MEMBERS[0])
    additional = public_rows(cache, FOURTH)
    stats = {}
    for split, rows in (("fit", dev), ("test", test)):
        matches = Counter()
        seen_prompts = Counter()
        for row in rows:
            old = canonical[row["id"]]
            fresh = additional.get(row["id"])
            signature = (old["category"], old["question"], tuple(old["options"]))
            seen_prompts[signature] += 1
            answer = None
            if fresh is None:
                matches["missing_id"] += 1
            elif signature != (fresh["category"], fresh["question"], tuple(fresh["options"])):
                matches["changed_task_at_same_id"] += 1
            else:
                check((old["answer"], old["answer_index"]) == (fresh["answer"], fresh["answer_index"]),
                      "conflicting answer key on an exactly matched task")
                matches["aligned"] += 1
                if fresh["pred"] in row["allowed_choices"]:
                    answer = fresh["pred"]
            row["answers"][FOURTH] = answer
        if split == "fit":
            check(matches["aligned"] == len(rows), "development inputs differ between releases")
        stats[split] = {**matches, "reference_rows": len(rows), "unique_prompts_and_options": len(seen_prompts),
                        "fourth_valid_predictions": sum(r["answers"][FOURTH] is not None for r in rows)}
    return dev, test, coverage, stats


def scope(answers):
    # A,B,B,C and C,A,A,B have the same agreement pattern; '-' means abstention.
    groups = {}
    return "/".join("-" if answers[m] is None else str(groups.setdefault(answers[m], len(groups)))
                    for m in MEMBERS)


def learn(binary, development, anchor):
    partitions = defaultdict(list)
    for row in development:
        partitions[scope(row["answers"])].append(row)
    panels = []
    independent = {}
    for name, rows in sorted(partitions.items()):
        def scores(member):
            return "".join("1" if row["answers"][member] == row["label"] else "0" for row in rows)

        candidates = [{"id": m, "scores": scores(m)} for m in MEMBERS if m != anchor]
        baseline = scores(anchor)
        panels.append({"id": name, "baseline": baseline, "candidates": candidates})
        # An equal-budget comparison for the answer pool, with no development regression cap.
        choices = [{"id": anchor, "scores": baseline}, *candidates]
        independent[name] = max(choices, key=lambda c: c["scores"].count("1"))["id"]
    budget = len(development) // 100
    policy = invoke(binary, "scoped-route", {"schema": "perfit-rsi-scoped-route/v1",
                    "baseline_id": anchor, "max_regressions": budget, "scopes": panels})
    routes = {entry["id"]: entry["selected_id"] for entry in policy["scopes"]}
    check(routes.keys() == partitions.keys(), "incomplete fitted routes")
    fixes = broken = 0
    for name, rows in partitions.items():
        for row in rows:
            old = row["answers"][anchor] == row["label"]
            new = row["answers"][routes[name]] == row["label"]
            fixes += int(new and not old)
            broken += int(old and not new)
    check((fixes, broken) == (policy["fixes"], policy["regressions"]) and broken <= budget,
          "incorrect native repair or regression counts")
    return routes, independent, policy


def apply(routes, answers, anchor):
    return answers[routes.get(scope(answers), anchor)]


def paired_result(binary, rows, reference, candidate, name, other):
    return invoke(binary, "error-target", {
        "schema": "perfit-rsi-error-target/v1", "design": "fixed_benchmark", "target_factor": 50,
        "reference": name, "candidate": other,
        "cases": [{"id": row["id"], "reference_correct": a == row["label"],
                   "candidate_correct": b == row["label"]}
                  for row, a, b in zip(rows, reference, candidate, strict=True)]})


def replay(binary, cache):
    development, test, coverage, alignment = aligned_panels(cache)
    vote = fit_policy(binary, MEMBERS, development)
    anchor = vote["best_member"]
    routes, independent, policy = learn(binary, development, anchor)
    answers = [r["answers"] for r in test]
    baseline = [a[anchor] for a in answers]
    constant = all(m == anchor for m in routes.values())
    routed = baseline if constant else [apply(routes, a, anchor) for a in answers]
    check(routed == [apply(routes, a, anchor) for a in answers], "constant shortcut changed a route")
    unbounded = [apply(independent, a, anchor) for a in answers]
    weighted = ensemble_predictions(binary, vote, test)
    counts = Counter(scope(a) for a in answers)
    oracle_errors = sum(r["label"] not in r["answers"].values() for r in test)
    order = sorted(MEMBERS, key=lambda m: -sum(r["answers"][m] == r["label"] for r in development))
    fallback = []
    fallback_slots = 0
    for a in answers:
        answer = None
        for m in order:
            fallback_slots += 1
            answer = a[m]
            if answer is not None:
                break
        fallback.append(answer)
    complete = [i for i, a in enumerate(answers) if all(a[m] is not None for m in MEMBERS)]
    full_rows = [test[i] for i in complete]
    def complete_pair(a, b, first, second):
        return paired_result(binary, full_rows, [a[i] for i in complete], [b[i] for i in complete], first, second)
    return {
        "schema": "perfit-scope-transfer/v1", "source_revision": REVISION,
        "archive_sha256": {name: sha for name, sha in ARCHIVES4.values()},
        "runtime": EXPECTED_VERSION, "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "protocol": {"development_subjects": list(TRAINING), "holdout_subject": TEST, "members": MEMBERS,
                     "scope": "Equality pattern of the four submitted answers, with an explicit abstention token.",
                     "development_regression_cap": "floor(development cases / 100)",
                     "unseen_pattern": "return the strongest member on all development cases",
                     "design": "Subject, four members, primary comparison, and cap fixed before scoring law. "
                               "One retrospective fixed benchmark. Required-answer abstentions count as errors."},
        "original_three_coverage": coverage, "fourth_alignment": alignment,
        "alignment_rule": "Original ID, subject, prompt, ordered options and key must agree. A modified or "
                          "missing fourth record is unavailable on the original task. No pooling duplicates. "
                          "Separately score the complete four-response subset. Unavailability is not a model failure.",
        "anchor": anchor, "development_policy": policy,
        "cases_in_unseen_patterns": sum(n for k, n in counts.items() if k not in routes),
        "holdout_cases": len(test), "no_member_correct": oracle_errors,
        "single_vs_scoped": paired_result(binary, test, baseline, routed, anchor, "scoped"),
        "single_vs_unbounded": paired_result(binary, test, baseline, unbounded, anchor, "uncapped-scope-selection"),
        "single_vs_weighted": paired_result(binary, test, baseline, weighted, anchor, "weighted"),
        "fallback_vs_scoped": paired_result(binary, test, fallback, routed, "first-available-calibration-member", "scoped"),
        "weighted_vs_scoped": paired_result(binary, test, weighted, routed, "weighted", "scoped"),
        "complete_panel": {"cases": len(complete),
                           "single_vs_scoped": complete_pair(baseline, routed, anchor, "scoped"),
                           "single_vs_weighted": complete_pair(baseline, weighted, anchor, "weighted"),
                           "no_member_correct": sum(r["label"] not in r["answers"].values() for r in full_rows)},
        "fallback_control": "Additional diagnostic after detecting archive mismatches. Query members in "
                            "decreasing calibration success order until one returns a valid answer.",
        "response_slots": {"single": len(test), "scoped_with_all_members": len(test)*len(MEMBERS),
                           "scoped_with_constant_route_shortcut": (
                               len(test) if constant else len(test)*len(MEMBERS)),
                           "first_available": fallback_slots,
                           "full_weighted": len(test)*len(MEMBERS), "online_model_calls": 0},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(verified_native(args.binary), args.cache), indent=2, allow_nan=False))

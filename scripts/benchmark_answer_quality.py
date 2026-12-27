"""Replay a frozen three-member ensemble on published MMLU-Pro choices, without inference.

Usage: python3 scripts/benchmark_answer_quality.py PATH_TO_RSI CACHE_DIR
Only aggregate results and content fingerprints are emitted.
"""
import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen
import zipfile

REVISION = "f418b116db00b065c2aea046518d8fcf74d39872"
REPOSITORY = "https://github.com/TIGER-AI-Lab/MMLU-Pro"
SOURCE = f"https://raw.githubusercontent.com/TIGER-AI-Lab/MMLU-Pro/{REVISION}/eval_results/"
# The figures in the archives' leaderboards were not used to select subsets or tune gates.
# The pool, order, domain split and primary comparison were fixed before scoring rows.
ARCHIVES = {
    "Claude-3.5-Sonnet-20241022": (
        "model_outputs_claude-3-5-sonnet-20241022_5shots.json.zip",
        "22c6e8b47fe76212bec6c1e96c52d9a447e90a15874d76f1e3e20c4404a39867",
    ),
    "Gemini-1.5-Pro-002": (
        "model_outputs_gemini-1.5-pro-002_5shots.zip",
        "7d95c116e999dc15012d753e871bbbc8fd4e74b9feb49b992ea55247576af370",
    ),
    "GPT-4o-2024-08-06": (
        "model_outputs_gpt-4o-2024-08-06_5shots.zip",
        "dd48813a4bc40286a2d1c7aa42d288dac9a2b576bbb7b98bd8901f2556b1e9cf",
    ),
}
MEMBERS = list(ARCHIVES)
CHOICES = list("ABCDEFGHIJ")
TRAINING = ("business", "economics")
HELD_OUT = "psychology"
FACTOR = 50


def check(condition, message):
    if not condition:
        raise ValueError(message)


def invoke(binary, command, doc):
    result = subprocess.run([binary, command, "-"], check=True,
                            input=json.dumps(doc), text=True, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def cache_file(cache, name, expected):
    target = cache / name
    if target.is_file():
        check(hashlib.sha256(target.read_bytes()).hexdigest() == expected, f"cache checksum mismatch: {name}")
        return target
    # Validate the whole response before it becomes visible as a cached file.
    with urlopen(SOURCE + name, timeout=90) as response:
        data = response.read()
    check(hashlib.sha256(data).hexdigest() == expected, f"download checksum mismatch: {name}")
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(target)
    return target


def load(cache, *, include_subject=False, test_subject=HELD_OUT, archives=ARCHIVES, split_archives=()):
    members = list(archives)
    cache.mkdir(parents=True, exist_ok=True)
    questions = {}
    presence = {m: set() for m in members}
    counts = {}
    for member, (name, expected) in archives.items():
        path = cache_file(cache, name, expected)
        with zipfile.ZipFile(path) as archive:
            if member in split_archives:
                names = [f"eval_results/{subject}_result.json" for subject in (*TRAINING, test_subject)]
            else:
                names = [entry for entry in archive.namelist() if entry.endswith(".json")]
                check(len(names) == 1, "expected a single published JSON member")
            rows = []
            for part in names:
                with archive.open(part) as src:
                    rows.extend(json.load(src))
        for r in rows:
            subject = r["category"]
            if subject not in (*TRAINING, test_subject):
                continue
            qid = r["question_id"]
            options = r["options"]
            valid = CHOICES[:len(options)]
            label = r["answer"]
            check(type(qid) is int and 2 <= len(options) <= len(CHOICES), "invalid question metadata")
            check(label in valid and valid.index(label) == r["answer_index"], "ambiguous reference label")
            metadata = (subject, r["question"], tuple(options), label)
            if qid not in questions:
                questions[qid] = (metadata, dict.fromkeys(members))
            other, answers = questions[qid]
            check(other == metadata and qid not in presence[member], f"misaligned or duplicate question {qid}")
            presence[member].add(qid)
            answers[member] = r["pred"] if r["pred"] in valid else None

    splits = {"fit": [], "test": []}
    prompts = {"fit": set(), "test": set()}
    for qid, ((subject, prompt, options, label), answers) in sorted(questions.items()):
        split = "test" if subject == test_subject else "fit"
        prompts[split].add(" ".join(prompt.casefold().split()))
        row = {"id": f"mmlu-pro/{qid}", "label": label, "answers": answers,
               "allowed_choices": CHOICES[:len(options)]}
        if include_subject:
            row["subject"] = subject
        splits[split].append(row)
    check(not prompts["fit"].intersection(prompts["test"]), "identical prompts appeared in both splits")
    for name, subjects in (("fit", TRAINING), ("test", (test_subject,))):
        ids = {qid for qid, (meta, _) in questions.items() if meta[0] in subjects}
        counts[name] = {
            "subjects": {s: sum(meta[0] == s for meta, _ in questions.values()) for s in subjects},
            "question_count": len(ids),
            "published_model_rows": {m: len(ids & presence[m]) for m in members},
            "invalid_or_missing_predictions": {
                m: sum(row["answers"][m] is None for row in splits[name]) for m in members
            },
        }
    return splits["fit"], splits["test"], counts


def calibration(rows, members=MEMBERS):
    correct = {m: sum(r["answers"][m] == r["label"] for r in rows) for m in members}
    odds = {}
    for m in members:
        answered = sum(r["answers"][m] is not None for r in rows)
        odds[m] = max(Fraction(1), Fraction((len(CHOICES)-1) * (correct[m]+1),
                                            answered-correct[m]+len(CHOICES)-1))
    return max(members, key=correct.get), odds


def vote(row, best, odds):
    answers = row["answers"]
    single = answers[best]
    counts = Counter(v for v in answers.values() if v is not None)
    if not counts:
        return {"single": single, "plurality": None, "weighted": None}
    def winner(scores):
        high = max(scores.values())
        tied = [a for a in row["allowed_choices"] if a in scores and scores[a] == high]
        return single if single in tied else tied[0]
    products = dict.fromkeys(counts, Fraction(1))
    for member, answer in answers.items():
        if answer is not None:
            products[answer] *= odds[member]
    plurality = winner(counts)
    return {"single": single, "plurality": plurality,
            "weighted": winner(products) if max(products.values()) > 1 else plurality}


def paired(reference, candidate, labels):
    cells = Counter((a == y, b == y) for a, b, y in zip(reference, candidate, labels))
    ref_errors = cells[False, False] + cells[False, True]
    cand_errors = cells[False, False] + cells[True, False]
    return {"questions": len(labels), "both_correct": cells[True, True], "both_wrong": cells[False, False],
            "fixed": cells[False, True], "broken": cells[True, False],
            "reference_errors": ref_errors, "candidate_errors": cand_errors,
            "error_reduction_factor": ref_errors / cand_errors if cand_errors else None,
            "maximum_candidate_errors_for_50x": ref_errors // FACTOR,
            "observed_50x": ref_errors > 0 and FACTOR * cand_errors <= ref_errors}


def replay_dispatch(binary, policy, blind_cases, expected, members=MEMBERS):
    # The scheduler sees only prefixes. This harness owns the archived answers.
    all_rows = {r["id"]: r for r in blind_cases}
    remaining = {r["id"]: {"id": r["id"], "allowed_choices": r["allowed_choices"], "answers": {}}
                 for r in blind_cases}
    paid = Counter()
    per_case = Counter()
    abstentions = 0
    for _ in range(len(members) + 1):
        if not remaining:
            break
        result = invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-next/v1",
                                            "policy": policy, "cases": list(remaining.values())})
        steps = result["steps"]
        check(len(steps) == len(remaining) and {r["id"] for r in steps} == set(remaining),
              "missing or duplicate dispatch step")
        for step in steps:
            qid = step["id"]
            answers = remaining[qid]["answers"]
            check(step["queried_members"] == len(answers), "query accounting mismatch")
            if step["status"] == "decided":
                check(step["prediction"] == expected[qid], f"changed prediction in {qid}")
                per_case[len(answers)] += 1
                del remaining[qid]
            else:
                member = step["next_member"]
                check(step["status"] == "query" and member in members and member not in answers,
                      "invalid repeated query")
                answers[member] = all_rows[qid]["answers"][member]
                abstentions += answers[member] is None
                paid[member] += 1
    check(not remaining, "unresolved examples")
    checks = sum(per_case.values())
    return {"verified_same_weighted_answer": checks, "member_slots_requested": sum(paid.values()),
            "full_member_slots": len(members) * checks, "by_member": dict(sorted(paid.items())),
            "cases_by_query_count": {str(k): v for k, v in sorted(per_case.items())},
            "requested_abstentions": abstentions}


def measure(binary, policy, fit, heldout, coverage, members=MEMBERS):
    blind = [{k: v for k, v in row.items() if k != "label"} for row in heldout]
    result = invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-apply/v1",
                                         "policy": policy, "cases": blind})
    best, odds = calibration(fit, members)
    check(result["best_member"] == best, "wrong calibration-selected comparator")
    predictions = result["predictions"]
    check(len(predictions) == len(heldout), "missing held-out predictions")
    series = {k: [] for k in ("single", "plurality", "weighted")}
    for row, observed in zip(heldout, predictions):
        expected = vote(row, best, odds)
        check(observed["id"] == row["id"], "predictions are not aligned")
        for k in series:
            check(observed[k] == expected[k], f"independent policy disagreement in {row['id']}, {k}")
            series[k].append(observed[k])
    labels = [r["label"] for r in heldout]
    scores = {}
    series.update({m: [r["answers"][m] for r in heldout] for m in members})
    for name, answers in series.items():
        correct = sum(a == y for a, y in zip(answers, labels))
        scores[name] = {"correct": correct, "errors": len(labels)-correct, "accuracy": correct / len(labels),
                        "abstentions": answers.count(None)}
    target = invoke(binary, "error-target", {
        "schema": "perfit-rsi-error-target/v1", "design": "fixed_benchmark", "target_factor": FACTOR,
        "reference": "single", "candidate": "weighted",
        "cases": [{"id": row["id"], "reference_correct": a == y, "candidate_correct": b == y}
                  for row, a, b, y in zip(heldout, series["single"], series["weighted"], labels)],
    })
    primary = paired(series["single"], series["weighted"], labels)
    for key in ("both_correct", "both_wrong", "fixed", "broken", "reference_errors", "candidate_errors"):
        check(target[key] == primary[key], f"error-target confusion mismatch: {key}")
    check(target["observed_target_met"] == primary["observed_50x"], "error-target flag differs")
    expected = {r["id"]: answer for r, answer in zip(heldout, series["weighted"])}
    dispatch = replay_dispatch(binary, policy, blind, expected, members)
    floor = sum(row["label"] not in row["answers"].values() for row in heldout)
    return {"coverage": coverage, "best_member_on_fit": best,
            "independent_rust_predictions_checked": {k: len(labels) for k in ("single", "plurality", "weighted")},
            "holdout_scores": scores, "primary": primary,
            "weighted_plurality_answer_disagreements": sum(a != b for a,b in zip(series["weighted"], series["plurality"])),
            "weighted_vs_plurality": paired(series["plurality"], series["weighted"], labels),
            "plurality_vs_single": paired(series["single"], series["plurality"], labels),
            "selection_oracle": {"questions_with_no_correct_member": floor,
                                 "maximum_correct_for_any_member_selector": len(labels)-floor},
            "native_error_target": target, "lazy_dispatch": dispatch,
            "cost": {"calibration_member_slots": len(fit)*len(members),
                     "published_calibration_response_rows": sum(coverage["fit"]["published_model_rows"].values()),
                     "single_policy_member_slots": len(labels), "ensemble_policy_member_slots": len(labels)*len(members),
                     "published_holdout_response_rows": sum(coverage["test"]["published_model_rows"].values()),
                     "online_inference_calls_made_by_replay": 0, "tokens": None, "dollars": None,
                     "comment": "Slots count intended input responses. Missing archive rows are abstentions. "
                                "Weighted voting and plurality consume the same archived response pool."}}


def run(binary, cache):
    fit, heldout, coverage = load(cache)
    policy = invoke(binary, "ensemble", {"schema": "perfit-rsi-ensemble-fit/v1", "choices": CHOICES,
                                         "members": MEMBERS, "cases": fit})
    primary = measure(binary, policy, fit, heldout, coverage)
    second_fit, transfer, transfer_coverage = load(cache, test_subject="philosophy")
    check(second_fit == fit, "training cohort changed in transfer replay")
    check({r["id"] for r in heldout}.isdisjoint(r["id"] for r in transfer), "transfer IDs overlap primary test")
    secondary = measure(binary, policy, fit, transfer, transfer_coverage)
    return {"schema": "perfit-answer-quality-benchmark/v1",
            "engine_version": subprocess.check_output([binary, "--version"], text=True).strip(),
            "benchmark_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "reference_data": {"repository": REPOSITORY, "revision": REVISION,
                               "archive_sha256": {name: digest for name, digest in ARCHIVES.values()}},
            "protocol": {"fit_subjects": list(TRAINING), "holdout_subject": HELD_OUT,
                         "members_in_order": MEMBERS, "target_factor": FACTOR,
                         "primary": "weighted vs calibration-selected single", "equal_response_budget_control": "plurality",
                         "sampling": "Fixed retrospective subject split, union of published question IDs. "
                                     "Question text, option order and answer key must agree across archives. "
                                     "Missing or invalid member predictions abstain; policy abstentions count as errors."},
            **primary,
            "secondary_transfer": {
                "subject": "philosophy",
                "protocol": "Subject chosen after the primary psychology result, before scoring this subject. "
                            "Exact same fitted policy, roster, answer normalization and comparators. "
                            "Reported separately; the fit cost is shared.",
                **secondary,
            }}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.binary.resolve(), args.cache), indent=2, allow_nan=False))

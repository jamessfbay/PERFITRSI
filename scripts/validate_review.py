"""Replay public paired scores and check diagnostic results against independent counts.

Use --reference-bin for an archived 0.3.0 executable, or omit to use the current
legacy evaluate command. --bi-results is JSON from python -m app.handoff_replay.
"""
import argparse
import json
import math
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from compare_public_rsi import BASE, FRESH, REV, gate, source


def check(condition, message):
    if not condition:
        raise ValueError(message)


def invoke(command, payload=None):
    return json.loads(subprocess.run(command, input=payload, capture_output=True, check=True).stdout)


def compare_document(binary, reference, doc, primary, profiles=None):
    options = ["--profiles", profiles] if profiles else []
    payload = json.dumps(doc, separators=(",", ":")).encode()
    legacy = invoke([reference, "evaluate", "-", *options], payload)
    detailed = invoke([binary, "review", "-", *options], payload)
    diag = detailed.pop("score_diagnostics")
    check(detailed == legacy, "review changed legacy evidence or verdict")
    counts = Counter()
    for pair in doc["pairs"]:
        old, new = (pair[a][primary] for a in ("baseline", "candidate"))
        if old is not None and new is not None:
            counts[old, new] += 1
    gained, lost = counts[False, True], counts[True, False]
    old, new = counts[True, True] + lost, counts[True, True] + gained
    comparable, total = sum(counts.values()), len(doc["pairs"])
    complete = comparable > 0 and comparable == total
    required = max(1, (old+19)//20)
    expected_counts = dict(improved=gained, regressed=lost, both_passed=counts[True, True],
                           both_failed=counts[False, False])
    expected = {"role": "descriptive_only", "total_pairs": total, "comparable_pairs": comparable,
                "counts": expected_counts, "baseline_successes": old, "candidate_successes": new,
                "net_fixes": gained-lost if comparable else None,
                "primary_gain_gate_met": gate(old, new) if complete else None,
                "primary_gate_required_net_fixes": required if complete else None,
                "primary_gate_attainable": required <= total-old if complete else None}
    for key, value in expected.items():
        check(diag[key] == value, f"wrong diagnostic {key}: {diag[key]!r} vs {value!r}")
    if comparable:
        check(math.isclose(diag["absolute_gain"], (gained-lost)/comparable), "wrong absolute gain")
    if comparable < total:
        check(diag["interval_95"] is None, "interval reported for incomplete primary outcomes")
    return detailed["verdict"], diag


def observation(version, reference, **metrics):
    return {"strategy_version": version, "evidence_id": reference, **metrics,
            "cost": None, "contract_passed": None, "policy_violations": None}


def branch_experiment(chain, row, label):
    pairs = []
    old, new = (row["table"][key]["required"] for key in ("parent", label))
    cases = chain["task_ids"]["required"]
    check(len(old) == len(new) == len(cases) and set(old+new) <= {"0", "1"}, "invalid score table")
    for i, task in enumerate(cases):
        pair = {"case_id": task, "snapshot_id": f"{REV}/{task}"}
        source_id = f"{chain['chain']}/{row['round']}"
        pair["baseline"] = observation(row["parent_hash"], f"{source_id}/parent/required/{i}", solved=old[i]=="1")
        pair["candidate"] = observation(row["candidate_hashes"][label],
                                        f"{source_id}/{label}/required/{i}", solved=new[i]=="1")
        pairs.append(pair)
    return {"schema": "perfit-rsi/v1", "profile": "math-replay/v1", "scope": chain["chain"],
            "evidence_kind": "replay", "baseline_version": row["parent_hash"],
            "candidate_version": row["candidate_hashes"][label], "pairs": pairs}


def bi_experiment(path):
    raw = json.loads(path.read_text())
    pairs = []
    for case in raw["holdout"]["rows"]:
        snapshot = raw["split_sha256"]["holdout"] + "/" + case["project"]
        pair = {"case_id": case["project"], "snapshot_id": snapshot}
        for arm, version in (("baseline","A"), ("candidate","C")):
            pair[arm] = observation(version, f"{snapshot}/{version}",
                correct_handoff=case[version] == case["expected"],
                missed_research=case["expected"] == "research" and case[version] != "research")
        pairs.append(pair)
    doc = {"schema": "perfit-rsi/v1", "profile": "bi-handoff/v1", "scope": "handoff-holdout",
           "baseline_version": "A", "candidate_version": "C", "evidence_kind": "synthetic", "pairs": pairs}
    return raw["split_sha256"]["holdout"], doc


def exact_bounds(k, n):
    """Independent direct binomial-tail inversion for small published holdout tables."""
    def tail_root(indices, increasing):
        terms = [(i, math.log(math.comb(n, i))) for i in indices]
        lo, hi = 0., 1.
        for _ in range(50):
            p = (lo+hi)/2
            logp, logq = math.log(p), math.log1p(-p)
            probability = math.fsum(math.exp(coeff+i*logp+(n-i)*logq) for i, coeff in terms)
            if (probability < .0125) == increasing:
                lo = p
            else:
                hi = p
        return (lo+hi)/2
    return (tail_root(range(k, n+1), True) if k else 0.,
            tail_root(range(k+1), False) if k<n else 1.)


def heldout_check(binary, entry):
    values = entry["final_against_noop"]["required"]
    n, w, l = (values[k] for k in ("paired_tasks", "candidate_wins", "candidate_losses"))
    result = invoke([binary, "interval", str(n), str(w), str(l)])
    corners = [p*(2*q-1) for p in exact_bounds(w+l, n) for q in exact_bounds(w, w+l)]
    for k, expected in (("lower", min(corners)), ("upper", max(corners))):
        check(abs(result[k] - expected) < 1e-7, "binomial-tail reference mismatch " + entry["chain"])
    gain = (w-l)/n
    radius = math.sqrt(2*math.log(40)/n)
    return {"chain": entry["chain"], "n": n, "improved": w, "regressed": l, "absolute_gain": gain,
            "primary_gate": gate(values["parent_successes"], values["candidate_successes"]),
            "legacy_interval_95": [max(-1., gain-radius), min(1., gain+radius)],
            "paired_interval_95": [result["lower"], result["upper"]], "method": result["method"]}


def validate(args):
    hashes = {}
    pinned = json.loads((Path(__file__).resolve().parents[1]/"RSI_PUBLIC_RESULTS.json").read_text())["source_sha256"]
    def read(name, relative):
        data = source(args.cache, name, BASE+relative, hashes)
        check(hashes[name] == pinned[name], f"source checksum mismatch: {name}")
        return json.loads(data)
    heldout = read(FRESH, FRESH)
    seen, accepted, verdicts = 0, 0, Counter()
    with tempfile.TemporaryDirectory() as tmp:
        manifest = Path(tmp)/"profiles.json"
        manifest.write_text(json.dumps({"schema":"perfit-rsi-profiles/v1","profiles":{
            "math-replay/v1":{"primary":"solved","protected":{}}}}))
        for entry in heldout["chains"]:
            name = entry["chain"]+".json"
            chain = read(name, "sigma-chain/"+name)
            for row in chain["rounds"]:
                for label in row["candidate_hashes"]:
                    doc = branch_experiment(chain, row, label)
                    verdict, diag = compare_document(args.binary, args.reference_bin, doc, "solved", manifest)
                    verdicts[verdict] += 1
                    accepted += diag["primary_gain_gate_met"]
                    seen += 1
    check(seen == 384 and verdicts == {"insufficient_evidence": seen}, "unexpected cohort or disposition")
    holdout_sha, doc = bi_experiment(args.bi_results)
    verdict, diag = compare_document(args.binary, args.reference_bin, doc, "correct_handoff")
    check(verdict == "insufficient_evidence", "unexpected BI verdict")
    doc["pairs"][0]["candidate"]["correct_handoff"] = None
    partial, _ = compare_document(args.binary, args.reference_bin, doc, "correct_handoff")
    doc["pairs"][0]["candidate"]["contract_passed"] = False
    veto, _ = compare_document(args.binary, args.reference_bin, doc, "correct_handoff")
    check(partial == "insufficient_evidence" and veto == "reject", "negative-control verdict mismatch")
    return {"schema": "perfit-review-validation/v1", "branchcert_revision": REV,
            "branchcert_development": {"candidate_comparisons": seen, "four_cell_counts_verified": seen,
                "legacy_results_preserved": seen, "primary_5pct_passed": accepted, "verdicts": dict(verdicts)},
            "fresh_holdout_descriptive": [heldout_check(args.binary,e) for e in heldout["chains"]],
            "bi_synthetic": {"holdout_sha256": holdout_sha, "verdict": verdict, "diagnostics": diag},
            "bi_injected_controls": {"missing_one_primary": partial, "missing_primary_plus_contract_failure": veto},
            "input_sha256": hashes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--bi-results", required=True, type=Path)
    parser.add_argument("--reference-bin", type=Path)
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    args.reference_bin = (args.reference_bin or args.binary).resolve()
    args.cache.mkdir(parents=True, exist_ok=True)
    print(json.dumps(validate(args), indent=2, allow_nan=False))

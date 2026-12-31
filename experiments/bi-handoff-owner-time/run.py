"""Offline feature-availability and counterfactual stress test, not a host adapter."""
import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PROTOCOL = "owner-time-probe/v1"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def candidate(original, c, meta):
    # Do not change initial research, wait, approval, or decision routing.
    if original["action"] != "Test with a customer" or meta is None:
        return c
    cutoff = date.fromisoformat(meta["as_of"])
    if date.fromisoformat(meta["known_since"]) > cutoff:
        return c
    if meta["source"] == "private_record":
        return "validation"
    if meta["source"] == "official_publication":
        available = date.fromisoformat(meta["available_on"])
        deadline = date.fromisoformat(meta["decision_by"])
        if available <= deadline:
            return "research"  # if future-dated: revisit on release; never dispatch in this probe
        return "validation"
    return c


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bi", type=Path, required=True, help="BI checkout")
    parser.add_argument("--binary", type=Path, required=True, help="native PERFITRSI executable")
    args = parser.parse_args()
    sys.path.insert(0, str(args.bi.resolve() / "services/api"))
    from app.handoff_policy import FROZEN_GUARD
    from app.handoff_replay import FIXTURES, advise, next_action, project_view, read_cases

    def run(cases):
        rows, pairs = [], []
        for case in cases:
            view = project_view(case)
            a = advise(view, "A", FROZEN_GUARD)
            c = advise(view, "C", FROZEN_GUARD)
            meta = case.get("source_meta")
            d = candidate(next_action(**view), c, meta)
            expected = case["expected"]  # used only after predictions
            snap = digest({k: v for k, v in case.items() if k not in ("why", "expected", "project")})
            row = dict(case_id=case["project"], expected=expected, A=a, C=c, D=d)
            rows.append(row)
            pair = dict(case_id=case["project"], snapshot_id=snap)
            for arm, version in (("baseline", "C"), ("candidate", "D")):
                pred = row[version]
                pair[arm] = dict(strategy_version=version, evidence_id=f"{case['project']}/{version}/{snap}",
                                 cost=None, contract_passed=None, policy_violations=None,
                                 correct_handoff=pred == expected, missed_research=expected == "research" and pred != expected)
            pairs.append(pair)
        doc = dict(schema="perfit-rsi/v1", scope="bi-owner-time-probe", profile="bi-handoff/v1",
                   evidence_kind="synthetic", baseline_version="C", candidate_version="D", pairs=pairs)
        gate = subprocess.run([args.binary.resolve(), "review-gate", "-"], input=json.dumps(doc),
                              text=True, capture_output=True)
        if gate.returncode not in (0, 1):
            raise RuntimeError(gate.stderr)
        review = json.loads(gate.stdout)["review"]
        correct = {v: sum(r[v] == r["expected"] for r in rows) for v in "ACD"}
        return dict(n=len(rows), correct=correct, input_sha256=digest(doc), rows=rows,
                    exit=gate.returncode, verdict=review["verdict"], counts=review["score_diagnostics"]["counts"])

    stress = json.loads((HERE / "stress.json").read_text())
    assert len({r["project"] for r in stress}) == len(stress)
    cases = {split: read_cases(FIXTURES / f"handoff_{split}.json") for split in ("dev","holdout")}
    cases["stress"] = stress
    results = {k: run(v) for k, v in cases.items()}
    # Same model-visible BI view but contradictory authored decisions: no router
    # using only these inputs can consistently solve both sides of such a pair.
    groups = {}
    for case in stress:
        key = digest(project_view(case))
        groups.setdefault(key, Counter())[case["expected"]] += 1
    results["unavoidable_errors_without_metadata_on_stress"] = sum(sum(g.values()) - max(g.values()) for g in groups.values())
    print(json.dumps({"protocol": PROTOCOL, "sets": results}, indent=2))


if __name__ == "__main__":
    main()

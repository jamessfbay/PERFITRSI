"""Offline development gate for review of graded localization results."""

import json
import sys
from pathlib import Path

if __package__:
    from .path_gate import compare, unique_object
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from path_gate import compare, unique_object


CANDIDATES = ("anchor", "rrf", "hybrid", "structure")
CONTROLS = ("lexical", "hybrid")
ARMS = set(CANDIDATES + CONTROLS)


def validate(data):
    if not isinstance(data, dict) or data.keys() != {"candidate", "rows"}:
        raise ValueError("invalid input fields")
    if data["candidate"] not in CANDIDATES:
        raise ValueError("invalid candidate")
    if not isinstance(data["rows"], list):
        raise ValueError("invalid rows")

    seen = set()
    for i, row in enumerate(data["rows"]):
        if not isinstance(row, dict) or row.keys() != {"id", "group", "scorable", "hits"}:
            raise ValueError(f"invalid rows[{i}]")
        for key in ("id", "group"):
            value = row[key]
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"invalid rows[{i}].{key}")
        if row["id"] in seen:
            raise ValueError(f"duplicate rows[{i}].id")
        seen.add(row["id"])
        if type(row["scorable"]) is not bool:
            raise ValueError(f"invalid rows[{i}].scorable")
        hits = row["hits"]
        if (not isinstance(hits, dict) or hits.keys() != ARMS
                or any(type(bit) is not int or bit not in (0, 1) for bit in hits.values())):
            raise ValueError(f"invalid rows[{i}].hits")


def sign_p(fixed, lost):
    # P(X >= fixed) for X ~ Binomial(fixed + lost, 1/2). Sum the shorter tail.
    n = fixed + lost
    total = 1 << n
    term, tail = 1, 0
    for k in range(min(fixed, lost + 1)):
        tail += term
        term = term * (n - k) // (k + 1)
    return (total - tail if fixed <= lost else tail) / total


def evaluate(data):
    validate(data)
    rows = data["rows"]
    blockers = []
    if sum(row["scorable"] for row in rows) < 100:
        blockers.append("insufficient_scorable")
    if len({row["group"] for row in rows if row["scorable"]}) < 10:
        blockers.append("insufficient_repos")

    comparisons = {}
    for control in CONTROLS:
        metrics = compare(rows, control, data["candidate"])
        fixed, lost = metrics["fixed"], metrics["lost"]
        wins = metrics["winning_groups"]
        p = sign_p(fixed, lost)
        comparisons[control] = dict(fixed=fixed, lost=lost, net=fixed - lost,
                                    ties=len(rows) - fixed - lost, winning_repos=wins,
                                    sign_p_one_sided=p)
        if fixed <= lost:
            blockers.append(f"{control}:nonpositive_net")
        if p > 0.05:
            blockers.append(f"{control}:not_significant")
        if wins < 2:
            blockers.append(f"{control}:insufficient_winning_repos")
        if lost:
            blockers.append(f"{control}:losses")

    return {
        "decision": "hold" if blockers else "eligible_for_review",
        "production_authorized": False,
        "blockers": blockers,
        "comparisons": comparisons,
    }


def main():
    try:
        data = json.load(sys.stdin, object_pairs_hook=unique_object)
        report = evaluate(data)
    except (ValueError, RecursionError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(report, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

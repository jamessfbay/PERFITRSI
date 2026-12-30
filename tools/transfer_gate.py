"""Read-only development gate for paired FinQA and SWE retrieval scores."""

import json
import sys


ARMS = ("baseline", "lexical", "structure", "hybrid", "coverage")


def validate(data):
    fields = {"rows", "active", "candidate", "parent", "phase"}
    if not isinstance(data, dict) or data.keys() != fields:
        raise ValueError("invalid input fields")
    for key in ("active", "candidate", "parent"):
        if key != "active" and data[key] is None:
            continue
        if data[key] not in ARMS:
            raise ValueError(f"invalid {key}")
    if data["phase"] not in ("shadow", "canary"):
        raise ValueError("invalid phase")
    if not isinstance(data["rows"], list):
        raise ValueError("invalid rows")

    seen = set()
    for i, row in enumerate(data["rows"]):
        if not isinstance(row, dict) or row.keys() != {"id", "group", "hits"}:
            raise ValueError(f"invalid rows[{i}]")
        for key in ("id", "group"):
            if not isinstance(row[key], str) or not row[key]:
                raise ValueError(f"invalid rows[{i}].{key}")
        if row["id"] in seen:
            raise ValueError(f"duplicate rows[{i}].id")
        seen.add(row["id"])
        hits = row["hits"]
        if (not isinstance(hits, dict) or hits.keys() != set(ARMS)
                or any(type(bit) is not int or bit not in (0, 1) for bit in hits.values())):
            raise ValueError(f"invalid rows[{i}].hits")


def sign_p(fixed, lost):
    # Double the smaller Binomial(n, 1/2) tail, excluding tied pairs.
    n = fixed + lost
    term = tail = 1
    for k in range(1, min(fixed, lost) + 1):
        term = term * (n - k + 1) // k
        tail += term
    return min(1.0, 2 * tail / (1 << n))


def compare(rows, left, right):
    baseline_hits = candidate_hits = fixed = lost = 0
    wins = set()
    for row in rows:
        a, b = row["hits"][left], row["hits"][right]
        baseline_hits += a
        candidate_hits += b
        if a < b:
            fixed += 1
            wins.add(row["group"])
        elif a > b:
            lost += 1
    metrics = dict(cases=len(rows), baseline_hits=baseline_hits, candidate_hits=candidate_hits,
                   fixed=fixed, lost=lost)
    info = dict(sign_p_two_sided=sign_p(fixed, lost), winning_groups=len(wins))
    return metrics, info


def evaluate(data):
    validate(data)
    rows, active = data["rows"], data["active"]
    candidate, parent = data["candidate"], data["parent"]
    comparison, info = compare(rows, active, candidate or active)
    parent_check, parent_info = compare(rows, parent or active, active)

    if parent is not None and parent_check["lost"]:
        result = "rolled_back"
    elif candidate is None:
        result = "collecting"
    elif comparison["lost"]:
        result = "rejected_regression"
    elif len(rows) < 100 or len({row["group"] for row in rows}) < 2:
        result = "insufficient"
    elif not comparison["fixed"]:
        result = "no_gain"
    elif data["phase"] == "shadow":
        result = "canary_scheduled"
    else:
        result = "promoted_dev"

    return {
        "result": result,
        "comparison": comparison,
        "parent_check": parent_check,
        "uncertainty": {"comparison": info, "parent_check": parent_info},
    }


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def main():
    try:
        data = json.load(sys.stdin, object_pairs_hook=unique_object)
        report = evaluate(data)
    except (ValueError, RecursionError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read-only development gate for paired full Git path retrieval scores."""

from collections import Counter
import json
import sys


BASELINES = ("explicit", "frequency", "lexical")
CANDIDATES = ("structure", "hybrid")
ARMS = set(BASELINES + CANDIDATES)


def validate(data):
    if not isinstance(data, dict) or data.keys() != {"rows", "candidate"}:
        raise ValueError("invalid input fields")
    if data["candidate"] not in CANDIDATES:
        raise ValueError("invalid candidate")
    if not isinstance(data["rows"], list):
        raise ValueError("invalid rows")

    seen = set()
    for i, row in enumerate(data["rows"]):
        if not isinstance(row, dict) or row.keys() != {"id", "group", "hits", "scorable"}:
            raise ValueError(f"invalid rows[{i}]")
        for key in ("id", "group"):
            if not isinstance(row[key], str) or not row[key].strip():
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


def compare(rows, baseline, candidate):
    baseline_hits = candidate_hits = fixed = lost = 0
    group_net = Counter()
    for row in rows:
        hits = row["hits"]
        before = hits[baseline] if row["scorable"] else 0
        after = hits[candidate] if row["scorable"] else 0
        baseline_hits += before
        candidate_hits += after
        fixed += after > before
        lost += after < before
        group_net[row["group"]] += after - before
    return dict(cases=len(rows), baseline_hits=baseline_hits, candidate_hits=candidate_hits,
                fixed=fixed, lost=lost, net=fixed - lost,
                winning_groups=sum(gain > 0 for gain in group_net.values()))


def evaluate(data):
    validate(data)
    rows, candidate = data["rows"], data["candidate"]
    repos = len({row["group"] for row in rows})
    blockers = []
    if len(rows) < 100:
        blockers.append("insufficient_cases")
    if repos < 10:
        blockers.append("insufficient_repos")

    comparisons = {}
    for baseline in BASELINES:
        metrics = compare(rows, baseline, candidate)
        comparisons[baseline] = metrics
        if metrics["net"] <= 0:
            blockers.append(f"{baseline}:nonpositive_net")
        if metrics["lost"]:
            blockers.append(f"{baseline}:losses")
        if metrics["winning_groups"] < 2:
            blockers.append(f"{baseline}:insufficient_winning_groups")

    return {
        "decision": "hold" if blockers else "eligible_for_canary",
        "blockers": blockers,
        "candidate": candidate,
        "cases": len(rows),
        "repos": repos,
        "unscorable": sum(not row["scorable"] for row in rows),
        "comparisons": comparisons,
        "dev_only": True,
        "production_authorized": False,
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
    print(json.dumps(report, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

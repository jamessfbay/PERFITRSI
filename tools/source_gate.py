"""Offline source gate; review eligibility never authorizes production."""

import json
import math
import sys


ARMS = ("lexical", "hybrid", "anchor", "semantic", "graph", "routed")


def validate(payload):
    """Validate the complete panel before computing any statistics."""
    if type(payload) is not dict or set(payload) != {"rows", "indexed"}:
        raise ValueError("input must contain exactly rows and indexed")
    rows, indexed = payload["rows"], payload["indexed"]
    if type(rows) is not list or len(rows) != 136:
        raise ValueError("rows must contain exactly 136 rows")
    if type(indexed) is not list:
        raise ValueError("indexed must be a list")
    ids = set()
    for row in rows:
        if type(row) is not dict or set(row) != {"id", "group", "scorable", "hits"}:
            raise ValueError("each row must contain exactly id, group, scorable, hits")
        for field in ("id", "group"):
            if type(row[field]) is not str or not row[field].strip():
                raise ValueError(field + " must be a nonempty string")
        if row["id"] in ids:
            raise ValueError("duplicate row id")
        ids.add(row["id"])
        if type(row["scorable"]) is not bool:
            raise ValueError("scorable must be boolean")
        hits = row["hits"]
        if type(hits) is not dict or set(hits) != set(ARMS):
            raise ValueError("hits must contain exactly the six arms")
        if any(type(value) is not int or value not in (0, 1) for value in hits.values()):
            raise ValueError("hits must be integer 0 or 1")
        if not row["scorable"] and any(hits.values()):
            raise ValueError("unscorable rows must have all-zero hits")
    if any(type(item) is not str for item in indexed):
        raise ValueError("indexed ids must be strings")
    selected = set(indexed)
    if len(selected) != len(indexed):
        raise ValueError("duplicate indexed id")
    if not selected <= ids:
        raise ValueError("unknown indexed id")
    for row in rows:
        if row["id"] not in selected and row["hits"]["routed"] != row["hits"]["hybrid"]:
            raise ValueError("routed/hybrid differences are forbidden for unindexed rows")
    return rows, selected


def summarize(rows):
    """One-sided exact sign test: P[Binomial(fixed + lost, 1/2) >= fixed]."""
    fixed = lost = scorable = 0
    wins_by_repo = {}
    for row in rows:
        if not row["scorable"]:
            continue
        scorable += 1
        repo = row["group"]
        wins_by_repo.setdefault(repo, 0)
        change = row["hits"]["routed"] - row["hits"]["hybrid"]
        if change == 1:
            fixed += 1
            wins_by_repo[repo] += 1
        elif change == -1:
            lost += 1
    discordant = fixed + lost
    numerator = sum(math.comb(discordant, k) for k in range(fixed, discordant + 1))
    denominator = 2 ** discordant
    return {
        "rows": len(rows), "scorable": scorable, "repos": len(wins_by_repo),
        "fixed": fixed, "lost": lost, "net": fixed - lost,
        "p_value": numerator / denominator,
        "p_numerator": numerator, "p_denominator": denominator,
        "wins_by_repo": dict(sorted(wins_by_repo.items())),
    }


def evaluate(payload):
    rows, selected = validate(payload)
    full = summarize(rows)
    indexed = summarize([row for row in rows if row["id"] in selected])
    blockers = []
    if indexed["scorable"] < 100:
        blockers.append("indexed panel has fewer than 100 scorable rows")
    if indexed["repos"] < 10:
        blockers.append("indexed panel has fewer than 10 scorable repositories")
    for name, panel in (("full", full), ("indexed", indexed)):
        if panel["lost"]:
            blockers.append(name + " panel has losses")
        if panel["net"] <= 0:
            blockers.append(name + " panel has nonpositive net gain")
        # Compare integers to avoid floating-point threshold decisions.
        if panel["p_numerator"] * 20 > panel["p_denominator"]:
            blockers.append(name + " panel sign-test p-value exceeds 0.05")
    return {
        "decision": "hold" if blockers else "eligible_for_review",
        "production_authorized": False, "blockers": blockers,
        "full": full, "indexed": indexed,
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key: " + key)
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError("invalid JSON constant: " + value)


def main():
    try:
        payload = json.load(sys.stdin, object_pairs_hook=unique_object,
                            parse_constant=reject_constant)
        result = evaluate(payload)
    except (ValueError, RecursionError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

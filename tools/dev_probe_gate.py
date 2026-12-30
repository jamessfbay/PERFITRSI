"""Read-only, independent DEV verdict for one NOX FinQA probe panel."""
import hashlib
import json
import re
import sys


SCOPES = {"available_total", "none", "single", "pair", "dense_context", "dense"}
ACTIONS = {"adaptive", "keep", "lead", "total", "lexical", "adjacent"}
MIN_PANEL = 100


def require(condition, field):
    if not condition:
        raise ValueError(f"invalid {field}")


def validate_policy(policy):
    require(isinstance(policy, dict) and policy.keys() == SCOPES and
            all(action in ACTIONS for action in policy.values()), "policy")


def validate_trial(trial):
    if trial is None:
        return
    require(isinstance(trial, dict) and trial.get("scope") in SCOPES and
            trial.get("phase") in ("shadow", "canary"), "trial")
    validate_policy(trial.get("policy"))
    for field in ("training_cases", "training_fixes"):
        if field in trial:
            require(type(trial[field]) is int and trial[field] >= 0, field)


def bit(value):
    return type(value) is int and value in (0, 1)


def validate(data):
    require(isinstance(data, dict) and data.keys() == {"state", "trial", "rows"}, "input")
    state = data["state"]
    require(isinstance(state, dict), "state")
    validate_policy(state.get("active"))
    require(isinstance(state.get("ancestors"), list), "ancestors")
    for policy in state["ancestors"]:
        validate_policy(policy)
    require(isinstance(state.get("denied"), list) and
            all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k)
                for k in state["denied"]), "denied")
    blocked = state.get("blocked_actions", [])
    require(isinstance(blocked, list) and
            all(isinstance(pair, list) and len(pair) == 2 and
                pair[0] in SCOPES and pair[1] in ACTIONS for pair in blocked), "blocked_actions")
    validate_trial(state.get("trial"))
    validate_trial(data["trial"])
    require(isinstance(data["rows"], list), "rows")
    for i, row in enumerate(data["rows"]):
        require(isinstance(row, dict) and row.get("scope") in SCOPES, f"rows[{i}].scope")
        arms = row.get("arms")
        require(isinstance(arms, list) and len(arms) == 3 and all(map(bit, arms)),
                f"rows[{i}].arms")
        if "hits" in row:
            hits = row["hits"]
            require(isinstance(hits, dict) and hits.keys() == ACTIONS and
                    all(map(bit, hits.values())), f"rows[{i}].hits")


def compare(rows, left=0, right=1):
    baseline = candidate = fixed = lost = 0
    for row in rows:
        a, b = row["arms"][left], row["arms"][right]
        baseline += a
        candidate += b
        fixed += a < b
        lost += a > b
    return dict(cases=len(rows), baseline_hits=baseline, candidate_hits=candidate,
                fixed=fixed, lost=lost)


def uncertainty(metrics):
    fixed, lost, n = metrics["fixed"], metrics["lost"], metrics["cases"]
    changed = fixed + lost
    # Exact two-sided sign test: double the smaller Binomial(changed, 1/2) tail.
    term = tail = 1
    for k in range(1, min(fixed, lost) + 1):
        term = term * (changed - k + 1) // k
        tail += term
    return dict(discordant=changed, hit_rate_delta=(fixed - lost) / n if n else None,
                sign_p_two_sided=min(1.0, 2 * tail / (1 << changed)))


def verdict(state, trial, metrics, parent, rows):
    if state["ancestors"] and parent["lost"]:
        return "rolled_back"
    if trial is None:
        return "collecting"
    if metrics["lost"]:
        return "rejected_regression"
    if len(rows) < MIN_PANEL or not any(r["scope"] == trial["scope"] for r in rows):
        return "insufficient"
    if not metrics["fixed"]:
        return "no_gain"
    if trial["phase"] == "shadow":
        return "canary_scheduled"
    encoded = json.dumps(trial["policy"], sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() in state["denied"]:
        raise ValueError("invalid canary")
    return "promoted_dev"


def evaluate(data):
    validate(data)
    rows = data["rows"]
    metrics, parent = compare(rows), compare(rows, 2, 0)
    return {
        "result": verdict(data["state"], data["trial"], metrics, parent, rows),
        "comparison": metrics, "parent_check": parent,
        "uncertainty": {"comparison": uncertainty(metrics), "parent_check": uncertainty(parent)},
        "dev_only": True, "production_authorized": False,
    }


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def reject_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


def main():
    try:
        data = json.load(sys.stdin, object_pairs_hook=unique_object, parse_constant=reject_constant)
        report = evaluate(data)
    except (ValueError, TypeError, RecursionError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(report, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

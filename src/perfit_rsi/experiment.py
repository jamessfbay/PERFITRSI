"""Versioned JSON boundary. No application imports, storage or dispatch."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict
from fractions import Fraction
from statistics import mean

from .core import _observed_number, evaluate_candidate, exact, report_number


# (primary Boolean observation, protected metrics, lower-is-better metrics)
# An experiment cannot redefine its own gates.
PROFILES = {
    "bi-handoff/v1": ("correct_handoff", ("missed_research",), ("missed_research",)),
    "ctoloop-repair/v1": ("accepted", ("elapsed_ms", "repair_attempts"), ("elapsed_ms", "repair_attempts")),
}
ARMS = ("baseline", "candidate")
RULE_VERSION = "perfit-rsi-rules/1.1"


def obj(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected object")
    return value


def identifier(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{key}: expected nonempty identifier without surrounding whitespace")
    return value


def value(row, key, kind, path, missing):
    v = row.get(key)
    if v is None:
        missing.append(f"{path}.{key}")
    elif kind == "bool" and type(v) is bool:
        return int(v)
    elif kind == "count" and type(v) is int and v >= 0 and _observed_number(v):
        return v
    elif kind == "number" and _observed_number(v) and v >= 0:
        return v
    else:
        raise ValueError(f"{path}.{key}: invalid {kind}")
    return None


def paired_outcomes(pairs, rows, primary):
    improved, regressed = [], []
    both_passed = 0
    for pair, before, after in zip(pairs, rows["baseline"], rows["candidate"]):
        if before[primary] < after[primary]:
            improved.append(pair["case_id"])
        elif before[primary] > after[primary]:
            regressed.append(pair["case_id"])
        elif before[primary]:
            both_passed += 1
    count = len(pairs)
    gain = (len(improved) - len(regressed)) / count
    # One independent paired difference in [-1, 1] per case, fixed sample size.
    radius = math.sqrt(2 * math.log(2 / 0.05) / count)
    return {
        "improved": len(improved), "regressed": len(regressed), "both_passed": both_passed,
        "both_failed": count - both_passed - len(improved) - len(regressed),
        "improved_cases": improved, "regressed_cases": regressed, "absolute_gain": gain,
        "interval_95": {"method": "paired_hoeffding_fixed_n", "lower": max(-1.0, gain - radius),
                        "upper": min(1.0, gain + radius)},
    }


def aggregate(items, primary, protected):
    n = len(items)
    wins = sum(row[primary] for row in items)
    cost = sum(exact(row["cost"]) for row in items)
    return {
        "primary_metric": Fraction(wins, n), "compute_cost": cost,
        "effective_results_per_cost": wins / cost if cost else None,
        "contract_pass_rate": mean(row["contract_passed"] for row in items),
        "policy_violations": sum(row["policy_violations"] for row in items),
        "protected_metrics": {key: sum(exact(row[key]) for row in items) / n for key in protected},
    }


def public_metrics(metrics):
    result = dict(metrics)
    for key in ("primary_metric", "compute_cost", "effective_results_per_cost"):
        if result[key] is not None:
            result[key] = report_number(result[key])
    result["protected_metrics"] = {key: report_number(n) for key, n in metrics["protected_metrics"].items()}
    return result


def evaluate(document: dict, *, profiles=None) -> dict:
    """Evaluate one host-attested, paired cohort. Never authorizes execution."""
    doc = obj(document, "experiment")
    if doc.get("schema") != "perfit-rsi/v1":
        raise ValueError("unsupported schema")
    profile = identifier(doc, "profile")
    registry = PROFILES if profiles is None else profiles
    if profile not in registry:
        raise ValueError("unknown profile")
    scope = identifier(doc, "scope")
    mode = identifier(doc, "evidence_kind")
    if mode not in ("synthetic", "replay", "shadow", "observed"):
        raise ValueError("unknown evidence_kind")
    versions = {arm: identifier(doc, arm + "_version") for arm in ARMS}
    if versions["baseline"] == versions["candidate"]:
        raise ValueError("strategy versions must differ")
    pairs = doc.get("pairs")
    if not isinstance(pairs, list):
        raise ValueError("pairs: expected array")
    primary, protected, lower = registry[profile]
    protected_types = {"bi-handoff/v1": {"missed_research": "bool"},
                       "ctoloop-repair/v1": {"repair_attempts": "count"}}.get(profile, {})
    fields = {primary: "bool", "cost": "number", "contract_passed": "bool", "policy_violations": "count"}
    fields.update({key: protected_types.get(key, "number") for key in protected})
    cases, receipts = set(), set()
    missing, vetoes = [], []
    rows = {arm: [] for arm in ARMS}
    for pair in pairs:
        obj(pair, "pair")
        case = identifier(pair, "case_id")
        identifier(pair, "snapshot_id")
        if case in cases:
            raise ValueError(f"duplicate case_id: {case}")
        cases.add(case)
        for arm in ARMS:
            record = obj(pair.get(arm), f"{case}.{arm}")
            receipt = identifier(record, "evidence_id")
            if receipt in receipts:
                raise ValueError("evidence_id reused")
            receipts.add(receipt)
            if record.get("strategy_version") != versions[arm]:
                raise ValueError(f"{case}.{arm}: wrong strategy attribution")
            row = {key: value(record, key, kind, f"{case}.{arm}", missing) for key, kind in fields.items()}
            if arm == "candidate":
                if row["contract_passed"] == 0:
                    vetoes.append(f"{case}: candidate failed a mandatory check")
                if row["policy_violations"]:
                    vetoes.append(f"{case}: candidate violated policy")
            rows[arm].append(row)
    result = {
        "schema": "perfit-rsi-result/v1", "profile": profile, "scope": scope,
        "versions": versions, "evidence_kind": mode, "sample_size": len(cases),
        "input_sha256": hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
        "rule_version": RULE_VERSION, "missing": missing, "decision": None, "paired": None,
    }
    if not pairs or missing:
        result.update(verdict="reject" if vetoes else "insufficient_evidence",
                      reasons=vetoes + (["No paired cases."] if not pairs else ["Required observations are missing."]))
        return result

    before, after = [aggregate(rows[arm], primary, protected) for arm in ARMS]
    decision = evaluate_candidate(before, after, before["protected_metrics"], len(cases),
                                  required_protected_metrics=protected, lower_is_better=frozenset(lower))
    reasons = vetoes + list(decision.reasons)
    if vetoes:
        verdict = "reject"
    elif len(cases) < 30:
        verdict = "insufficient_evidence"
    elif not decision.passed:
        verdict = "reject"
    elif mode in {"synthetic", "replay"}:
        verdict = "test_further"
        reasons.append("Offline scores alone cannot support promotion.")
    else:
        verdict = "recommend_review"
    result.update(verdict=verdict, reasons=reasons, decision=asdict(decision), paired=paired_outcomes(pairs, rows, primary),
                  metrics={"baseline": public_metrics(before), "candidate": public_metrics(after)})
    return result

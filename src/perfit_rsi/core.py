"""Deterministic promotion rules derived from BI commit 4df047e.

Trusted aggregate inputs only. External callers should use evaluate() instead.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Any


@dataclass(frozen=True)
class PromotionDecision:
    passed: bool
    reasons: list[str]
    relative_gain: float | None
    max_regression: float
    cost_change: float | None
    unverified_metrics: tuple[str, ...] = ()


WORKFLOW_PROTECTED_METRICS = ("completion_rate", "failure_rate", "average_latency_seconds")
LOWER_IS_BETTER = {"failure_rate", "average_latency_seconds"}


def _observed_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def exact(value):
    """Retain the decimal value of a JSON number for threshold comparisons."""
    return Fraction(str(value)) if isinstance(value, float) else Fraction(value)


def report_number(value):
    """The JSON result protocol only represents finite numeric measurements."""
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError("aggregate exceeds the JSON result numeric range") from exc


def protected_metric_gaps(
    candidate: dict[str, Any],
    protected: dict[str, Any],
    required: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Admit only explicit measurements; a missing observation is not a tie."""
    candidate_metrics = candidate.get("protected_metrics")
    candidate_metrics = candidate_metrics if isinstance(candidate_metrics, dict) else {}
    names = sorted(set(protected) | set(required))
    return tuple(
        f"{arm}.{name}"
        for name in names
        for arm, metrics in (("baseline", protected), ("candidate", candidate_metrics))
        if not isinstance(metrics.get(name), Fraction) and not _observed_number(metrics.get(name))
    )


def evaluate_candidate(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    protected: dict[str, Any],
    sample_size: int,
    *,
    required_protected_metrics: tuple[str, ...] = (),
    lower_is_better: frozenset[str] = frozenset(LOWER_IS_BETTER),
) -> PromotionDecision:
    """Apply the protected, deterministic RSI promotion contract."""
    reasons: list[str] = []
    baseline_primary = exact(baseline.get("primary_metric") or 0)
    candidate_primary = exact(candidate.get("primary_metric") or 0)
    gain = candidate_primary - baseline_primary
    relative_gain = gain / abs(baseline_primary) if baseline_primary else None
    if gain <= 0 or gain * 100 < 5 * abs(baseline_primary):
        reasons.append("Primary metric improvement is below 5%.")

    contract_rate = float(candidate.get("contract_pass_rate") or 0)
    if contract_rate < 1.0:
        reasons.append("Schema and contract tests must pass at 100%.")
    if int(candidate.get("policy_violations") or 0) != 0:
        reasons.append("Security or policy violations must be zero.")

    gaps = protected_metric_gaps(candidate, protected, required_protected_metrics)
    if gaps:
        reasons.append("Protected metrics were not verified: " + ", ".join(gaps) + ".")
    candidate_protected = candidate.get("protected_metrics")
    candidate_protected = candidate_protected if isinstance(candidate_protected, dict) else {}
    max_regression = Fraction(0)
    for name, baseline_value in protected.items():
        if f"baseline.{name}" in gaps or f"candidate.{name}" in gaps:
            continue
        before = exact(baseline_value)
        after = exact(candidate_protected[name])
        deterioration = after - before if name in lower_is_better else before - after
        regression = deterioration / abs(before) if before else Fraction(deterioration > 0)
        max_regression = max(max_regression, regression)
        if regression > Fraction(2, 100):
            reasons.append(f"Protected metric {name} regressed by more than 2%.")

    baseline_cost = exact(baseline.get("compute_cost") or 0)
    candidate_cost = exact(candidate.get("compute_cost") or 0)
    cost_change = (candidate_cost - baseline_cost) / baseline_cost if baseline_cost else None
    baseline_efficiency = exact(baseline.get("effective_results_per_cost") or 0)
    candidate_efficiency = exact(candidate.get("effective_results_per_cost") or 0)
    if not baseline_cost and candidate_cost > 0:
        reasons.append("Positive candidate cost versus a zero-cost baseline requires a separate budget rule.")
    elif cost_change is not None and cost_change > Fraction(15, 100) and candidate_efficiency <= baseline_efficiency:
        reasons.append("Compute cost increased by more than 15% without better unit efficiency.")
    if sample_size < 30:
        reasons.append("At least 30 comparable cases are required to recommend promotion.")

    return PromotionDecision(
        passed=not reasons,
        reasons=reasons,
        relative_gain=None if relative_gain is None else report_number(round(relative_gain, 6)),
        max_regression=report_number(round(max_regression, 6)),
        cost_change=None if cost_change is None else report_number(round(cost_change, 6)),
        unverified_metrics=gaps,
    )

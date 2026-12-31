"""Stateless, offline gate for one frozen comparison. See docs/meta-gate.md."""

from collections import Counter
from fractions import Fraction


MIN_CASES = 100
MIN_GROUPS = 10
MIN_GROUP_CASES = 5
MIN_DISCORDANT = 10
ROUNDS = 3
FAMILY_ALPHA = Fraction(1, 20)


def _sign_tail(positive: int, negative: int) -> Fraction:
    """Exact P[Binomial(positive + negative, 1/2) >= positive]."""
    n = positive + negative
    if not positive:
        return Fraction(1)
    # Sum the shorter tail by recurrence; reflect by binomial symmetry.
    term = tail = 1
    for k in range(1, min(negative, positive - 1) + 1):
        term = term * (n - k + 1) // k
        tail += term
    lower = Fraction(tail, 1 << n)
    return lower if negative < positive else 1 - lower


def evaluate(parent: list[int], candidate: list[int], groups: list[str]) -> dict:
    """Compare aligned held-out hits, returning at most a request to replicate."""
    invalid = {
        "decision": "hold", "blockers": ["invalid_input"], "wins": 0, "losses": 0,
        "p_value": 1.0, "adjusted_p_value": 1.0, "production_authorized": False,
    }
    if (any(type(values) is not list for values in (parent, candidate, groups))
            or not parent or not len(parent) == len(candidate) == len(groups)):
        return invalid

    sizes = Counter()
    net = Counter()
    wins = losses = 0
    for before, after, group in zip(parent, candidate, groups, strict=True):
        if (type(before) is not int or before not in (0, 1)
                or type(after) is not int or after not in (0, 1)
                or type(group) is not str or not group or group != group.strip()):
            return invalid
        sizes[group] += 1
        net[group] += after - before
        wins += after > before
        losses += after < before

    # Tasks within a group may be dependent. Each non-tied group votes once.
    positive = sum(delta > 0 for delta in net.values())
    negative = sum(delta < 0 for delta in net.values())
    p = _sign_tail(positive, negative)
    adjusted = min(1, ROUNDS * p)
    worst_delta = min(net[group] / size for group, size in sizes.items())

    blockers = []
    if len(parent) < MIN_CASES:
        blockers.append("insufficient_cases")
    if len(sizes) < MIN_GROUPS:
        blockers.append("insufficient_groups")
    if min(sizes.values()) < MIN_GROUP_CASES:
        blockers.append("insufficient_group_support")
    if wins + losses < MIN_DISCORDANT:
        blockers.append("insufficient_discordant_pairs")
    if wins <= losses:
        blockers.append("no_net_gain")
    if losses:
        blockers.append("losses")
    if negative:
        blockers.append("worst_group_regression")
    if adjusted > FAMILY_ALPHA:
        blockers.append("not_significant")

    return {
        "decision": "hold" if blockers else "replicate",
        "blockers": blockers,
        "wins": wins,
        "losses": losses,
        "cases": len(parent),
        "groups": len(sizes),
        "winning_groups": positive,
        "losing_groups": negative,
        "worst_group_delta": worst_delta,
        "p_value": float(p),
        "adjusted_p_value": float(adjusted),
        "production_authorized": False,
    }

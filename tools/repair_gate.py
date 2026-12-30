"""Offline review eligibility only; this gate never authorizes production."""

from math import comb
import re


_KEYS = {"case", "repo", "language", "outcome", "evidence", "scope", "failure_tags"}
_OUTCOMES = {"first", "model_retry", "assisted_retry", "failed", "unverified"}
_AUTONOMOUS = {"first", "model_retry"}


def _index(rows):
    indexed = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != _KEYS:
            raise ValueError("Rows must have exactly the common schema keys")
        if any(not isinstance(row[key], str) for key in _KEYS - {"failure_tags"}):
            raise ValueError("Row scalar fields must be strings")
        if not row["case"].strip() or not re.fullmatch(r"[^/\s]+/[^/\s]+", row["repo"]):
            raise ValueError("Invalid case or repo")
        if row["language"] not in {"go", "rust"} or row["scope"] not in {
            "package", "subset", "repository"
        }:
            raise ValueError("Invalid language or scope")
        if row["outcome"] not in _OUTCOMES:
            raise ValueError("Invalid outcome")
        if not re.fullmatch(r"[0-9a-f]{64}", row["evidence"]):
            raise ValueError("Invalid evidence")
        if row["evidence"] in seen:
            raise ValueError("Duplicate evidence")
        seen.add(row["evidence"])
        tags = row["failure_tags"]
        if not isinstance(tags, list) or any(
            not isinstance(tag, str) or not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", tag)
            for tag in tags
        ):
            raise ValueError("Invalid failure tags")
        if len(set(tags)) != len(tags):
            raise ValueError("Duplicate failure tags")
        if row["case"] in indexed:
            raise ValueError("Duplicate case ID")
        indexed[row["case"]] = row
    return indexed


def evaluate(rows, baseline=None):
    """Return review eligibility without mutating either input.

    Inputs are iterables of common-schema row dicts. Malformed rows or
    comparisons raise ValueError. Both Go and Rust need 20 cases and 5 repos.
    A win changes a non-autonomous baseline into an autonomous challenger;
    a loss is the reverse. Ties are excluded from the exact one-sided sign
    test, whose null is an equal chance of a win or loss. With no discordant
    pairs p is 1.0; without a baseline it is None. Evidence must be unique
    across both arms. Blockers are stable machine-readable strings.
    """
    challenger = _index(rows)
    reference = None if baseline is None else _index(baseline)
    if reference is not None:
        if challenger.keys() != reference.keys():
            raise ValueError("Baseline and challenger must have identical case IDs")
        baseline_digests = {row["evidence"] for row in reference.values()}
        for case, row in challenger.items():
            previous = reference[case]
            if any(row[key] != previous[key] for key in ("repo", "language", "scope")):
                raise ValueError("Paired repo, language and scope must match")
            if row["evidence"] in baseline_digests:
                raise ValueError("Paired evidence must be separate")

    blockers = []
    wins = losses = 0
    p_value = None
    if reference is None:
        blockers.append("baseline_absent")
    for language in ("go", "rust"):
        group = [row for row in challenger.values() if row["language"] == language]
        if len(group) < 20:
            blockers.append(f"insufficient_cases_{language}")
        if len({row["repo"].casefold() for row in group}) < 5:
            blockers.append(f"insufficient_repos_{language}")
    if any(row["outcome"] == "unverified" for row in challenger.values()) or (
        reference is not None
        and any(row["outcome"] == "unverified" for row in reference.values())
    ):
        blockers.append("unverified")
    if reference is not None:
        for case, row in challenger.items():
            current = row["outcome"] in _AUTONOMOUS
            previous = reference[case]["outcome"] in _AUTONOMOUS
            wins += int(current and not previous)
            losses += int(previous and not current)
        discordant = wins + losses
        p_value = sum(comb(discordant, k) for k in range(wins, discordant + 1)) / (2 ** discordant)
        if losses:
            blockers.append("autonomous_losses")
        if wins <= losses:
            blockers.append("no_net_gain")
        if p_value > 0.05:
            blockers.append("sign_test_not_significant")
    return {
        "decision": "hold" if blockers else "eligible_for_review",
        "production_authorized": False,
        "blockers": blockers,
        "wins": wins,
        "losses": losses,
        "p_value": p_value,
    }

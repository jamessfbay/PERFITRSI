"""Offline audit of monthly, time-forward policy results."""

from math import fsum, isfinite
from random import Random
import re
from statistics import quantiles


STRATEGIES = ("baseline", "static", "guarded", "adaptive")
HITS = tuple(f"{name}_hits" for name in STRATEGIES)
KEYS = {"period", "slots", "selected", "receipt", "evidence", *HITS}


def _validate(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("rows must be a nonempty list")
    previous = None
    seen, recent = set(), []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != KEYS:
            raise ValueError("Each row must contain exactly the required keys")
        period = row["period"]
        if (not isinstance(period, str)
                or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", period)
                or period.startswith("0000")):
            raise ValueError("period must be a valid YYYY-MM")
        month = int(period[:4]) * 12 + int(period[5:])
        if previous is not None and month != previous + 1:
            raise ValueError("Periods must be consecutive and increasing")
        previous = month

        receipt = row["receipt"]
        if (not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt)
                or receipt in seen):
            raise ValueError("Expected a unique lowercase SHA256 receipt")
        if not isinstance(row["evidence"], list) or row["evidence"] != recent:
            raise ValueError("Evidence must match the last three prior receipts in order")
        seen.add(receipt)
        recent = recent[-2:] + [receipt]

        slots = row["slots"]
        if type(slots) is not int or slots <= 0:
            raise ValueError("slots must be a positive integer")
        for key in HITS:
            value = row[key]
            if type(value) is not float or not isfinite(value) or not 0 <= value <= slots:
                raise ValueError(f"{key} must be a finite float in [0, slots]")
        selected = row["selected"]
        if selected not in ("baseline", "guarded"):
            raise ValueError("selected must be baseline or guarded")
        if row["adaptive_hits"] != row[f"{selected}_hits"]:
            raise ValueError("adaptive_hits must match the selected strategy")


def _interval(deltas, slots):
    """Paired moving-block bootstrap; truncate the last block for odd lengths."""
    rng = Random(417)
    n = len(slots)
    draws = []
    for _ in range(2000):
        indices = []
        for _ in range((n + 1) // 2):
            start = rng.randrange(n - 1)
            indices.extend((start, start + 1))
        indices = indices[:n]
        draws.append(fsum(deltas[i] for i in indices) / sum(slots[i] for i in indices))
    cuts = quantiles(draws, n=40, method="inclusive")
    return {"lower": cuts[0], "upper": cuts[-1], "draws": len(draws),
            "block_months": 2, "seed": 417}


def summarize(rows, *, warmup=0):
    """Return pooled precision and a descriptive 95% interval vs static.

    Losses and the worst period use monthly adaptive minus baseline precision,
    with the earliest period breaking ties. Validate the entire evidence chain
    before dropping settled prehistory from every performance calculation.
    """
    try:
        _validate(rows)
        if type(warmup) is not int or not 0 <= warmup < len(rows):
            raise ValueError("expected a nonnegative warmup and at least one evaluation period")
        rows = rows[warmup:]
        slots = [row["slots"] for row in rows]
        total = sum(slots)
        hits = {key: fsum(row[key] for row in rows) for key in HITS}
        precision = {f"{s}_precision": hits[f"{s}_hits"] / total for s in STRATEGIES}
        deltas = [r["adaptive_hits"] - r["static_hits"] for r in rows]
        margins = [(r["adaptive_hits"] - r["baseline_hits"]) / r["slots"]
                   for r in rows]
        worst = min(range(len(rows)), key=margins.__getitem__)
        return {
            "slots": total, **hits, **precision,
            "adaptive_minus_static": fsum(deltas) / total,
            "interval_status": "descriptive" if len(rows) >= 6 else "insufficient",
            "interval": _interval(deltas, slots) if len(rows) >= 6 else None,
            "worst_period": rows[worst]["period"],
            "worst_delta_vs_baseline": margins[worst],
            "losses_vs_baseline": sum(margin < 0 for margin in margins),
            "production_authorized": False,
        }
    except OverflowError as exc:
        raise ValueError("Counts exceed the finite numeric range") from exc

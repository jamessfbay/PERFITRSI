"""Retrospective summaries of fixed routes, using aggregate counts only."""

from math import fsum, isfinite
from numbers import Real
import re


def summarize(rows):
    """Summarize one aggregate row per domain without changing any selection.

    The oracle chooses the best count per domain only in hindsight; this
    report neither tunes routes nor authorizes production. Empty input returns
    zero totals. Invalid input raises ValueError. Input rows are not modified.
    """
    keys = {"case", "dataset", "selected", "slots", "baseline_hits",
            "candidate_hits"}
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    cases, datasets = set(), set()
    baseline, candidate, routed, oracle = [], [], [], []
    regressions, missed_gains = [], []
    slots = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != keys:
            raise ValueError("Each row must contain exactly the required keys")
        case, dataset = row["case"], row["dataset"]
        if not isinstance(case, str) or not case.strip() or case in cases:
            raise ValueError("case must be a unique nonempty string")
        if (not isinstance(dataset, str)
                or re.fullmatch(r"[0-9a-f]{64}", dataset) is None
                or dataset in datasets):
            raise ValueError("dataset must be a unique lowercase SHA256 digest")
        if row["selected"] not in ("baseline", "candidate"):
            raise ValueError("selected must be baseline or candidate")
        count = row["slots"]
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError("slots must be a positive integer")
        b, c = row["baseline_hits"], row["candidate_hits"]
        for value in (b, c):
            try:
                valid = (not isinstance(value, bool) and isinstance(value, Real)
                         and 0 <= value <= count and isfinite(value))
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("Hits must be finite numbers in [0, slots]")
        r = b if row["selected"] == "baseline" else c
        o = max(b, c)
        cases.add(case)
        datasets.add(dataset)
        slots += count
        baseline.append(b)
        candidate.append(c)
        routed.append(r)
        oracle.append(o)
        if r < b:
            regressions.append(case)
        if r < o:
            missed_gains.append(case)
    return {
        "slots": slots,
        "baseline_hits": fsum(baseline),
        "candidate_hits": fsum(candidate),
        "routed_hits": fsum(routed),
        "oracle_hits": fsum(oracle),
        "avoided_loss": fsum(r - c for r, c in zip(routed, candidate)),
        "regret": fsum(o - r for o, r in zip(oracle, routed)),
        "regressions": sorted(regressions),
        "missed_gains": sorted(missed_gains),
        "production_authorized": False,
    }

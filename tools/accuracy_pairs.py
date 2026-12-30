"""Offline paired cluster bootstrap for precision at a fixed ranking fraction."""

import math
from numbers import Integral, Real


def compare(baseline, candidate, labels, groups, divisor):
    """Return candidate-minus-baseline precision and a percentile interval.

    Inputs are aligned, nonempty lists. Probabilities must be finite in [0, 1],
    labels binary integers, and group IDs integers (booleans are not accepted).
    At least ten distinct groups and an integer divisor >= 2 are required.
    Exact cutoff ties contribute their uniform expected number of hits.

    NumPy is imported only when called and is an optional dependency of this
    module; an unavailable installation raises ImportError. The local RNG uses
    seed 417 for 2000 whole-cluster, paired draws. Percentiles use linear
    interpolation. A zero-slot original sample or bootstrap replicate raises
    ValueError because its precision is undefined.
    """
    inputs = (baseline, candidate, labels, groups)
    if any(not isinstance(values, list) for values in inputs):
        raise ValueError("Inputs must be lists")
    n = len(labels)
    if not n or any(len(values) != n for values in inputs):
        raise ValueError("Inputs must be nonempty and aligned")
    if (isinstance(divisor, bool) or not isinstance(divisor, Integral)
            or divisor < 2):
        raise ValueError("divisor must be an integer >= 2")
    divisor = int(divisor)
    if n // divisor == 0:
        raise ValueError("Original sample has zero ranking slots")
    for scores in (baseline, candidate):
        if any(isinstance(value, bool) or not isinstance(value, Real)
               or not 0 <= value <= 1 or not math.isfinite(value)
               for value in scores):
            raise ValueError("Probabilities must be finite numbers in [0, 1]")
    if any(isinstance(value, bool) or not isinstance(value, Integral)
           or value not in (0, 1) for value in labels):
        raise ValueError("Labels must be binary integers")
    if any(isinstance(value, bool) or not isinstance(value, Integral)
           for value in groups):
        raise ValueError("Cluster IDs must be integers")
    cluster_ids = {group: index for index, group in enumerate(dict.fromkeys(groups))}
    clusters = len(cluster_ids)
    if clusters < 10:
        raise ValueError("At least ten distinct clusters are required")

    import numpy as np

    membership = np.array([cluster_ids[group] for group in groups])
    outcomes = np.asarray(labels, dtype=np.float64)
    # Sorting once creates descending score bins; draws only change bin weights.
    bins = [np.unique(-np.asarray(scores, dtype=np.float64), return_inverse=True)[1]
            for scores in (baseline, candidate)]

    def precision(score_bins, weights, positive_weights, slots):
        counts = np.bincount(score_bins, weights=weights)
        hits = np.bincount(score_bins, weights=positive_weights,
                           minlength=len(counts))
        cumulative = np.cumsum(counts)
        cutoff = int(np.searchsorted(cumulative, slots, side="left"))
        preceding = cumulative[cutoff - 1] if cutoff else 0.0
        fraction = (slots - preceding) / counts[cutoff]
        return (hits[:cutoff].sum() + fraction * hits[cutoff]) / slots

    def difference(weights):
        slots = int(weights.sum()) // divisor
        if slots == 0:
            raise ValueError("Bootstrap sample has zero ranking slots")
        positive_weights = weights * outcomes
        return (precision(bins[1], weights, positive_weights, slots)
                - precision(bins[0], weights, positive_weights, slots))

    delta = difference(np.ones(n))
    rng = np.random.default_rng(417)
    draws = np.empty(2000)
    for index in range(len(draws)):
        sampled = rng.integers(clusters, size=clusters)
        cluster_weights = np.bincount(sampled, minlength=clusters)
        draws[index] = difference(cluster_weights[membership])
    lower, upper = np.percentile(draws, [2.5, 97.5], method="linear")
    return {"delta": float(delta), "lower": float(lower), "upper": float(upper),
            "draws": len(draws), "clusters": clusters}

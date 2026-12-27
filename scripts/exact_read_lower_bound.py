"""Verify necessary binary-score reads for zero-error decisions on the six frozen chains."""

import argparse
import json
from collections import Counter
from pathlib import Path

from compare_public_rsi import BASE, REV, source


PROJECT = Path(__file__).resolve().parents[1]
SPLITS = ("required", "control")


def rejected_certificate(row, candidate):
    """Cheapest possible failed split, gifting this parent and the ideal order of observations."""
    costs = []
    for split in SPLITS:
        parent = row["table"]["parent"][split]
        values = row["table"][candidate][split]
        if len(values) != len(parent):
            raise ValueError("candidate and parent use different sizes")
        threshold = parent.count("1") + row["requirements"][split]
        if values.count("1") < threshold:
            costs.append(max(0, len(values) - threshold + 1))
    if not costs:
        raise ValueError(f"recorded rejection qualified on both splits: {candidate}")
    return min(costs)


def calculate(cache):
    pins = json.loads((PROJECT / "RSI_PUBLIC_RESULTS.json").read_text())
    published = json.loads((PROJECT / "RSI_QUERY_COST.json").read_text())
    if REV != pins["branchcert_commit"] or REV != published["branchcert_revision"]:
        raise ValueError("revision mismatch")
    cache.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    parents = set()
    chains = []
    hashes = {}
    for name, expected in sorted(pins["source_sha256"].items()):
        if not name.startswith("v3-"):
            continue
        data = source(cache, name, BASE + "sigma-chain/" + name, hashes)
        if hashes[name] != expected:
            raise ValueError(f"source checksum mismatch: {name}")
        chain = json.loads(data)
        chains.append(chain)
        for row in chain["rounds"]:
            parents.add(row["parent_hash"])
            counts.update(row["candidate_hashes"].values())

    by_chain = []
    for chain in chains:
        lower = none_only = candidates = 0
        for row in chain["rounds"]:
            first = min(row["qualifying"], default=None)
            if row["accepted"] != first:
                raise ValueError("actual path diverged from frozen candidate order")
            for candidate, version in sorted(row["candidate_hashes"].items()):
                if candidate == first:
                    break
                if counts[version] != 1 or version in parents:
                    continue
                cost = rejected_certificate(row, candidate)
                lower += cost
                candidates += 1
                if first is None:
                    none_only += cost
        by_chain.append({"chain": chain["chain"], "counted_candidates": candidates,
                         "first_qualifying_lower_bound": lower, "no_winner_rounds_lower_bound": none_only})

    sigma = published["author_sequential"]["sigma_h_read_history"]
    baseline = sigma["cells"] / sigma["orders_per_round"]
    lower = sum(x["first_qualifying_lower_bound"] for x in by_chain)
    none_only = sum(x["no_winner_rounds_lower_bound"] for x in by_chain)
    return {"revision": REV, "per_chain": by_chain,
            "first_qualifying_lower_bound": lower, "no_winner_rounds_lower_bound": none_only,
            "sigma_h_mean_reads": baseline, "first_qualifying_speedup_ceiling_vs_sigma_h": baseline / lower,
            "any_qualifying_speedup_ceiling_vs_sigma_h": baseline / none_only}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    print(json.dumps(calculate(parser.parse_args().cache), indent=2))

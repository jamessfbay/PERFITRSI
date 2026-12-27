"""Replay a fixed-candidate-order exact search on BranchCert's fixed binary tables.

Only score queries made through Table.read are visible to the search policy.
This experiment counts simulated table cells, not elapsed time or model calls.
"""

import argparse
import json
from pathlib import Path

from compare_public_rsi import BASE, REV, source


HISTORY = "sigma-chain-history.json"
HISTORY_SHA = "5eeb0af742af985e495d6f36c057465f39ccd696311258605879efe0e0809e8f"
PILOT_SHA = "1dd638c32e4a3f7a6d6ad5663a60044cdb26c4af3050e634bb23bc98a6d16d66"
GROUPS = ("required", "control")


class Table:
    def __init__(self, round_data, receipts):
        self._bits = round_data["table"]
        self._versions = {"parent": round_data["parent_hash"], **round_data["candidate_hashes"]}
        self._receipts = receipts
        self.cells = 0

    def read(self, label, group, index):
        # The ordered task list and execution snapshot are fixed inside a chain.
        key = self._versions[label], group, index
        if self._receipts is not None and key in self._receipts:
            return self._receipts[key]
        self.cells += 1
        result = self._bits[label][group][index] == "1"
        if self._receipts is not None:
            self._receipts[key] = result
        return result

    def other_versions(self, label, group, size):
        """Statistics solely from distinct paid observations in this chain."""
        excluded = {self._versions["parent"], self._versions[label]}
        trials = [0] * size
        failures = [0] * size
        for (version, split, i), success in self._receipts.items():
            if split == group and version not in excluded:
                trials[i] += 1
                failures[i] += not success
        return trials, failures


class Gate:
    def __init__(self, table, group, size, delta):
        self.table = table
        self.group = group
        self.baseline = [table.read("parent", group, i) for i in range(size)]
        self.target = sum(self.baseline) + delta
        self.trials = [0] * size
        self.failures = [0] * size

    def check(self, label, use_history, use_chain_history):
        trials, failures = self.trials, self.failures
        if use_chain_history:
            trials, failures = self.table.other_versions(label, self.group, len(self.baseline))

        def failure_probability(i):
            initial = int(not self.baseline[i])
            if use_history:
                return (1 + initial + failures[i]) / (3 + trials[i])
            return initial

        remaining = len(self.baseline)
        indices = sorted(range(remaining), key=failure_probability, reverse=self.group == "required")
        successes = 0
        for i in indices:
            if successes >= self.target or successes + remaining < self.target:
                break
            passed = self.table.read(label, self.group, i)
            successes += passed
            self.trials[i] += 1
            self.failures[i] += not passed
            remaining -= 1
        return successes >= self.target


def search(round_data, sizes, use_history, receipts=None, use_chain_history=False):
    table = Table(round_data, receipts)
    gates = {}
    for label in sorted(round_data["candidate_hashes"]):
        for group in GROUPS:
            if group not in gates:
                gates[group] = Gate(table, group, sizes[group], round_data["requirements"][group])
            if not gates[group].check(label, use_history, use_chain_history):
                break
        else:
            return label, table.cells
    return None, table.cells


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pilot_result(doc, main_tasks):
    sizes = {g: len(doc["task_ids"][g]) for g in GROUPS}
    receipts = {}
    versions = {}
    rows = []
    for r in doc["rounds"]:
        for label, version in {"parent": r["parent_hash"], **r["candidate_hashes"]}.items():
            bits = r["table"][label]
            require(bits == versions.setdefault(version, bits), "unstable pilot cache identity")
        chosen, cost = search(r, sizes, True, receipts, use_chain_history=True)
        require(chosen == min(r["qualifying"], default=None) == r["accepted"] ==
                r["parent_first_exact"]["accepted"], "pilot adoption mismatch")
        sigma = r["sigma"]
        require(all(t["accepted"] == chosen and t["terminal"] in ("accept", "none_better")
                    for t in sigma), "pilot reading order diverged")
        rows.append({"round": r["round"], "first_qualifying": chosen,
                     "chain_history_cells": cost, "author_exact_cells": r["parent_first_exact"]["cells"],
                     "author_sigma_mean_cells": sum(t["cells"] for t in sigma) / len(sigma)})
    return {"rounds": rows, "rounds_verified": len(rows), "tasks_per_split": sizes,
            "overlap_with_main_tasks": {g: len(main_tasks[g].intersection(doc["task_ids"][g])) for g in GROUPS},
            "totals": {k: sum(r[k] for r in rows) for k in
                       ("chain_history_cells", "author_exact_cells", "author_sigma_mean_cells")}}


def validate(cache):
    pinned = json.loads((Path(__file__).resolve().parents[1] / "RSI_PUBLIC_RESULTS.json").read_text())
    hashes = {}

    def read(name, relative, expected):
        data = source(cache, name, BASE + relative, hashes)
        require(hashes[name] == expected, "wrong source digest: " + name)
        return json.loads(data)

    history = read(HISTORY, HISTORY, HISTORY_SHA)
    rows = []
    main_tasks = {g: set() for g in GROUPS}
    for chain in sorted(history["chains"]):
        name = chain + ".json"
        doc = read(name, "sigma-chain/" + name, pinned["source_sha256"][name])
        sizes = {g: len(doc["task_ids"][g]) for g in GROUPS}
        for g in GROUPS:
            main_tasks[g].update(doc["task_ids"][g])
        receipts = {}
        chain_history_receipts = {}
        expected_tables = {}
        for ordinal, r in enumerate(doc["rounds"]):
            for label, version in {"parent": r["parent_hash"], **r["candidate_hashes"]}.items():
                bits = r["table"][label]
                require(bits == expected_tables.setdefault(version, bits), "unstable score cache identity")
            exact = r["parent_first_exact"]
            expected = min(r["qualifying"], default=None)
            require(expected == exact["accepted"], "external reference mismatch")
            require(expected == r["accepted"], "exact search diverged from adopted path")
            next_version = r["parent_hash"] if expected is None else r["candidate_hashes"][expected]
            require(next_version == r["next_parent_hash"], "adopted version mismatch")
            if ordinal + 1 < len(doc["rounds"]):
                require(next_version == doc["rounds"][ordinal + 1]["parent_hash"], "broken chain")
            result = {"chain": chain, "round": r["round"], "first_qualifying": expected,
                      "full_cells": (1 + len(r["candidate_hashes"])) * sum(sizes.values()),
                      "author_exact_cells": exact["cells"]}
            for method, use_history in (("parent_only", False), ("prior_candidates", True)):
                chosen, cost = search(r, sizes, use_history)
                require(chosen == expected, f"{method} differs from oracle: {chain} round {r['round']}")
                result[method + "_cells"] = cost
            chosen, cost = search(r, sizes, True, receipts)
            require(chosen == expected, "cached result differs from oracle")
            result["prior_candidates_cached_cells"] = cost
            chosen, cost = search(r, sizes, True, chain_history_receipts, use_chain_history=True)
            require(chosen == expected, "cross-round ordering differs from oracle")
            result["chain_history_cached_cells"] = cost
            rows.append(result)

    totals = {k: sum(row[k] for row in rows) for k in
              ("parent_only_cells", "prior_candidates_cells", "prior_candidates_cached_cells", "chain_history_cached_cells",
               "full_cells", "author_exact_cells")}
    require(len(rows) == 48, "incomplete public cohort")
    sequential = {}
    chosen = {(r["chain"], r["round"]): r["first_qualifying"] for r in rows}
    for method in ("sigma", "sigma_h_read_history"):
        records = [r for r in history["records"] if r["method"] == method]
        keys = {(r["chain"], r["round"], r["seed"]) for r in records}
        expected = {(r["chain"], r["round"], s) for r in rows for s in range(8)}
        require(keys == expected and len(records) == len(keys), "incomplete reading orders")
        sequential[method] = {"runs": len(records), "orders_per_round": 8,
                              "cells": sum(r["cells"] for r in records),
                              "full_cells": 8 * totals["full_cells"],
                              "wrong": sum(r["wrong"] for r in records),
                              "first_candidate_matched": sum(
                                  r["accepted"] == chosen[r["chain"], r["round"]] for r in records),
                              "decided": sum(r["decided"] for r in records)}
    per_chain = []
    for chain in sorted(history["chains"]):
        measured = sum(r["prior_candidates_cached_cells"] for r in rows if r["chain"] == chain)
        with_history = sum(r["chain_history_cached_cells"] for r in rows if r["chain"] == chain)
        reference = sum(r["cells"] for r in history["records"]
                        if r["chain"] == chain and r["method"] == "sigma_h_read_history") / 8
        per_chain.append({"chain": chain, "cached_cells": measured, "chain_history_cells": with_history,
                          "sigma_h_mean_cells": reference})
    pilot = pilot_result(read("s01.json", "sigma-chain/s01.json", PILOT_SHA), main_tasks)
    return {"schema": "perfit-query-cost/v1", "branchcert_revision": REV, "rounds_verified": len(rows),
            "exact_search": totals, "author_sequential": sequential, "per_chain": per_chain,
            "rounds": rows, "pilot": pilot, "input_sha256": hashes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    print(json.dumps(validate(args.cache), indent=2))

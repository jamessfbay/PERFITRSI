"""Verify the native interactive search against 48 main and 12 pilot BranchCert rounds.

The subprocess receives only a search plan and one boolean per requested cell.
Run compare_query_cost.py to regenerate the independent per-round reference.
"""

import argparse
import json
import subprocess
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from compare_query_cost import BASE, GROUPS, REV, Table, require, source


@contextmanager
def worker(binary, command):
    process = subprocess.Popen([binary, command], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        yield process
        process.stdin.close()
        require(process.wait(timeout=10) == 0, "search returned an error")
        require(not process.stdout.read(), "output after terminal result")
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stdin.close()


def exchange(process, plan, row, labels, seen):
    table = Table(row, None)
    existing = len(seen)
    process.stdin.write(json.dumps(plan).encode() + b"\n")
    process.stdin.flush()
    for line in process.stdout:
        message = json.loads(line)
        if set(message) == {"result"}:
            result = message["result"]
            require(result["cells_read"] == len(seen) - existing == table.cells, "incorrect read count")
            require(result["role"] == "finite_table_screen_only", "unexpected decision role")
            return result
        require(set(message) == {"read"}, "unexpected protocol message")
        read = message["read"]
        arm, split, i = read["arm"], read["split"], read["index"]
        require(arm in labels, "unknown arm")
        require(split in plan["sizes"], "unknown split")
        require(type(i) is int and 0 <= i < plan["sizes"][split], "invalid index")
        cell = (arm, split, i)
        require(cell not in seen, "duplicate cell request")
        require(table.cells < plan["budget"], "query exceeds fixed budget")
        seen.add(cell)
        bit = table.read(labels[arm], split, i)
        process.stdin.write(b"true\n" if bit else b"false\n")
        process.stdin.flush()
    raise ValueError("search exited without a terminal result")


def interact(binary, plan, row):
    with worker(binary, "search") as process:
        return exchange(process, plan, row, {arm: arm for arm in row["table"]}, set())


def verify_session(binary, chain, doc, expected, order, field):
    seen = set()
    cost = hits = 0
    with worker(binary, "search-session") as process:
        for row in doc["rounds"]:
            versions = {"parent": row["parent_hash"], **row["candidate_hashes"]}
            plan = {"schema": "perfit-rsi-search/v1", "context_id": chain,
                    "parent_version": versions["parent"],
                    "candidates": [versions[c] for c in sorted(row["candidate_hashes"])],
                    "sizes": {s: len(doc["task_ids"][s]) for s in GROUPS},
                    "requirements": row["requirements"], "budget": row["budget_cells"]}
            if order is not None:
                plan["order"] = order
            result = exchange(process, plan, row, {v: k for k, v in versions.items()}, seen)
            ref = expected[chain, row["round"]]
            terminal = "qualified" if ref["first_qualifying"] is not None else "none_qualified"
            require((result["terminal"], result["candidate"], result["cells_read"]) ==
                    (terminal, versions.get(ref["first_qualifying"]), ref[field]),
                    f"{chain} round {row['round']}: session mismatch {result}")
            if order == "history":
                require(result["cells_read"] + result["cache_hits"] == ref["prior_candidates_cells"],
                        "cache hits plus new queries disagree with independent policy")
            cost += result["cells_read"]
            hits += result["cache_hits"]
    return cost, hits


def verify_context_isolation(binary):
    # Reuse version names for opposite outcomes in two independent snapshots.
    # A fresh session must ask for the cells again and follow the second answer.
    for context, required, candidate in (("first", "1", "v2"), ("second", "0", None)):
        row = {"parent_hash": "v1", "candidate_hashes": {"c": "v2"},
               "table": {"parent": {"required": "0", "control": "0"},
                         "c": {"required": required, "control": "0"}}}
        plan = {"schema": "perfit-rsi-search/v1", "context_id": context,
                "parent_version": "v1", "candidates": ["v2"], "budget": 4,
                "sizes": {"required": 1, "control": 1}, "requirements": {"required": 1, "control": 0}}
        with worker(binary, "search-session") as process:
            result = exchange(process, plan, row, {"v1": "parent", "v2": "c"}, set())
        require(result["candidate"] == candidate and result["cache_hits"] == 0, "context mixup")


def load_chain(cache, chain, oracle):
    name = chain + ".json"
    hashes = {}
    data = source(cache, name, BASE + "sigma-chain/" + name, hashes)
    require(hashes[name] == oracle["input_sha256"][name], f"source checksum mismatch: {name}")
    return json.loads(data)


def validate(binary, cache):
    root = Path(__file__).resolve().parents[1]
    oracle = json.loads((root / "RSI_QUERY_COST.json").read_text())
    require(oracle["branchcert_revision"] == REV, "unexpected reference revision")
    expected = {(r["chain"], r["round"]): r for r in oracle["rounds"]}
    require(len(expected) == len(oracle["rounds"]) == 48, "incomplete reference")
    verified, costs, limited = set(), Counter(), 0
    session_hits = Counter()
    for chain in sorted({c for c, _ in expected}):
        doc = load_chain(cache, chain, oracle)
        for row in doc["rounds"]:
            key = (chain, row["round"])
            require(key in expected and key not in verified, f"unexpected or repeated round {key}")
            ref = expected[key]
            require(ref["first_qualifying"] == min(row["qualifying"], default=None),
                    f"incorrect reference decision {key}")
            for order, field in (("parent", "parent_only_cells"), ("history", "prior_candidates_cells")):
                plan = {"schema": "perfit-rsi-search/v1", "order": order,
                        "sizes": {s: len(doc["task_ids"][s]) for s in GROUPS},
                        "candidates": sorted(row["candidate_hashes"]),
                        "requirements": row["requirements"], "budget": row["budget_cells"]}
                result = interact(binary, plan, row)
                terminal = "qualified" if ref["first_qualifying"] is not None else "none_qualified"
                require((result["terminal"], result["candidate"], result["cells_read"]) ==
                        (terminal, ref["first_qualifying"], ref[field]), f"{key} {order}: {result}")
                costs[field] += result["cells_read"]
                # A second run with a deliberately binding budget checks abstention
                # rather than only observing that full-budget results were in range.
                plan["budget"] = 17
                result = interact(binary, plan, row)
                require((result["terminal"], result["candidate"], result["cells_read"]) ==
                        ("budget_exhausted", None, 17), f"{key} {order}: budget check failed")
                limited += 1
            verified.add(key)
        for order, field in (("history", "prior_candidates_cached_cells"), (None, "chain_history_cached_cells")):
            session_cost, hits = verify_session(binary, chain, doc, expected, order, field)
            costs[field] += session_cost
            session_hits[order or "default"] += hits
    require(verified == set(expected), "omitted rounds")
    require(all(cost == oracle["exact_search"][key] for key, cost in costs.items()),
            "aggregate query counts differ")
    verify_context_isolation(binary)
    pilot = load_chain(cache, "s01", oracle)
    pilot_expected = {("s01", r["round"]): r for r in oracle["pilot"]["rounds"]}
    require(len(pilot["rounds"]) == len(pilot_expected) == 12, "incomplete pilot reference")
    require(all(pilot_expected["s01", r["round"]]["first_qualifying"] == r["accepted"] ==
                min(r["qualifying"], default=None) for r in pilot["rounds"]), "pilot decision mismatch")
    pilot_cost, pilot_hits = verify_session(binary, "s01", pilot, pilot_expected, None, "chain_history_cells")
    require(pilot_cost == oracle["pilot"]["totals"]["chain_history_cells"], "pilot cost mismatch")
    return {"rounds": len(verified), "single_round_full_budget_runs": 2 * len(verified),
            "limited_budget_runs": limited, "session_rounds_per_policy": len(verified),
            "context_isolation": "passed", "session_cache_hits": dict(session_hits),
            "cells_by_policy": dict(costs), "pilot": {"rounds": len(pilot_expected),
            "default_session_cells": pilot_cost, "cache_hits": pilot_hits}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="path to native rsi executable")
    parser.add_argument("cache", type=Path, help="directory for pinned score tables")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    print(json.dumps(validate(args.binary.resolve(), args.cache), indent=2))

"""Check a frozen host scorer and compare native scalar and batched screening."""

import argparse
import hashlib
import json
import runpy
import subprocess
import sys
from pathlib import Path

from native_rsi import verified_native
from verify_search_cli import worker


SPLITS = ("required", "control")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON field: {key}")
        result[key] = value
    return result


def frozen_table(plan, table):
    arms = [plan["parent_version"], *plan["candidates"]]
    require(isinstance(table, dict) and set(table) == set(arms), "table version roster mismatch")
    for arm in arms:
        require(isinstance(table[arm], dict) and set(table[arm]) == set(SPLITS), "table split mismatch")
        for split in SPLITS:
            bits = table[arm][split]
            require(isinstance(bits, str) and len(bits) == plan["sizes"][split] and set(bits) <= {"0", "1"},
                    f"invalid binary table at {arm}/{split}")
    return lambda context, arm, split, indices: [table[arm][split][i] == "1" for i in indices]


def read_scores(scorer, context, arm, split, indices):
    scores = scorer(context, arm, split, list(indices))
    require(isinstance(scores, list) and len(scores) == len(indices)
            and all(type(v) is bool for v in scores),
            f"{arm}/{split}: expected one explicit boolean per index in {indices}")
    return scores


def validate_native_plan(binary, plan):
    # No external scores are needed to make the native parser validate the plan.
    probe = {**plan, "budget": 0}
    result = subprocess.run([binary, "search-session-batch"], input=json.dumps(probe) + "\n",
                            text=True, capture_output=True, timeout=15)
    require(result.returncode == 0, f"native plan rejected: {result.stderr.strip()}")
    require(json.loads(result.stdout)["result"]["cells_read"] == 0, "invalid plan probe response")


def check_scores(arm, split, indices, observed, baseline):
    for i, value in zip(indices, observed):
        require(value == baseline[arm, split, i], f"score changed at {arm}/{split}/{i}")


def replay(binary, plan, scorer, baseline, batched):
    command = "search-session-batch" if batched else "search-session"
    wire = dict(plan)
    width = plan["batch_size"] if batched else 1
    if not batched:
        del wire["batch_size"]
    trace = []
    calls = 0
    with worker(binary, command) as proc:
        def send(value):
            proc.stdin.write(json.dumps(value).encode() + b"\n")
            proc.stdin.flush()

        send(wire)
        for line in proc.stdout:
            msg = json.loads(line)
            if "result" in msg:
                result = msg["result"]
                require(result["cells_read"] == len(trace) == len(set(trace)), "incorrect cell count")
                if batched:
                    require(result["host_calls"] == calls, "incorrect host call count")
                return result, trace, calls
            request = msg["read_batch"] if batched else msg["read"]
            indices = request["indices"] if batched else [request["index"]]
            arm, split = request["arm"], request["split"]
            require(1 <= len(indices) <= width and len(trace) + len(indices) <= plan["budget"],
                    "request exceeds batch size or budget")
            cells = [(arm, split, i) for i in indices]
            require(all(cell in baseline for cell in cells), "request outside the frozen panel")
            scores = read_scores(scorer, plan["context_id"], arm, split, indices)
            check_scores(arm, split, indices, scores, baseline)
            send(scores if batched else scores[0])
            calls += 1
            trace.extend(cells)
    raise ValueError("missing terminal decision")


def preflight(binary, fixture, scorer=None, *, adapter_path=None):
    binary = verified_native(binary)
    require(isinstance(fixture, dict) and set(fixture) in ({"plan"}, {"plan", "table"}),
            "expected plan and optionally table")
    plan = fixture["plan"]
    fields = {"schema", "context_id", "parent_version", "candidates", "requirements", "sizes", "budget", "batch_size"}
    require(set(plan) in (fields, fields | {"order"}), "plan must freeze the native fields and batch_size")
    require(plan["schema"] == "perfit-rsi-search/v1", "invalid search schema")
    require(plan.get("order", "session_history") in ("parent", "history", "session_history"), "invalid read order")
    require(isinstance(plan["context_id"], str) and plan["context_id"].strip(), "missing context_id")
    require(isinstance(plan["candidates"], list) and plan["candidates"], "missing frozen candidate priority")
    arms = [plan["parent_version"], *plan["candidates"]]
    require(all(isinstance(v, str) and v.strip() for v in arms)
            and len(set(arms)) == len(arms) and "parent" not in plan["candidates"], "invalid version roster")
    require(set(plan["sizes"]) == set(SPLITS) == set(plan["requirements"]), "expected required and control")
    require(all(type(n) is int and n > 0 for n in plan["sizes"].values()), "invalid split size")
    require(all(type(n) is int for n in plan["requirements"].values()), "invalid threshold")
    require(type(plan["budget"]) is int and 0 <= plan["budget"] <= 2 * sys.maxsize + 1, "invalid budget")
    width = plan["batch_size"]
    require(type(width) is int and 1 <= width <= 4096, "invalid batch_size")
    reference = frozen_table(plan, fixture["table"]) if "table" in fixture else None
    validate_native_plan(binary, plan)
    if adapter_path:
        require(scorer is None, "supply one scorer")
        scorer = runpy.run_path(str(adapter_path))["score"]
    if scorer is None:
        require(reference is not None, "supply a frozen table or a local host scorer")
        scorer = reference
    context = plan["context_id"]
    groups = [(arm, split) for arm in arms for split in SPLITS]
    baseline = {}
    for arm, split in groups:
        for i in range(plan["sizes"][split]):
            value = read_scores(scorer, context, arm, split, [i])[0]
            if reference:
                require(value == reference(context, arm, split, [i])[0], f"fixture mismatch at {arm}/{split}/{i}")
            baseline[arm, split, i] = value
    for reverse in (False, True):
        for arm, split in (reversed(groups) if reverse else groups):
            indices = range(plan["sizes"][split])
            if reverse:
                indices = indices[::-1]
            for start in range(0, len(indices), width):
                chunk = list(indices[start:start + width])
                observed = read_scores(scorer, context, arm, split, chunk)
                check_scores(arm, split, chunk, observed, baseline)

    totals = {(arm, split): sum(baseline[arm, split, i] for i in range(plan["sizes"][split]))
              for arm, split in groups}
    expected = next((a for a in plan["candidates"] if all(
        totals[a, s] - totals[plan["parent_version"], s] >= plan["requirements"][s] for s in SPLITS)), None)
    scalar, trace, calls = replay(binary, plan, scorer, baseline, False)
    batch, batched_trace, batched_calls = replay(binary, plan, scorer, baseline, True)
    require(trace == batched_trace, "paid read order differs")
    require(scalar == {k: v for k, v in batch.items() if k != "host_calls"}, "native decisions differ")
    require(scalar["terminal"] != "budget_exhausted", "budget exhausted before verifying a decision")
    require((scalar["terminal"], scalar["candidate"]) ==
            ("qualified" if expected is not None else "none_qualified", expected), "decision differs from full table")
    return {"status": "passed", "context_id": context, "candidate_priority": plan["candidates"],
            "batch_size": width, "panel_cells": len(baseline), "probe_response_slots": 3 * len(baseline),
            "terminal": scalar["terminal"], "candidate": expected, "cells_read_per_search": len(trace),
            "scalar_host_calls": calls, "batch_host_calls": batched_calls,
            "plan_sha256": hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--scorer", type=Path, help="local Python adapter defining score(context, arm, split, indices)")
    args = parser.parse_args()
    try:
        fixture = json.loads(args.fixture.read_text(), object_pairs_hook=unique_fields)
        report = preflight(args.binary, fixture, adapter_path=args.scorer)
    except Exception as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

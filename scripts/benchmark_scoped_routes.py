"""Compare complete scoped-route outputs on a reproducible synthetic routing archive."""
import argparse
import hashlib
import json
import platform
import random
import statistics
import subprocess
import time
from pathlib import Path

from native_rsi import verified_native


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def fixture():
    rng = random.Random(20261227)
    rows = []
    for scope in range(32):
        baseline = "".join(rng.choices("01", k=1024))
        good = [i for i, b in enumerate(baseline) if b == "1"]
        bad = [i for i, b in enumerate(baseline) if b == "0"]
        options = []
        for i in range(16):
            candidate = bytearray(baseline, "ascii")
            regressions = i + rng.randrange(3)
            fixes = 2 * i + rng.randrange(9)
            for j in rng.sample(good, regressions):
                candidate[j] = ord("0")
            for j in rng.sample(bad, fixes):
                candidate[j] = ord("1")
            options.append({"id": f"candidate-{i}", "scores": candidate.decode()})
        rows.append({"id": f"scope-{scope}", "baseline": baseline, "candidates": options})
    return {"schema": "perfit-rsi-scoped-route-sweep/v1", "baseline_id": "parent", "scopes": rows}


def python_batch(raw):
    """Python big-integer pair counts and one dense budget DP shared by all queries."""
    doc = json.loads(raw)
    budgets = doc["regression_budgets"]
    cap = max(budgets)
    # For each available budget retain the highest gain, then smallest actual cost.
    previous = [(0, 0)] * (cap + 1)
    history = []
    for row in doc["scopes"]:
        base = int(row["baseline"], 2)
        options = [(doc["baseline_id"], 0, 0)]
        for arm in row["candidates"]:
            bits = int(arm["scores"], 2)
            fixes = (bits & ~base).bit_count()
            lost = (base & ~bits).bit_count()
            if fixes > lost and lost <= cap:
                options.append((arm["id"], fixes, lost))
        # Baseline wins exact ties, then first declared challenger.
        best = previous.copy()
        selected = [0] * (cap + 1)
        for i, (_, fixed, lost) in enumerate(options[1:], 1):
            for b in range(lost, cap + 1):
                gain, negative_cost = previous[b - lost]
                score = (gain + fixed - lost, negative_cost - lost)
                if score > best[b]:
                    selected[b] = i
                    best[b] = score
        history.append((row, options, selected))
        previous = best
    results = []
    for cap in budgets:
        b = cap
        routes = []
        for row, options, selections in reversed(history):
            candidate, fixed, lost = options[selections[b]]
            b -= lost
            routes.append({"id": row["id"], "selected_id": candidate, "cases": len(row["baseline"]),
                           "fixes": fixed, "regressions": lost})
        net, negative_lost = previous[cap]
        results.append({"role": "development_selection_only", "baseline_id": doc["baseline_id"],
                        "max_regressions": cap, "scopes": routes[::-1], "net_fixes": net,
                        "regressions": -negative_lost, "fixes": net-negative_lost})
    return {"role": "development_selection_only", "results": results}


def run(binary, repeats):
    root = Path(__file__).resolve().parents[1]
    compiled = subprocess.check_output(
        ["cargo", "build", "--release", "--locked", "--offline", "--example", "scoped_route_timing",
         "--message-format=json"], cwd=root, text=True)
    timing_bin = next(row["executable"] for line in compiled.splitlines()
                      if (row := json.loads(line)).get("executable")
                      and row["target"]["name"] == "scoped_route_timing")
    archive = fixture()
    def invoke(raw):
        return json.loads(subprocess.check_output([binary, "scoped-route", "-"], input=raw))

    measurements = []
    for budgets in ([64], list(range(128))):
        raw = encode({**archive, "regression_budgets": budgets})
        # The scalar call can reuse already serialized input apart from the actual budget.
        # Splice the last numeric value to avoid charging repeated host JSON encoding.
        prefix = encode({**archive, "schema": "perfit-rsi-scoped-route/v1", "max_regressions": 0})[:-2]
        singles = [prefix + str(b).encode() + b"}" for b in budgets]
        def native_single():
            return {"role": "development_selection_only", "results": [invoke(x) for x in singles]}

        methods = {"native_separate_cli": native_single,
                   "native_shared_frontier_cli": lambda: invoke(raw),
                   "python_shared_budget_dp": lambda: python_batch(raw)}
        truth = python_batch(raw)
        samples = {name: [] for name in methods}
        order = random.Random(919)
        for trial in range(repeats + 1):
            for name in order.sample(sorted(methods), len(methods)):
                start = time.perf_counter_ns()
                result = methods[name]()
                elapsed = (time.perf_counter_ns()-start)/1e6
                if result != truth:
                    raise AssertionError(f"route mismatch in {name}")
                if trial:
                    samples[name].append(elapsed)
        samples.update(json.loads(subprocess.check_output([timing_bin, str(repeats)], input=raw)))
        medians = {k: statistics.median(v) for k, v in samples.items()}
        native = medians["native_shared_frontier_cli"]
        measurements.append({"budgets": len(budgets), "scope_decisions_checked": len(budgets)*len(archive["scopes"]),
                             "cases_per_scope": 1024, "input_bytes": len(raw),
                             "input_sha256": hashlib.sha256(raw).hexdigest(),
                             "verified_result_sha256": hashlib.sha256(json.dumps(truth, sort_keys=True,
                                                                      separators=(",", ":")).encode()).hexdigest(),
                             "samples_ms": samples, "median_ms": medians,
                             "native_batch_speedup_over_separate_cli": medians["native_separate_cli"]/native,
                             "shared_native_api_speedup_over_separate_api": (
                                 medians["native_separate_api"]/medians["native_shared_frontier_api"]),
                             "native_batch_speedup_over_shared_python": medians["python_shared_budget_dp"]/native})
    return {"native_version": subprocess.check_output([binary,"--version"],text=True).strip(),
            "host": platform.platform(), "python": platform.python_version(), "seed": 20261227,
            "scopes": 32, "candidates_per_scope": 16, "repeats":repeats, "warmups":1,
            "method": "Same synthetic development scores and complete outputs; each Rust CLI call includes process "
                      "startup, pipe transfer, native validation, selection and output decoding. The Python "
                      "control uses an already running interpreter, parses the same bytes, and returns an object. "
                      "Native API timings start from the same parsed JSON in one process, alternate order, and include "
                      "validation, selection and constructing full outputs. Input generation, correctness comparisons, "
                      "model inference and held-out scoring are excluded.",
            "measurements": measurements}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error("at least three repetitions required")
    print(json.dumps(run(verified_native(args.binary), args.repeats), indent=2, allow_nan=False))

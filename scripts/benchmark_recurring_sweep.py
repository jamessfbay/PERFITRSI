"""Time distinct threshold queries against public BranchCert panels and a large synthetic roster.

Build the release CLI before running. The previous Rust API is built from the pinned commit
in this Git checkout. The public inputs are verified by the existing benchmark loader.
"""
import argparse
import hashlib
import io
import json
import platform
import random
import shutil
import statistics
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from benchmark_screen import PROJECT, REV, SIGMA_SHA, checked_source, input_tables, official_inputs, official_qualifying
from benchmark_sweep import GRIDS, official_firsts, python_firsts, python_prepare
from verify_search_cli import worker

PREVIOUS = "7491e8c16c61591daeda491196c94fb4712e1f41"
EXAMPLE = "benchmark_recurring_sweep"
MEASURED = 7


def wire(value):
    return json.dumps(value, separators=(",", ":")).encode()


def frozen_panel(binary, cache):
    tables, _ = input_tables(cache)
    raw = wire(tables)
    gates = GRIDS["256"][::4]
    queries = [wire({"context_id": "public", "thresholds": [pair]}) + b"\n" for pair in gates]
    init = b'{"schema":"perfit-rsi-sweep-session/v1","context_id":"public","tables":' + raw + b"}\n"
    prefix = b'{"schema":"perfit-rsi-sweep/v1","tables":' + raw + b',"thresholds":'
    qualify = official_qualifying(checked_source(cache, "branchcert-sigma.py", "branchcert/sigma.py", SIGMA_SHA))

    def exchange(proc, request):
        proc.stdin.write(request)
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def session():
        with worker(binary, "sweep-session") as proc:
            ready = exchange(proc, init)
            assert ready["ready"] == "public" and len(ready["rounds"]) == len(tables["rounds"])
            return [[row[0] for row in exchange(proc, q)["winners"]] for q in queries]

    def sweep(qs):
        report = subprocess.check_output([binary, "sweep", "-"], input=prefix + wire(qs) + b"}")
        return json.loads(report)["winners"]

    def separate_cli():
        return [[r[0] for r in sweep([q])] for q in gates]

    def known_batch():
        return list(map(list, zip(*sweep(gates))))

    def official():
        prepared = official_inputs(json.loads(raw))
        return [official_firsts(prepared, [pair], qualify) for pair in gates]

    def python_index():
        prepared = python_prepare(json.loads(raw))
        return [python_firsts(prepared, [pair]) for pair in gates]

    methods = dict(session=session, separate_cli=separate_cli, known_batch=known_batch,
                   branchcert_official=official, prepared_python=python_index)
    truth = official()
    samples = {m: [] for m in methods}
    for trial in range(MEASURED + 1):
        order = list(methods)
        random.Random(481 + trial).shuffle(order)
        for name in order:
            start = time.perf_counter_ns()
            observed = methods[name]()
            elapsed = (time.perf_counter_ns() - start) / 1e6
            if observed != truth:
                raise ValueError(f"{name}: public panel decision mismatch")
            if trial:
                samples[name].append(elapsed)
    medians = {name: statistics.median(values) for name, values in samples.items()}
    return {"rounds": len(tables["rounds"]), "candidates_per_round": 8, "distinct_requests": len(set(gates)),
            "verified_decisions_per_method": sum(map(len, truth)), "table_bytes": len(raw),
            "winners_sha256": hashlib.sha256(wire(truth)).hexdigest(), "samples_ms": samples,
            "median_ms": medians, "speedup_vs": {m: n / medians["session"] for m, n in medians.items()},
            "scope": "One overall timing per 64 requests. Every method starts with the full table in JSON. "
                     "Session includes startup, one initialization, and synchronous request/reply for each pair. "
                     "Separate CLI starts and reloads the table each time. Known-batch CLI gets all pairs up front in "
                     "one request. BranchCert's official repeated qualifier and the prepared Python frontier both run "
                     "in-process, decode and prepare the raw table once, with no IPC. No new model scores."}


def build_driver(root):
    output = subprocess.check_output(["cargo", "build", "--offline", "--locked", "--release", "--example",
                                      EXAMPLE, "--message-format=json"], cwd=root, text=True)
    for record in map(json.loads, output.splitlines()):
        if record.get("target", {}).get("name") == EXAMPLE and record.get("executable"):
            return record["executable"]
    raise RuntimeError("Cargo did not produce the sparse benchmark harness")


def sparse_panel():
    with tempfile.TemporaryDirectory() as temp:
        old = Path(temp)
        tar = subprocess.check_output(["git", "archive", PREVIOUS], cwd=PROJECT)
        with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
            # The archive contains only repository files from the published baseline.
            for entry in archive:
                if entry.isfile():
                    target = old / entry.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(entry).read())
        shutil.copy(PROJECT / "examples" / (EXAMPLE + ".rs"), old / "examples")
        drivers = {"previous": build_driver(old), "current": build_driver(PROJECT)}
        samples = {v: [] for v in drivers}
        for i in range(MEASURED + 1):
            order = list(drivers) if i % 2 else list(reversed(drivers))
            for version in order:
                result = json.loads(subprocess.check_output([drivers[version]]))
                if i:
                    samples[version].append(result)
    summary = {}
    for version, rows in samples.items():
        summary[version] = {k: statistics.median(row[k] for row in rows)
                            for k in ("index_build_ms", "scan_build_ms")}
        summary[version]["requests"] = {
            str(workload["count"]): {k: statistics.median(row["requests"][j][k] for row in rows)
                for k in ("index_ms", "scan_ms", "index_total_ms", "scan_total_ms")}
            for j, workload in enumerate(rows[0]["requests"])}
    speedup = {}
    for count, now in summary["current"]["requests"].items():
        prev = summary["previous"]["requests"][count]
        speedup[count] = {"vs_previous_hot": prev["index_ms"] / now["index_ms"],
                          "vs_previous_with_build": prev["index_total_ms"] / now["index_total_ms"],
                          "vs_prepared_scan_hot": now["scan_ms"] / now["index_ms"],
                          "vs_scan_with_build": now["scan_total_ms"] / now["index_total_ms"]}
    return {"candidates": 2048, "distinct_requests": 16384, "summary_median_ms": summary,
            "speedup": speedup, "samples": samples,
            "scope": "Synthetic one-round complete panel. Each distinct request returns one first-qualifying "
                     "candidate. Data construction and JSON parsing excluded for all three in-process Rust paths. "
                     "Setup starts with the same decoded table. The scalar control precomputes raw count deltas. "
                     "Each candidate's two 2048-cell rows have deterministic permuted success counts. Priorities "
                     "are lexicographic. Thresholds traverse a permuted 128x128 lattice including extremes. "
                     "Every run checks every winner against the direct scan. Includes separate cold setup and "
                     "setup-plus-query medians for 1, 256 and 16384 requests."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve()
    report = {"schema": "perfit-recurring-sweep-benchmark/v1", "branchcert_revision": REV,
              "previous_revision": PREVIOUS, "native_version": subprocess.check_output([binary, "--version"], text=True).strip(),
              "rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(),
              "platform": platform.platform(), "python": platform.python_version(),
              "warmups": 1, "measured": MEASURED, "source_sha256": {
                  name: hashlib.sha256((PROJECT / name).read_bytes()).hexdigest() for name in
                  ("src/sweep.rs", "src/sweep_session.rs", "examples/benchmark_recurring_sweep.rs", "scripts/benchmark_recurring_sweep.py")},
              "public": frozen_panel(binary, args.cache), "synthetic_sparse": sparse_panel()}
    print(json.dumps(report, indent=2, allow_nan=False))

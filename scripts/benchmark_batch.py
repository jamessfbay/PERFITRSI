"""Compare real serial/batched JSON-line sessions on the pinned six BranchCert chains.

No simulated latency is added. Elapsed time includes process startup, stdin/stdout,
host JSON encoding/decoding, cached table lookups and range/decision checks.
Full ordered query traces are compared separately before timing.
"""
import argparse
import hashlib
import json
import platform
import statistics
import subprocess
import time
from pathlib import Path

from verify_search_cli import GROUPS, load_chain, require, worker

ROOT = Path(__file__).resolve().parents[1]


def replay(binary, chains, width, keep_trace=False):
    command = "search-session-batch" if width else "search-session"
    paid = calls = rounds = 0
    trace = hashlib.sha256()
    start = time.perf_counter()
    for chain, doc in chains.items():
        with worker(binary, command) as proc:
            for row in doc["rounds"]:
                versions = {"parent": row["parent_hash"], **row["candidate_hashes"]}
                scores = {v: row["table"][k] for k, v in versions.items()}
                plan = {"schema": "perfit-rsi-search/v1", "context_id": chain,
                        "candidates": [versions[c] for c in sorted(row["candidate_hashes"])],
                        "parent_version": versions["parent"], "requirements": row["requirements"],
                        "sizes": {s: len(doc["task_ids"][s]) for s in GROUPS},
                        "budget": row["budget_cells"]}
                if width:
                    plan["batch_size"] = width
                proc.stdin.write(json.dumps(plan).encode() + b"\n")
                proc.stdin.flush()
                count = requests = 0
                for line in proc.stdout:
                    msg = json.loads(line)
                    if "result" in msg:
                        r = msg["result"]
                        chosen = min(row["qualifying"], default=None)
                        require(r["candidate"] == versions.get(chosen), "wrong selection")
                        require(r["terminal"] == ("qualified" if chosen else "none_qualified"), "wrong terminal")
                        require(r["cells_read"] == count, "wrong charge")
                        if width:
                            require(r["host_calls"] == requests, "host call mismatch")
                        break
                    read = msg["read_batch" if width else "read"]
                    indices = read["indices"] if width else [read["index"]]
                    require(1 <= len(indices) <= (width or 1), "unexpected batch size")
                    arm, split = read["arm"], read["split"]
                    bits = scores[arm][split]
                    answers = [bits[i] == "1" for i in indices]
                    if keep_trace:
                        for i in indices:
                            trace.update(f"{chain}/{row['round']}/{arm}/{split}/{i}\n".encode())
                    if width:
                        proc.stdin.write(json.dumps(answers).encode() + b"\n")
                    else:
                        proc.stdin.write(b"true\n" if answers[0] else b"false\n")
                    proc.stdin.flush()
                    count += len(indices)
                    requests += 1
                else:
                    raise ValueError("process exited before reporting a decision")
                paid += count
                calls += requests
                rounds += 1
    return {"rounds": rounds, "cells": paid, "host_calls": calls,
            "ordered_trace_sha256": trace.hexdigest() if keep_trace else None,
            "seconds": time.perf_counter() - start}


def benchmark(args):
    oracle = json.loads((ROOT / "RSI_QUERY_COST.json").read_text())
    names = sorted({r["chain"] for r in oracle["rounds"]})
    chains = {name: load_chain(args.cache, name, oracle) for name in names}
    modes = {"scalar": (args.reference.resolve(), 0), "batched": (args.binary.resolve(), 32)}
    checks = {name: replay(tool, chains, width, True) for name, (tool, width) in modes.items()}
    require(checks["scalar"]["ordered_trace_sha256"] == checks["batched"]["ordered_trace_sha256"],
            "paid cell sequence changed")
    require(checks["batched"]["cells"] == oracle["exact_search"]["chain_history_cached_cells"], "wrong total")
    samples = {name: [] for name in modes}
    for trial in range(5):
        for name in (list(modes) if trial % 2 == 0 else list(reversed(modes))):
            tool, width = modes[name]
            result = replay(tool, chains, width)
            require(result["host_calls"] == checks[name]["host_calls"], "unstable call count")
            samples[name].append(result["seconds"])
    return {"schema": "perfit-host-batch-benchmark/v1", "host": platform.platform(),
            "branchcert_revision": oracle["branchcert_revision"], "batch_size": 32,
            "versions": {n: subprocess.check_output([p, "--version"], text=True).strip() for n,(p,_) in modes.items()},
            "method": "preloaded fixed tables, separate engine process per chain, one trace warmup and five alternating timed runs; no added latency",
            "verification": checks, "seconds": samples,
            "host_call_ratio": checks["scalar"]["host_calls"] / checks["batched"]["host_calls"],
            "elapsed_speedup": statistics.median(samples["scalar"]) / statistics.median(samples["batched"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("reference", type=Path, help="rsi 0.5.0, or current rsi for the serial protocol")
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    print(json.dumps(benchmark(args), indent=2))

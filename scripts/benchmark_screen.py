"""Compare complete-table qualification on BranchCert's six pinned public chains.

Usage: python3 scripts/benchmark_screen.py dist/rsi CACHE > results.json
The cache holds branchcert-sigma.py and v3-*.json. Missing files are downloaded
and all inputs are SHA-256 checked. Run from a checkout with Cargo available.
"""
import argparse
import ast
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import tempfile
import time
from urllib.request import urlopen

PROJECT = Path(__file__).resolve().parents[1]
REV = "fb1c9c1897dcd2ec8a951029291c674380f4cbc2"
URL = f"https://raw.githubusercontent.com/ZenAlexa/pay-once-certify-every-round/{REV}/"
SIGMA_SHA = "03ab14be96af3972b3e618994accb5fd73f8677ba41bed00dc971b190c54fb46"
TARGETS = ("required", "control")

# A persistent library consumer measures the public Rust API within a process.
DRIVER = r"""
use std::{fs, hint::black_box, io::{self, BufRead}, time::Instant};
use perfit_rsi::{parse, screen_tables};

fn main() {
    let raw = fs::read_to_string(std::env::args().nth(1).unwrap()).unwrap();
    let document = parse(&raw).unwrap();
    println!("{}", screen_tables(&document).unwrap());
    for line in io::stdin().lock().lines() {
        let mode = line.unwrap();
        let start = Instant::now();
        match mode.as_str() {
            "prepared" => { black_box(screen_tables(&document).unwrap()); }
            "fresh_parse" => { black_box(screen_tables(&parse(&raw).unwrap()).unwrap()); }
            _ => panic!("unknown measurement"),
        }
        println!("{}", start.elapsed().as_nanos());
    }
}
"""


def checked_source(cache, name, path, digest):
    local = cache / name
    if local.exists():
        data = local.read_bytes()
    else:
        with urlopen(URL + path, timeout=60) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"checksum mismatch: {name}")
    if not local.exists():
        local.write_bytes(data)
    return data


def official_qualifying(source):
    # Only these two audited function definitions execute, never module setup,
    # imports, NumPy, experiment code, or model execution.
    names = {"requirements", "qualifying"}
    definitions = [node for node in ast.parse(source).body
                   if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in definitions} != names:
        raise ValueError("missing pinned function")
    namespace = {"math": math}
    exec(compile(ast.Module(body=definitions, type_ignores=[]), "pinned_sigma.py", "exec"), namespace)
    return namespace["qualifying"]


def input_tables(cache):
    pinned = json.loads((PROJECT / "RSI_PUBLIC_RESULTS.json").read_text())
    if pinned["branchcert_commit"] != REV:
        raise ValueError("unexpected benchmark revision")
    rounds, expected = [], []
    for name, digest in sorted(pinned["source_sha256"].items()):
        if not name.startswith("v3-"):
            continue
        path = "artifacts/results/sigma-chain/" + name
        chain = json.loads(checked_source(cache, name, path, digest))
        for row in chain["rounds"]:
            rounds.append({"id": f"{chain['chain']}/{row['round']}", "table": row["table"],
                           "requirements": row["requirements"]})
            expected.append(sorted(row["qualifying"]))
    return {"schema": "perfit-rsi-score-tables/v1", "rounds": rounds}, expected


def official_inputs(document):
    rounds = []
    for row in document["rounds"]:
        cells = row["table"]
        parent = cells["parent"]
        tasks = {k: range(len(parent[k])) for k in TARGETS}
        table = {"candidate_ids": [k for k in cells if k != "parent"], "task_ids": tasks,
                 "thresholds": {k: row["requirements"][k] / len(tasks[k]) for k in TARGETS}}
        # Author function expects numeric binary score lists, not text or ASCII codes.
        scores = {None if who == "parent" else who:
                  {k: list(s[k].encode().translate(BINARY_VALUES)) for k in TARGETS}
                  for who, s in cells.items()}
        rounds.append((table, scores))
    return rounds


BINARY_VALUES = bytes.maketrans(b"01", bytes([0, 1]))


def compact_qualifying(document):
    # Trusted-input, compact-string control: caches the shared parent sums,
    # skips input validation and computes only what qualification requires.
    rounds = []
    for row in document["rounds"]:
        cells, req = row["table"], row["requirements"]
        cutoff = {k: cells["parent"][k].count("1") + req[k] for k in TARGETS}
        rounds.append(sorted(who for who, scores in cells.items()
                             if who != "parent" and all(scores[k].count("1") >= cutoff[k] for k in TARGETS)))
    return rounds


def driver_binary(temp):
    (temp / "src").mkdir()
    (temp / "src/main.rs").write_text(DRIVER)
    manifest = ('[package]\nname="perfit-screen-bench-driver"\nversion="0.0.0"\nedition="2021"\n'
                f'[dependencies]\nperfit-rsi={{path={json.dumps(str(PROJECT))}}}\n')
    (temp / "Cargo.toml").write_text(manifest)
    env = {**os.environ, "CARGO_TARGET_DIR": str(PROJECT / "target/screen-benchmark")}
    messages = subprocess.check_output(["cargo", "build", "--offline", "--release", "--message-format=json"],
                                       cwd=temp, env=env, text=True)
    return next(obj["executable"] for line in messages.splitlines()
                if (obj := json.loads(line)).get("executable"))


def timed(function):
    start = time.perf_counter_ns()
    function()
    return time.perf_counter_ns() - start


def benchmark(args):
    args.cache.mkdir(parents=True, exist_ok=True)
    source = checked_source(args.cache, "branchcert-sigma.py", "branchcert/sigma.py", SIGMA_SHA)
    qualify = official_qualifying(source)
    document, expected = input_tables(args.cache)
    payload = json.dumps(document, separators=(",", ":")).encode()
    native = json.loads(subprocess.check_output([args.binary, "screen", "-"], input=payload))
    prepared = official_inputs(document)

    def truth(tables):
        return [sorted(qualify(table, scores)) for table, scores in tables]

    if native["role"] != "descriptive_only" or len(native["rounds"]) != len(expected):
        raise ValueError("unexpected Rust result")
    for row, result in zip(document["rounds"], native["rounds"]):
        if row["id"] != result["id"] or set(result["candidates"]) != set(row["table"]) - {"parent"}:
            raise ValueError("candidate or round mismatch")
        for who, value in result["candidates"].items():
            for k in TARGETS:
                delta = row["table"][who][k].count("1") - row["table"]["parent"][k].count("1")
                if value[k + "_delta"] != delta:
                    raise ValueError("incorrect delta")
            if value["qualifies"] != (who in result["qualifying"]):
                raise ValueError("inconsistent qualification")
    if not ([sorted(r["qualifying"]) for r in native["rounds"]] ==
            truth(prepared) == compact_qualifying(document) == expected):
        raise ValueError("qualification disagreement with published results")

    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        (temp / "tables.json").write_bytes(payload)
        driver = driver_binary(temp)
        with subprocess.Popen([driver, temp / "tables.json"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as worker:
            if json.loads(worker.stdout.readline()) != native:
                raise ValueError("timed library and supplied CLI disagree")

            def native_time(mode):
                worker.stdin.write(mode + "\n")
                worker.stdin.flush()
                return int(worker.stdout.readline())

            samples = {}
            methods = {"official_prepared": lambda: timed(lambda: truth(prepared)),
                       "official_fresh_parse": lambda: timed(lambda: truth(official_inputs(json.loads(payload)))),
                       "compact_python_prepared": lambda: timed(lambda: compact_qualifying(document)),
                       "compact_python_fresh_parse": lambda: timed(lambda: compact_qualifying(json.loads(payload))),
                       "rust_prepared": lambda: native_time("prepared"),
                       "rust_fresh_parse": lambda: native_time("fresh_parse")}
            rng = random.Random(2173)
            for repeat in range(args.repeats + 2):
                for name in rng.sample(list(methods), len(methods)):
                    nanos = methods[name]()
                    if repeat >= 2:
                        samples.setdefault(name, []).append(round(nanos / 1e6, 4))
            worker.stdin.close()
            if worker.wait() != 0:
                raise RuntimeError("Rust driver failed")
    times = {key: {"median_ms": statistics.median(values), "samples_ms": values}
             for key, values in sorted(samples.items())}
    ratios = {f"{source}_over_rust_{mode}": round(times[f"{source}_{mode}"]["median_ms"] /
                                                 times[f"rust_{mode}"]["median_ms"], 3)
              for source in ("official", "compact_python") for mode in ("prepared", "fresh_parse")}
    return {"revision": REV, "reference_file_sha256": SIGMA_SHA, "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "score_table_sha256": hashlib.sha256((PROJECT / "src/score_table.rs").read_bytes()).hexdigest(),
            "native_version": subprocess.check_output([args.binary, "--version"], text=True).strip(),
            "python": platform.python_version(), "os": platform.platform(), "machine": platform.machine(),
            "rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(), "rounds": len(expected),
            "candidate_decisions_verified": sum(len(r["table"]) - 1 for r in document["rounds"]),
            "qualifying": sum(map(len, expected)), "repetitions": args.repeats, "warmups": 2,
            "scope": "Complete-table qualification on precomputed binary scores. Each sample covers all rounds. "
                     "Prepared: each implementation's in-memory native input. Fresh parse: same in-memory compact "
                     "JSON, including decoding and Python list conversion for the official API. Excludes subprocess "
                     "startup, disk I/O, output serialization, task execution, and sequential certification. Rust "
                     "also validates binary scores and returns both target deltas for every candidate.",
            "milliseconds": times, "median_ratios": ratios}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--repeats", type=int, default=21)
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error("at least 3 timed repetitions required")
    args.binary = args.binary.resolve()
    print(json.dumps(benchmark(args), indent=2))

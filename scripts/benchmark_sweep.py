"""Compare exact threshold sensitivity queries on six pinned BranchCert chains.

Run with a Python interpreter with NumPy, Rust release toolchain and Cargo:
python3 scripts/benchmark_sweep.py PATH_TO_RSI CACHE
"""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import tempfile
import time

from benchmark_screen import (
    PROJECT, REV, SIGMA_SHA, checked_source, input_tables, official_inputs, official_qualifying
)

# Fixed before implementing or timing the Rust query. The 16 and 256 pairs
# are distinct; both include BranchCert's published (+30,-30) threshold.
GRIDS = {
    "1": [(30, -30)],
    "16": list(itertools.product([0, 15, 30, 60], [-60, -30, 0, 15])),
    "256": list(itertools.product(
        [-60, -30, -15, 0, 7, 15, 22, 30, 37, 45, 52, 60, 75, 90, 120, 150],
        [-150, -120, -90, -75, -60, -52, -45, -37, -30, -22, -15, -7, 0, 7, 15, 30])),
}

DRIVER = r"""
use std::{fs, hint::black_box, io::{self,BufRead}, time::Instant};
use perfit_rsi::{parse,screen_tables,SweepIndex};
use serde_json::Value;

fn decode(raw: &str) -> (Value, Vec<[i64;2]>) {
    let doc=parse(black_box(raw)).unwrap();
    let gates=doc["thresholds"].as_array().unwrap().iter()
        .map(|p| [p[0].as_i64().unwrap(),p[1].as_i64().unwrap()]).collect();
    (doc,gates)
}

fn prepare_scan(raw:&str) -> (Vec<Vec<[i64;2]>>, Vec<[i64;2]>) {
    let (doc,gates)=decode(raw);
    // screen_tables was public in 0.5. Keep its computed deltas once.
    let res=screen_tables(&doc["tables"]).unwrap();
    let rounds=res["rounds"].as_array().unwrap().iter().map(|r|
        r["candidates"].as_object().unwrap().values().map(|v|
            [v["required_delta"].as_i64().unwrap(),v["control_delta"].as_i64().unwrap()]
        ).collect()
    ).collect();
    (rounds,gates)
}

fn scan(rounds:&[Vec<[i64;2]>], gates:&[[i64;2]])->Vec<i32> {
    let mut out=Vec::with_capacity(rounds.len()*gates.len());
    for row in rounds {
        for [x,y] in gates {
            let first=row.iter().position(|p|p[0]>=*x && p[1]>=*y);
            out.push(first.map_or(-1, |i|i as i32));
        }
    }
    out
}

fn main() {
    let raw=fs::read_to_string(std::env::args().nth(1).unwrap()).unwrap();
    let build=|| {
        let (doc,gates)=decode(&raw);
        (SweepIndex::from_tables(&doc["tables"]).unwrap(),gates)
    };
    let (index,gates)=build();
    let (rows,scan_gates)=prepare_scan(&raw);
    let truth=index.firsts(&gates).unwrap();
    assert_eq!(scan(&rows,&scan_gates),truth);
    println!("{:?}",truth);
    for line in io::stdin().lock().lines() {
        let mode=line.unwrap();
        let loops=if mode.ends_with("hot") {16}else{1};
        let start=Instant::now();
        for _ in 0..loops {
            match mode.as_str() {
                "hot" => {black_box(black_box(&index).firsts(black_box(&gates)).unwrap());},
                "cold" => {let (idx,qs)=build(); black_box(idx.firsts(&qs).unwrap());},
                "build" => {black_box(build());},
                "scan_hot" => {black_box(scan(black_box(&rows),black_box(&scan_gates)));},
                "scan_cold" => {let (r,q)=prepare_scan(&raw); black_box(scan(&r,&q));},
                "scan_build" => {black_box(prepare_scan(&raw));},
                _ => panic!("unknown benchmark mode"),
            }
        }
        println!("{}",start.elapsed().as_nanos()/loops);
    }
}
"""


def rust_driver(tmp):
    (tmp / "src").mkdir()
    (tmp / "src/main.rs").write_text(DRIVER)
    (tmp / "Cargo.toml").write_text(
        '[package]\nname="perfit-sweep-bench"\nversion="0.0.0"\nedition="2021"\n'
        + '[dependencies]\nperfit-rsi={path=' + json.dumps(str(PROJECT)) + '}\nserde_json="1"\n')
    env = {**os.environ, "CARGO_TARGET_DIR": str(PROJECT / "target/sweep-benchmark")}
    out = subprocess.check_output(
        ["cargo", "build", "--offline", "--release", "--message-format=json"],
        cwd=tmp, env=env, text=True)
    return next(obj["executable"] for line in out.splitlines() if (obj := json.loads(line)).get("executable"))


def deltas(document):
    result = []
    for row in document["rounds"]:
        t = row["table"]
        p, c = [t["parent"][key].count("1") for key in ("required", "control")]
        result.append([(t[cid]["required"].count("1")-p, t[cid]["control"].count("1")-c)
                       for cid in sorted(t) if cid != "parent"])
    return result


def python_prepare(document):
    # A candidate dominated in both metrics by one with earlier priority
    # can never be selected. Keep the original candidate index in the result.
    rounds = []
    for row in deltas(document):
        frontier = []
        for i, (x, y) in enumerate(row):
            if not any(a >= x and b >= y for a, b, _ in frontier):
                frontier.append((x,y,i))
        rounds.append(frontier)
    return rounds


def python_firsts(rounds, gates):
    result = []
    for frontier in rounds:
        for x, y in gates:
            winner = -1
            for a, b, i in frontier:
                if a >= x and b >= y:
                    winner = i
                    break
            result.append(winner)
    return result


def official_firsts(tables, gates, qualifying):
    results = []
    for table, scores in tables:
        ids = sorted(table["candidate_ids"])
        nr, nc = (len(table["task_ids"][g]) for g in ("required", "control"))
        for req, ctrl in gates:
            table["thresholds"] = {"required": req/nr, "control":ctrl/nc}
            allowed = qualifying(table, scores)
            results.append(next((i for i, cid in enumerate(ids) if cid in allowed), -1))
    return results


def numpy_data(np, document):
    # Benchmark fixture has exactly 8 candidates in every round.
    raw = np.array(deltas(document), dtype=np.int64)
    if raw.shape[1:] != (8, 2):
        raise ValueError("expected eight binary candidates per round")
    return raw


def numpy_broadcast(np, raw, gates):
    mask = ((raw[:, None, :, 0] >= gates[None, :, None, 0]) &
            (raw[:, None, :, 1] >= gates[None, :, None, 1]))
    return np.where(mask.any(axis=2), mask.argmax(axis=2), -1).astype(np.int32).ravel()


def numpy_index(np, raw):
    # Index each metric independently by sorted breakpoints. A uint8 stores
    # all eight candidate decisions per round for one metric.
    axes = []
    for metric in range(2):
        col = raw[:, :, metric]
        levels = np.unique(col)
        flags = col[None, :, :] >= levels[:, None, None]
        masks = np.packbits(flags, axis=2, bitorder="little").squeeze(axis=2)
        axes.append((levels, np.vstack([masks, np.zeros((1,raw.shape[0]), dtype=np.uint8)])))
    lookup = np.array([(mask & -mask).bit_length()-1 for mask in range(256)], dtype=np.int32)
    return axes, lookup


def numpy_indexed_firsts(index, gates):
    ((xs,left),(ys,right)), lookup = index
    masks = left[xs.searchsorted(gates[:,0])] & right[ys.searchsorted(gates[:,1])]
    return lookup[masks.T].ravel()


def timed(fn, loops=1):
    start=time.perf_counter_ns()
    for _ in range(loops):
        fn()
    return (time.perf_counter_ns()-start)/loops


def summary(samples):
    return {name: {"median_ms": statistics.median(data), "samples_ms": data}
            for name, data in sorted(samples.items())}


def one_grid(np, binary, driver, temp, document, published, gridsize, qualifying, repeats):
    gates=GRIDS[gridsize]
    spec={"schema":"perfit-rsi-sweep/v1","tables":document,"thresholds":gates}
    raw=json.dumps(spec,separators=(",",":")).encode()
    (temp/"input.json").write_bytes(raw)

    def prepare(method, doc):
        if method=="branchcert": return official_inputs(doc)
        if method=="python": return python_prepare(doc)
        if method=="numpy_broadcast": return numpy_data(np,doc)
        if method=="numpy_indexed": return numpy_index(np,numpy_data(np,doc))
        raise AssertionError(method)

    searches={"branchcert":lambda state,queries: official_firsts(state,queries,qualifying),
              "python":python_firsts,
              "numpy_broadcast":lambda state,qs:numpy_broadcast(np,state,qs),
              "numpy_indexed":numpy_indexed_firsts}
    prepared={name:prepare(name,document) for name in searches}
    gate_arrays={name:np.asarray(gates,dtype=np.int64) if name.startswith("numpy") else gates
                 for name in searches}
    def build(name):
        doc=json.loads(raw)
        qs=doc["thresholds"]
        return prepare(name,doc["tables"]), np.asarray(qs,dtype=np.int64) if name.startswith("numpy") else qs

    truth=searches["branchcert"](prepared["branchcert"], gates)
    matrices={name:list(fn(prepared[name],gate_arrays[name])) for name,fn in searches.items() if name!="branchcert"}
    cli=json.loads(subprocess.check_output([binary,"sweep","-"],input=raw))
    if [r["id"] for r in cli["rounds"]]!=[r["id"] for r in document["rounds"]]:
        raise AssertionError("round order")
    expected_ids=[sorted(set(row["table"])-{"parent"}) for row in document["rounds"]]
    if [r["candidates"] for r in cli["rounds"]]!=expected_ids: raise AssertionError("candidate order")
    matrices["native_cli"]=[v for row in cli["winners"] for v in row]
    if any(matrix!=truth for matrix in matrices.values()): raise AssertionError("differential mismatch")
    original=gates.index((30,-30))
    for i in range(len(published)):
        winner=truth[i*len(gates)+original]
        if (expected_ids[i][winner] if winner>=0 else None)!=min(published[i],default=None):
            raise AssertionError("fixed publication mismatch")
    with subprocess.Popen([driver,temp/"input.json"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as worker:
        if json.loads(worker.stdout.readline())!=truth: raise AssertionError("Rust timed API mismatch")
        def measure_native(mode):
            worker.stdin.write(mode+"\n");worker.stdin.flush()
            return int(worker.stdout.readline())
        methods={f"rust_{mode}":(lambda m=mode:measure_native(m)) for mode in ("hot","cold","build","scan_hot","scan_cold","scan_build")}
        for name,fn in searches.items():
            methods[name+"_hot"]=lambda n=name,f=fn:timed(lambda:f(prepared[n],gate_arrays[n]),
                                                            1 if n=="branchcert" else 4)
            methods[name+"_cold"]=lambda n=name,f=fn:timed(lambda:f(*build(n)))
            methods[name+"_build"]=lambda n=name:timed(lambda:build(n))
        rng=random.Random(2987+len(gates));samples={}
        for repeat in range(2+repeats):
            for name in rng.sample(list(methods),len(methods)):
                value=methods[name]()/1e6
                if repeat>=2:samples.setdefault(name,[]).append(round(value,6))
        worker.stdin.close()
        if worker.wait():raise ValueError("Rust process failed")
    times=summary(samples)
    ratios={mode:{name:round(times[f"{name}_{mode}"]["median_ms"]/times[f"rust_{mode}"]["median_ms"],3)
                  for name in [*searches,"rust_scan"]} for mode in ("cold","hot")}
    return {"thresholds":gates,"decisions_verified":len(truth),"qualified_decisions":sum(v>=0 for v in truth),
            "payload_sha256":hashlib.sha256(raw).hexdigest(),
            "winners_sha256":hashlib.sha256(json.dumps(truth,separators=(",",":")).encode()).hexdigest(),
            "timings":times,"rust_speedup_vs":ratios}


def main(args):
    import numpy as np
    args.cache.mkdir(parents=True,exist_ok=True)
    qualify=official_qualifying(checked_source(args.cache,"branchcert-sigma.py","branchcert/sigma.py",SIGMA_SHA))
    document,published=input_tables(args.cache)
    with tempfile.TemporaryDirectory() as temp:
        temp=Path(temp);driver=rust_driver(temp)
        rows={size:one_grid(np,args.binary,driver,temp,document,published,size,qualify,args.repeats)
              for size in GRIDS}
    return {"schema":"perfit-sweep-benchmark/v1","branchcert_revision":REV,"official_source_sha256":SIGMA_SHA,
            "native_version":subprocess.check_output([args.binary,"--version"],text=True).strip(),
            "python":platform.python_version(),"numpy":np.__version__,"platform":platform.platform(),
            "rustc":subprocess.check_output(["rustc","--version"],text=True).strip(),
            "rust_sweep_sha256": hashlib.sha256((PROJECT / "src/sweep.rs").read_bytes()).hexdigest(),
            "rust_score_table_sha256": hashlib.sha256((PROJECT / "src/score_table.rs").read_bytes()).hexdigest(),
            "benchmark_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "warmups":2,"repeats":args.repeats,"rounds":48,"candidates_per_round":8,
            "scope":"Exact first-qualifying candidate on frozen binary tables under multiple signed threshold pairs. "
                    "Cold starts with the same UTF-8 JSON bytes, and includes decoding, preparing data, and returning "
                    "all winner indices. Build includes decode and data preparation. Hot starts with each method's "
                    "prepared input and parsed thresholds. Wall times exclude disk I/O, CLI startup, and output "
                    "serialization. No models run. Python controls use trusted input. NumPy indexed is specialized "
                    "for the eight candidates per round in this public dataset; Rust is not so restricted. "
                    "rust_scan uses the existing screen_tables API (introduced in 0.5), compiled from the same "
                    "0.6 source and toolchain as SweepIndex, to precompute each candidate delta once, then does a "
                    "plain Rust first-match scan. Both timed Rust variants run in the same release harness.",
            "workloads":rows}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary",type=Path)
    parser.add_argument("cache",type=Path)
    parser.add_argument("--repeats",type=int,default=9)
    args=parser.parse_args()
    if args.repeats<3:parser.error("at least three measurement repetitions are required")
    args.binary=args.binary.resolve()
    print(json.dumps(main(args),indent=2,allow_nan=False))

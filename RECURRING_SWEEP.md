# Repeated threshold queries on frozen scores

A host that receives a new pair of thresholds after each screening decision can open one `rsi sweep-session` process. It sends the immutable scores and candidate priorities once. The engine validates the table, returns the round and candidate order, and then accepts new cutoffs without reading the scores again. When all thresholds are known in advance, the existing `sweep` command accepts them in one batch. A Rust host can reuse `SweepIndex::firsts` directly.

## JSON lines protocol

Send one compact JSON object per line. An initialization line has the following fields.

| Field | Meaning |
| --- | --- |
| `schema` | `perfit-rsi-sweep-session/v1` |
| `context_id` | A nonempty identifier for this fixed evaluation snapshot |
| `tables` | A `perfit-rsi-score-tables/v1` object |
| `priorities` | Optional mapping from every round ID to its complete ordered list of candidate IDs. The default order is lexicographic. |

The first response contains `ready` with the context ID and `rounds` with the frozen candidate order. Subsequent query lines supply the same context ID and a list of signed integer threshold pairs. Each pair gives the minimum candidate-minus-parent gain in the required and control splits, in that order. The reply contains `winners[round][query]`, using zero-based candidate indices and −1 for no qualifier. An empty threshold list returns one empty row per round. A changed context or malformed line ends the stream with exit code 2. A new process starts a new snapshot.

This example returns the candidates b, a and no qualifier for its three queries.

```sh
python3 - <<'PY' | target/release/rsi sweep-session
import json
from pathlib import Path
spec = json.loads(Path("examples/sweep.json").read_text())
print(json.dumps({"schema":"perfit-rsi-sweep-session/v1","context_id":"demo","tables":spec["tables"]}))
for pair in spec["thresholds"]:
    print(json.dumps({"context_id":"demo","thresholds":[pair]}))
PY
```

## Sparse candidate rosters

For small coordinate grids the engine already stores the first eligible priority at each cell. Large grids previously used a sorted threshold sweep that rebuilt a Fenwick tree with each call. The query first checks the first four priorities directly. The new sparse index records the earliest priority at the required-axis breakpoints of each control-axis Fenwick node. A single new threshold visits logarithmically many nodes and uses binary search on each node's breakpoints. Multiple candidates at the same cutoff share an inclusive boundary. A node stores another record only when its best priority changes.

Preprocessing the sparse points takes O(C log C) time for C candidates. The index limits stored breakpoint entries to 4C per round, keeping auxiliary space linear. It falls back to the sorted sweep when construction reaches that cap or a large query batch can amortize the original sweep. The breakpoints depend only on scores and priority, so previously unseen thresholds benefit immediately.

## Measurements

On macOS ARM64, the published six-chain panel produced identical winners for all **3,072** round-by-threshold decisions. Each timed run began with the same UTF-8 table. The interactive comparison returned all 48 winners after each of 64 distinct requests. Medians use seven runs after one warm-up.

| Public method | Total elapsed time | Comparator time divided by session time |
| --- | ---: | ---: |
| PERFITRSI 0.9 session with one initial table load | 9.677 ms | 1.00× |
| Independent Rust CLI call for each new request | 852.057 ms | 88.05× |
| All 64 pairs known up front, one Rust CLI call | 14.595 ms | 1.51× |
| Official BranchCert full-table function, prepared input reused | 242.622 ms | 25.07× |
| In-process Python scan with precomputed candidate frontier | 3.236 ms | 0.33× |

The prepared Python control was about three times faster than the session on this short workload. The session's largest gain came from eliminating repeated CLI startup and table transfer. The BranchCert result covers its full-table qualification function. The experiment makes no live scorer requests. A separate release benchmark measures in-process Rust queries on the public data against a direct Rust scan and NumPy, with the same cold and prepared boundaries for each implementation. [Matched in-process controls](RSI_SWEEP_0_9.json)

| Synthetic probes | 0.8 index including setup | 0.9 index including setup | Speedup over 0.8 | Direct Rust scan including preparation |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0.563 ms | 0.655 ms | 0.86× | 1.576 ms |
| 256 | 1.816 ms | 0.672 ms | 2.70× | 1.585 ms |
| 16,384 | 79.082 ms | 1.645 ms | 48.07× | 1.974 ms |

With the index already prepared, 16,384 distinct one-pair calls took 78.561 ms in 0.8 and 0.993 ms in 0.9, a **79.15×** speedup. A Rust scan starting from precomputed deltas took only 0.400 ms. It often examines just the first few eligible priorities on this panel. Including preparation, the 0.9 index was 1.20× faster than that scan. The larger roster is synthetic. This experiment measures exact selection speed; it supplies no evidence of improved model answers. [Full timing samples and implementation fingerprints](RSI_RECURRING_SWEEP.json)

## Reproduction

Run from a Git checkout that contains the published 0.8.0 commit. These commands build the release CLI, verify the published inputs and run the previous and current Rust libraries through the same release-mode harness.

```sh
cargo build --release --locked
python3 scripts/benchmark_recurring_sweep.py target/release/rsi /tmp/perfit-screen-bench-cache
```

The public comparison uses 64 distinct interactive requests on the six pinned BranchCert chains. Each method starts from the full serialized table. Measured time includes initialization. Both the official qualifier and the Python implementation with precomputed score deltas run in-process. The comparison also includes passing all thresholds to Rust at once. The large-roster comparison uses 2,048 synthetic candidates, deterministic permuted deltas on both axes and 16,384 distinct threshold pairs. It measures index construction from a decoded table, hot queries, and the sum of those costs per run. Each version checks every query against a direct Rust scan over candidate deltas. [Benchmark script](scripts/benchmark_recurring_sweep.py) · [Rust workload](examples/benchmark_recurring_sweep.rs)

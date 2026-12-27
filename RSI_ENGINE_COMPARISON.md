# PERFITRSI 0.9.0 across three types of RSI system

PERFITRSI exceeded 50× on several repeated evaluation operations. The direct external win was on the public BranchCert score tables, where 16 known threshold pairs took 0.559 ms with PERFITRSI and 60.814 ms using the official qualification function. The same workload was 1.14× faster than a Rust scan that prepared the candidate deltas once. On held-out answers, the new scope selector tied the strongest calibration model. None of the experiments demonstrated a fiftyfold reduction in answer errors.

## What was compared

| System | What its published result measures | What PERFITRSI can measure on the same kind of output |
| --- | --- | --- |
| BranchCert | Which candidate programs qualify on required and control tasks; its sequential methods also economize on paid scores. | Directly replayed the official full-table qualification function on its pinned tables. The existing score-read comparison with Σ+H remains a separate measurement. [Official repository](https://github.com/ZenAlexa/pay-once-certify-every-round) · [Score counts](RSI_QUERY_COST.json) |
| Harness RSIBench | Improvement of an inherited agent harness on unseen tasks with fixed model weights. The paper reports +8.33 percentage points for Claude Opus 5. | `heldout` computes task-weighted percentage-point lift from host results. The published rounded domain gains reproduce +8.33 points. PERFITRSI did not train or submit a harness here. [Paper](https://arxiv.org/abs/2612.41450) · [Arithmetic and assumptions](HELDOUT_SCORING.md) |
| Scale Labs RSI Bench | Hidden R&D task scores under compute and time limits; 0 denotes baseline and 100 the theoretical best. The published top mean was 29.7 across 45 tasks. | `heldout` checks graded receipts, applies both resource limits and computes normalized gap closure. Scale's published example gives 70.79 normalized points. No official PERFITRSI agent score was measured. [Leaderboard and scoring rules](https://labs.scale.com/leaderboard/rsi-bench) · [Published example](https://labs.scale.com/blog/rsi-bench) |
| Darwin Gödel Machine | End-to-end improvement of generated coding agents. The authors report a SWE-bench solve rate increase from 20% to 50%. | A host can pass a frozen archive of candidate outcomes to `scoped-route` and select a policy for each observable input scope. Our timings start after candidate generation and scoring. [DGM results](https://sakana.ai/dgm/) · [Archive selection](SCOPED_ROUTING.md) |
| CLS-RSI | Scoped skills and code selected on paired probes and evaluated for transfer. The paper reports a nine-benchmark average of 77.11 against 68.35 for its strongest comparison. | `scoped-route` maximizes fixes minus regressions under one development regression allowance shared across disjoint scopes. Transfer was measured independently on the law archive below. [CLS-RSI paper](https://arxiv.org/abs/2612.35114) · [Transfer record](RSI_SCOPE_TRANSFER.json) |

## Where the timing advantage holds

Wall times below are local release-build medians on macOS ARM64. For public threshold sweeps, both paths start from the same in-memory JSON bytes. The times include parsing, preparing data and finding the first qualifying candidate. They exclude disk I/O, process launch, model inference and output serialization. All 13,104 round-by-threshold decisions agreed. [Data and nine timed samples per workload](RSI_SWEEP_0_9.json)

| Known threshold pairs | PERFITRSI | BranchCert official | Speedup vs. official | vs. fastest NumPy control | vs. direct Rust scan |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.538 ms | 10.392 ms | 19.33× | 4.49× | 1.19× |
| 16 | 0.559 ms | 60.814 ms | 108.83× | 4.12× | 1.14× |
| 256 | 0.674 ms | 926.180 ms | 1,374.58× | 3.84× | 1.07× |

BranchCert's official function checks each threshold on the full table. The NumPy and direct Rust controls precompute candidate deltas. The growing speedup in the official-function column applies to repeated threshold evaluation. In the separate historical comparison against BranchCert's sequential Σ+H method, PERFITRSI used 28.94% fewer score reads; both reached 83.80% fresh main-task accuracy at 54,000 scores per chain. [Equal-budget replay](RSI_BUDGET_ACCURACY.json)

| New operation and workload | Measured advantage | Stronger control or cost of preparation |
| --- | --- | --- |
| Interactive screening, 64 one-at-a-time cutoffs on 48 public rounds | One `sweep-session` was 88.05× faster than launching Rust once per cutoff and 25.07× faster than repeated official BranchCert qualification. | The session took 9.68 ms including initialization; Python with precomputed deltas in an existing process took 3.24 ms. [Public replay](RECURRING_SWEEP.md) |
| Repeated sparse queries, 2,048 synthetic candidates, 16,384 distinct cutoffs | The new prepared Rust index was 79.15× faster than the actual 0.8.0 index. | Including construction, the gain was 48.07× over 0.8.0 and 1.20× over a direct Rust scan. [Method and timings](RSI_RECURRING_SWEEP.json) |
| Held-out scoring, 12,288 synthetic receipts, 4,096 budget caps | Prepared aggregation was 638.60× faster than a Rust scan repeated for every cap. | It was 3.31× faster than a sorted Rust control. Parsing and emitting the full JSON reduced the improvement over repeated scans to 2.96×. At one cap prepared scoring matched a direct scan. [Scoring comparison](HELDOUT_SCORING.md) |
| Scope-specific candidate selection, 32 synthetic scopes, 128 regression budgets | A shared CLI request was 60.03× faster than 128 separate Rust CLI requests. All 4,096 selected scope decisions matched the independent reference. | Reuse within one Rust process gave 7.96×. A resident Python bitset implementation finished in 9.75 ms, ahead of the 21.45 ms Rust CLI path. [Selector comparison](SCOPED_ROUTING.md) |

## Did the routing policy improve answers?

We fixed the model roster, training subjects, law test subject and 1% development regression allowance before scoring law. The router observes which of four models agree and can select a different member for each pattern. Only business and economics labels were passed to selection. On those 1,633 records, the optimal policy retained Gemini 3.1 Pro in every scope, even with no regression cap. The frozen policy therefore needs just that member's answer when deployed.

| Law cohort | Records | Single model | Scoped policy | Full weighted vote | No available member correct |
| --- | ---: | ---: | ---: | ---: | ---: |
| All original IDs, counting unavailable answers as errors | 1,101 | 213 errors | 213 errors | 278 errors | 104 |
| Records with four valid answers to the same question | 1,034 | 147 errors | 147 errors | 254 errors | 91 |

On the complete panel, retaining Gemini avoided 107 errors relative to the weighted vote. It tied Gemini at 85.78% accuracy. A perfect selector among the four supplied answers could reduce 147 errors to 91 at best, a **1.62×** reduction. A 50× result allowed **two** errors.

The original 1,101 IDs contain 1,037 distinct prompt and ordered-option tuples. In the fourth archive, 64 IDs refer to changed tasks and one is absent. We preserved the original roster, verified subject, prompt, option order and key for aligned IDs, and treated mismatches as unavailable. Invalid predictions further reduced the complete four-answer cohort to 1,034. The full-roster counts therefore measure archive availability as well as answer correctness. A diagnostic fallback that queried the strongest available member in calibration order achieved 171 errors on the full roster using 1,167 response slots. This fallback was evaluated after the mismatches were found. No live model calls were made. [Coverage, paired counts and input hashes](RSI_SCOPE_TRANSFER.json) · [Reproduction script](scripts/benchmark_scope_transfer.py)

## Reproduce locally

```sh
cargo build --release --locked
python3 scripts/check_target.py
python3 scripts/verify_answer_replay.py "$PWD/target/release/rsi" /tmp/perfit-answer-quality --fetch
python3 scripts/benchmark_sweep.py "$PWD/target/release/rsi" /tmp/perfit-screen-bench-cache
```

The public sweep requires NumPy. The three method guides link their timing drivers, example inputs, strong controls and measurement limits. The measurements support choices about evaluator throughput, batching and candidate selection. An end-to-end claim against a benchmark participant needs a submitted agent, identical tasks and resources, and fresh hidden-test scores.

The 0.9.0 checkout passed acceptance on macOS ARM64 with Rust 1.91.1. The packaged crate passed the same checks offline on Linux ARM64 with Rust 1.89.0. Each run passed 53 Rust tests, 39 Python tests and 28 binary self-checks, matched 102 Rust/Python reference cases, and reproduced all four archived answer-quality reports. The wall times in the comparison tables come from macOS.

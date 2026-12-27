# Scoring a fixed-budget held-out panel

A host can submit numeric verifier scores and measured resource use from a frozen candidate. PERFITRSI averages attempts within each task and assigns every registered task equal weight. The output is descriptive. The host controls the private test set, applies its grader, fixes the task and attempt roster before unblinding, and supplies the measurements.

## Published comparisons

Each task supplies one fixed baseline score. A retrospective curve varies the candidate's resource cutoff and retains that same baseline at every point. An equal-budget lift comparison requires a baseline measured at the corresponding cap. Use separate matched baseline measurements and requests when reporting such a curve.

| Benchmark | Reported outcome | Arithmetic check |
| --- | --- | --- |
| Harness RSIBench | Seven frozen models improved their Pi harnesses over five rounds on a 50-task training split. On 50 held-out tasks, Claude Opus 5 gained 8.33 percentage points, reaching 44.75%. | The published rounded domain gains, weighted by their 15, 15, 8 and 12 held-out tasks, yield (15 × 8.89 + 15 × 3.32 + 8 × 12.50 + 12 × 11.11) / 50 = **8.3294 pp**. [Paper, Table 2](https://arxiv.org/html/2612.41450v1#S4.T2) |
| Scale Labs RSI Bench | The publication reports a top mean normalized score of 29.7 across 45 R&D tasks, with three attempts scheduled per model and task. | Scale’s example improves a baseline of 11% to 74% against a theoretical best of 100%. Its gain of 63 percentage points closes **70.79%** of the available gap. [Evaluation protocol](https://labs.scale.com/leaderboard/rsi-bench) · [Published results and example](https://labs.scale.com/blog/rsi-bench) |

These figures describe the authors’ benchmark runs. The checks use aggregate values and cannot establish an official PERFITRSI submission, any individual attempt’s resource compliance, or an agent-quality speedup.

## Native input

```sh
cargo build --release --locked
target/release/rsi heldout examples/heldout.json
```

The example reports **12.5** normalized points at half the full resource envelope and **37.5** at the full envelope. [Runnable input](examples/heldout.json)

| Input | Interpretation |
| --- | --- |
| `candidate`, `split_id` | Host identifiers of the frozen strategy and held-out split. |
| `tasks` | Exactly one entry per planned task. Each supplies an ID, its fixed baseline, positive integer `time_limit` and `compute_limit`. For `gap_closed`, supply the theoretical `best`. |
| `attempts_per_task`, `results` | A positive, fixed attempt count and a mapping from every registered task ID to the corresponding ordered attempt slots. Missing slots, extra tasks, and duplicate task IDs fail validation. |
| `budget_bps` | Increasing integers from 0 through 10,000. A cap of 10,000 allows the full registered wall time **and** compute. A cap of 5,000 halves both allowances. The host chooses consistent units, such as milliseconds and GPU-milliseconds. |

A `scored` slot requires a finite numeric `raw` value and nonnegative integer `time_used` and `compute_used`. An `invalid`, `refused` or `platform_failure` slot carries only its status. A platform failure requires a replacement in the same slot before reporting the panel. This version requires complete rosters. Scale’s live leaderboard can provisionally report some pending reruns with fewer attempts.

| Metric | Scoring policy |
| --- | --- |
| `heldout_lift_pp` | Each baseline is the initial harness’s average held-out score on that task. Final raw scores and baselines lie in [0,1]. The report gives 100 times the task-weighted mean of final minus initial scores. Invalid, refused and over-budget attempts count as zero raw success; every scheduled slot stays in the denominator. |
| `gap_closed` | Score each completed attempt as 100 × (raw − baseline) / (best − baseline), bounded below by −100. Either higher or lower raw values can be better. Outcomes beyond the declared theoretical best are input errors. Invalid and over-budget attempts earn zero normalized points. A host-confirmed safety refusal is excluded under this protocol; an all-refused task prevents publication of the complete panel mean. |

The `within_budget` and `over_budget` counts partition the graded attempts. The response separately counts invalid slots and refusals. Over-budget completed observations can regain their original score at a higher cap, including negative scores. A sweep describes resource compliance of existing attempts. It does not predict how a candidate would have used a different budget if the host had rerun it.

## Measuring aggregation

Run `python3 scripts/benchmark_heldout.py` from the checkout. The local benchmark uses 45 and 4,096 synthetic tasks with three numeric receipts per task. The same release binary is measured against a contiguous scalar scan per cap and a sort-by-cost/forward-scan Rust implementation. All input processing and controls are included in the repository. [Source](src/heldout.rs) · [Timing harness](scripts/benchmark_heldout.py)

The prepared measurement starts with validated score contributions, includes building the index and producing the per-cap totals, and checks every cap against both controls to within 1e−10 points with exact counts. A single cap uses the direct scan. Small grids place each receipt in its first qualifying cap. Panels with many caps and few receipts use sorted costs; dense panels sum directly into basis-point bins. The in-process JSON measurement also includes parsing, validation, normalization and output serialization. A separate native CLI measurement includes process startup and pipes. Only the aggregation and replay code executes.

### Measured results

Medians from seven runs following two warmups on macOS ARM64, Rust 1.91.1, PERFITRSI 0.9.0. Each ratio divides the control time by PERFITRSI time. The JSON column uses the scalar scan as the control. [All raw timing medians and workload metadata](RSI_HELDOUT_BENCHMARK.json)

| Tasks × attempts | Caps | Prepared PERFITRSI | Prepared vs. scalar | Prepared vs. sorted | JSON vs. scalar | PERFITRSI CLI |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 45 × 3 | 1 | 0.23 µs | 1.01× | 7.42× | 1.00× | 4.43 ms |
| 45 × 3 | 16 | 0.67 µs | 2.83× | 2.53× | 1.04× | 4.11 ms |
| 45 × 3 | 256 | 1.92 µs | 14.89× | 0.93× | 1.06× | 4.32 ms |
| 45 × 3 | 4,096 | 7.75 µs | 52.28× | 0.73× | 1.08× | 10.17 ms |
| 4,096 × 3 | 1 | 20.62 µs | 1.00× | 11.49× | 1.00× | 31.51 ms |
| 4,096 × 3 | 16 | 45.42 µs | 4.61× | 5.19× | 1.01× | 31.69 ms |
| 4,096 × 3 | 256 | 51.12 µs | 59.43× | 4.74× | 1.14× | 31.57 ms |
| 4,096 × 3 | 4,096 | 73.71 µs | 638.60× | 3.31× | 2.96× | 38.69 ms |

On the larger panel, the first measured grid above 50× compared with repeated scans was 256 caps. Reading and validating the complete score document reduced that factor to 1.14×. The sorted control was faster on the small panel at 256 and 4,096 caps. A single full-budget task score is the usual leaderboard workload; its prepared time matched the scalar baseline. The 50× results concern retrospective sweeps over already graded receipts.

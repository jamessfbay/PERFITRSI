# OpenPhysics-Bench replay and milestone routing

PERFITRSI 0.14 adds an ordered fallback planner and a release guard for previously attained milestones. Both consume checker outputs. The experiments below reuse public records. No model was trained, no physics solution was generated, and PERFITRSI has no official OpenPhysics-Bench score.

## Source and checks

[OpenRSI Physics](https://openrsi.foundation/openrsi-physics/) publishes [site metadata, tasks and runs](https://github.com/OpenRSI-Foundation/openrsi-physics/tree/6427ba6bc9e1565af57e9a21c46ebc1f227004b3/data). We used the site's 2026-12-27 03:00 snapshot. The [official scoring script](https://github.com/OpenRSI-Foundation/openphysics-bench/blob/main/scripts/leaderboard_points.py) describes how to aggregate final checker points. The [PERFITRSI replay](scripts/replay_openphysics.py) pins the revision and verifies SHA-256 for all three inputs. It uses no gated problem bundles or trajectory downloads.

```sh
cargo build --release --locked
python3 scripts/replay_openphysics.py "$PWD/target/release/rsi" --fetch --check
python3 scripts/replay_openphysics.py "$PWD/target/release/rsi" --check
```

The first invocation fetches public JSON into `target/openphysics` when absent. The second works offline. Omit `--check` to print the [complete derived report](OPENPHYSICS_REPLAY.json), including model scores, policy fingerprints and individual task losses. For all 12 policies the script also delivers only the requested observations, one wave at a time, and requires the same decisions and charges as the archive replay. The snapshot and replay are for evaluation only. Respect the source's request to exclude the data from model training.

* The snapshot has 1,553 runs. Three pilot runs are excluded. The 1,550 included rows cover 27 models and 50 Full tasks. All 26 invalid outcomes remain in the denominator with zero points. Five included rows have a recorded budget other than six hours. None belongs to the routing panel below.
* Average points within each model and task first, then weight tasks equally. We checked each cell's run identities against the task catalog. All 27 Full and 27 Lite values matched the published two-decimal means within rounding precision. Full and Lite have 11 pairwise ranking reversals. Lite contains 20 of the Full tasks and cannot provide independent confirmation.
* Two models had three attempts per task. Selecting the highest attempt would inflate GPT-6.1 Sol by 2.94 points and Hy4 by 3.86. The planner rejects duplicate task and stage cells. The published model comparisons retain every eligible attempt.
* L3 alone does not imply 50 points. Of 494 L3 runs, 359 scored below 50. Treating the milestone cap as the achieved score would misstate the results. Always use `points` and `milestone` separately.

## Policy replay

The direct path uses GPT-6.3 Astra. The two-stage path tries DeepSeek V4.1 Flash (1214) first and escalates to Astra. The three-stage path inserts Gemini 4 Carbon between them. These are exploratory choices made after inspecting the public scores. Each stage has exactly one six-hour record per task. A stage consumes a complete archived run. The host is assumed to have a checker that exposes the result before it pays for the next stage.

| Policy | Stop condition | Reached / 50 | Runs | Mean points | List-price USD | Cost vs direct | Lower scores | Lost L4 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct | L3+ | 41 | 50 | 54.51 | 4,857.30 | — | 0 | 0 |
| Two stages | L3+ | 41 | 78 | 46.01 | 3,191.59 | −34.29% | 15 | 7 |
| Three stages | L3+ | 41 | 99 | 44.09 | 2,789.65 | −42.57% | 20 | 8 |
| Two stages | L3+ and ≥50 points | 28 | 90 | 52.24 | 4,284.35 | −11.80% | 4 | 2 |
| Three stages | L3+ and ≥50 points | 28 | 127 | 51.90 | 4,756.04 | −2.08% | 5 | 2 |
| Two stages | L4 | 21 | 95 | 54.01 | 4,655.98 | −4.14% | 3 | 0 |
| Three stages | L4 | 21 | 133 | 53.67 | 5,026.17 | +3.48% | 5 | 0 |

For the direct path, 28 tasks meet the joint condition and 21 reach L4. Ten of the direct path's 41 L3-or-higher outcomes are marked as reproductions. Nine of its 21 L4 outcomes are marked as reproductions. Reaching a milestone cannot establish a new discovery.

**What changed in the engine.** The three-stage L3 policy preserves the count at L3 but loses eight prior L4 outcomes. A project that requires these outcomes can set `policy.measurement.preserve_level` to 4. This blocks that regression even if another metric improves. The two-stage L4 policy keeps all 21 L4 results here, with three lower point scores. A separate primary-score gate still applies. We have left routing opt-in.

**Limits.** The cost column sums the public per-run cost estimates for the prefix consumed on each task. It excludes infrastructure, checker cost, queue time and the cost of discovering the policy. Sequential fallback can increase compute and latency. Each policy can use more than one six-hour run, so its point mean is a replay diagnostic, outside the official single-run comparison. The original outputs were produced independently. No later agent received an earlier agent's work. The data do not establish that the checker is available mid-deployment or that these savings generalize. Freeze the policy, costs and budget first, then evaluate on fresh tasks before approval.

## Host contract

See [model cost controls](COST_CONTROL.md#host-integration) for optional per-task floors, conditional escalation and the `cascade-panel` shared execution protocol. With conditional escalation enabled, the observed prefix follows the selected path and excludes skipped stages.

```sh
target/release/rsi cascade examples/cascade.json
```

The [example](examples/cascade.json) finishes `alpha` after the first stage. On `beta` the level passes but the score falls short. Only `beta` is requested from `specialist`. Append its result to `results` and submit the same document again. The library entry point is `perfit_rsi::cascade_document`.

| Input | Meaning |
| --- | --- |
| `schema`, `mode` | `perfit-rsi-cascade/v1` and either `plan` or `replay`. Plan accepts only the observed prefix ending at or before the first success. Replay also accepts unused future records. |
| `session_id`, `tasks`, `stages` | Use a unique tenant, project and round identifier for the session. List the whole task population before starting. Stage order is fixed, with at most 64 distinct stages. |
| `target_level`, `min_score_ppm` | Both minimums must hold. Levels range from 0 to 4. Scores range from 0 to 1,000,000. Multiply points out of 100 by 10,000. |
| `results` | One result per task and stage with a unique `evidence_id`, integer `level`, `score_ppm` and nonnegative integer `cost_micros` in one currency. A verified invalid answer uses level −1 and zero score. Omit an unresolved result. Keep infrastructure failures pending for reconciliation. |

The planner returns at most one next request per unresolved task. It stops at the first qualifying result. When all stages miss, it retains the highest level, then the highest score, then the earliest stage. Exhaustion remains a miss. All consumed attempts count toward cost. Incomplete panels return null aggregate score and reach count. Plan and replay never spend money or authorize promotion.

Persist the frozen `policy_sha256` and enforce a budget before dispatch. Reject an unexpected policy change. Deduplicate on `request_id` and reconcile unknown effects against the host ledger. Request IDs are stable across result order and restart. They identify work and carry no authorization. Use a trusted execution adapter and the runtime's [signed receipts](RUNTIME.md#signed-captures) for production evidence. The standalone planner cannot authenticate arbitrary JSON.

## Attribution

OpenRSI Foundation, [OpenRSI-Physics data](https://github.com/OpenRSI-Foundation/openrsi-physics/blob/6427ba6bc9e1565af57e9a21c46ebc1f227004b3/NOTICE), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changes include filtering, aggregation, policy simulation and task-level comparisons. The derived data in this document and `OPENPHYSICS_REPLAY.json` retain CC BY 4.0 attribution. PERFITRSI code uses the [MIT license](LICENSE).

# PERFITRSI 0.15 performance and quality

## Decisions

For a local service that already uses the Rust CLI, keep one `runtime-session` process open and batch feedback that can commit together. Retain individual calls for isolated effects. For cascades, measure both points and cost. Keep routing opt-in until a frozen policy passes a new evaluation. None of the six policies below preserved every score and milestone at half price. A [follow-up study](COST_CONTROL.md) reached that threshold on this panel with preexisting grades. It remains sensitive to the grade source and task mix.

## Local measurements

The [recorded results](SESSION_RESULTS.json) use release binaries on one Apple M1 Pro running macOS ARM64. The previous binary came from commit `c7488b7`. These are local latency and throughput observations without model calls.

| Input and transport | 0.14 CLI | 0.15 CLI | 0.15 session | 0.15 session with 32 deliveries per transaction |
| --- | ---: | ---: | ---: | ---: |
| Cascade P50, ms | 5.5971 | 5.6701 | 0.4283 | — |
| Cascade P95, ms | 7.5586 | 7.2343 | 0.4637 | — |
| SQLite unique events/s | 136 | 142 | 4,792 | 50,920 |
| SQLite P50 per request, ms | 6.9375 | 6.5723 | 0.1945 | 0.5643 |
| SQLite P95 per request, ms | 8.5178 | 8.4093 | 0.2526 | 0.6799 |

The cascade workload sends 50 synthetic tasks and 150 available results, consumes 99 attempts and checks for identical replies. It includes JSON transport and response parsing. We timed 100 requests after five warmups. The session reduced median latency by a factor of 13.07 versus the previous CLI. The one-shot cascade P50 was slightly slower.

For SQLite we sent 2,048 unique events and 64 repeat deliveries on one client with eight rotating case IDs. Each single-event path issued 2,112 requests. Batching issued 66 requests. Each run verified the final queue, unique event count, absence of spending and database integrity. Session startup and request construction are outside the timed region. The old CLI starts a process for every request. A batch has a single commit and one audit summary, so its throughput cannot be interpreted as independently acknowledged writes.

Three larger single-client batch runs each sent 131,072 unique events plus 4,096 duplicates. Throughput ranged from 49,227 to 52,123 unique events/s with a median of 50,188. Each trial lasted about 2.6 seconds. In a separate 30-second test with four clients, two scopes and individual transactions, throughput increased from 406 to 4,215 unique events/s. The sampled p99 for an original delivery followed by a duplicate fell from 34.82 to 20.68 ms. Both runs retained the exact number of unique events. Both tests reused a small set of cases. They do not establish performance with a growing queue or sustained production traffic.

```sh
cargo build --release --locked
python3 scripts/benchmark_sessions.py "$PWD/target/release/rsi" --large-batches
python3 scripts/runtime_soak.py "$PWD/target/release/rsi" --clients 4 --seconds 30 --session
```

Pass `--previous /absolute/path/to/rsi-0.14.0` to the first benchmark to add the historical one-shot comparison. Run the soak without `--session` against that executable for the four-client baseline. Keep other workloads quiet for capacity planning.

## Routing experiment

The [0.14 snapshot and aggregation rules](OPENPHYSICS.md) still apply. The [new script](scripts/benchmark_routing.py) checks the archived calculation against an incremental run that supplies only requested observations. The [derived report](ROUTING_REPLAY.json) records costs, call counts, policy fingerprints and changed cases.

| Policy | Attempts | L3+ | L4 | Mean points | Estimated USD | Lower scores vs direct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct Astra | 50 | 41 | 21 | 54.5127 | 4,857.30 | 0 |
| Challenge every unsaturated result | 89 | 41 | 21 | 54.6077 | 6,674.58 | 0 |
| Challenge unsaturated L4 results only | 60 | 41 | 21 | 54.6077 | 5,257.34 | 0 |
| Cheap first attempt on Lite only | 66 | 41 | 21 | 54.2839 | 4,630.18 | 2 |
| Six stages, stop at L3 | 181 | 41 | 13 | 44.0895 | 2,967.14 | 20 |
| Six stages, stop at L2 | 96 | 30 | 7 | 34.7035 | 1,081.77 | 30 |

**Quality.** GPT-6.3 Astra ran first. The second stage used the site's Opus 5.6 configuration, which includes fallback runs. We kept a challenger only if neither its level nor its score declined. Of 21 L4 results, 11 already had full points. Challenging the remaining ten raised three scores and tied the other 47 final scores. The gain was 0.095 points for an additional $400.04. Relative to challenging all 39 unsaturated tasks this saved 29 calls and 21.23% of total cost.

**Cost.** The Lite path tries DeepSeek V4.1 Flash before Astra on the 20 Lite tasks. The other 30 use Astra directly. Both stop at L4. The six-stage policies try the snapshot IDs `ds14`, `deepseek`, `luna`, `minimax`, `carbon` and `astra63` in order. Adding cheaper stages at L3 increased spending compared with the shorter 0.14 L3 route. The L2 route saved 77.73% against direct Astra while losing 30 scores. We would reject that policy under a zero-loss requirement.

**Limits.** The policies were chosen after looking at this panel. No model was trained. List-price costs omit checker and infrastructure overhead. A hypothetical selector with every outcome known could choose among 22 eligible models for $1,834.10 while matching or exceeding each baseline score and level. That calculation requires the answers in advance. It cannot be used as a live routing result. The small observed point gain needs fresh confirmation under an agreed budget. These are offline replays of independent runs, outside the official single-run leaderboard protocol.

```sh
python3 scripts/replay_openphysics.py "$PWD/target/release/rsi" --fetch --check
python3 scripts/benchmark_routing.py "$PWD/target/release/rsi" --check
```

[OpenRSI Foundation snapshot](https://github.com/OpenRSI-Foundation/openrsi-physics/tree/6427ba6bc9e1565af57e9a21c46ebc1f227004b3/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We filtered, regrouped and compared public run records. These figures and the derived routing data retain that attribution. Do not use benchmark data for model training.

## Candidate generation

A synthetic [regression test](tests/test_sessions.py) gives the generator eight labeled examples with two useful binary features and a unique serial number. The greedy rule chose a serial number and got 90 of 120 new tickets right. With `min_support=3` the two-feature rule got 120 right. This constructed example checks a known failure mode. It gives no estimate of production accuracy. The runtime still requires fresh evaluation and independent release approval.

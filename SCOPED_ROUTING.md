# Selecting candidates for disjoint scopes

A host can use one candidate strategy for billing tickets and a different one for returns. The host defines a scope from information available when routing a new case. Given development outcomes for each candidate, PERFITRSI selects a strategy per scope and spends a single regression budget across the whole roster. Cases outside the frozen scope map use the baseline.

## Fit and apply

```sh
cargo build --release --locked
target/release/rsi scoped-route examples/scoped-route.json
```

The example compares two billing strategies and one returns strategy with a common baseline. With one regression allowed, the optimal routing policy selects `quick` for billing and `specialist` for returns. Together they fix five development errors and introduce one regression. Spending the regression on billing would produce a smaller gain. [Input and schema example](examples/scoped-route.json)

Each scope has a unique `id`, a nonempty binary `baseline` score string, and its own array of candidate IDs and `scores`. A position identifies the same case for all candidates in that scope. The caller owns case alignment and ensures each development case appears in exactly one scope. A candidate may appear in multiple scopes. The baseline is always available, including when the candidate list is empty. Incomplete score strings are invalid. Label-dependent scopes would leak the correct outcome into the routing decision.

The selector maximizes fixes minus regressions while keeping total regressions at or below `max_regressions`. Equally good solutions first prefer fewer regressions, then the earliest candidate in the latest scope where the solutions differ. Priority is the baseline followed by candidates in input order. The report provides per-scope counts and selected strategy IDs. Apply the saved IDs to new cases, then score those outcomes through paired review and independent confirmation. A development regression budget constrains observed development outcomes. Future regressions require measurement.

To compare several budgets over the same archive, use `schema: "perfit-rsi-scoped-route-sweep/v1"` and supply `regression_budgets: [0,1,2]` in place of the single limit. The `results` array contains one complete single-budget report per requested limit in input order. Internally the selector counts paired flips, removes dominated options and retains the best partial policies for each reachable regression count. The sweep reuses this frontier across budgets. When every scope's best strategy fits, it takes the independent per-scope optima. Highly diverse options and tight intermediate budgets can increase the number of partial policies retained. [Rust implementation](src/scoped_route.rs)

## Comparisons with learning frameworks

| System | Published task and result | What the PERFITRSI measurement covers |
| --- | --- | --- |
| Darwin Gödel Machine | Maintains an archive of modified agents. Its authors report SWE-bench performance rising from 20.0% to 50.0% and Polyglot from 14.2% to 30.7%. [Sakana AI](https://sakana.ai/dgm/) | A host can export a frozen candidate archive's aligned outcomes for downstream routing. Candidate generation, editing and task solving require an end-to-end benchmark. |
| CLS-RSI | Tests a scoped change against paired failures and solved cases before considering broader use. Its authors report a nine-benchmark mean of 77.11 versus 68.35 for their strongest comparator. [Paper, revision 2](https://arxiv.org/abs/2612.35114v2) | A host can apply a common regression limit across scoped candidates. Held-out transfer and subsequent promotion require a separate experiment. |

## Reproduce the archive selection benchmark

```sh
cargo build --release --locked
python3 scripts/benchmark_scoped_routes.py "$PWD/target/release/rsi"
```

The benchmark generates 32 disjoint synthetic scopes, 1,024 cases per scope and 16 candidates per scope. It compares a single budget with a 128-budget sweep, checking every route ID and count against an independent Python implementation that uses integer bitsets and dynamic programming. The Rust CLI comparison includes separate process launches, while a second comparison gives both Rust API paths the same parsed JSON in one resident process. Five measured repetitions follow a warmup. Wall times exclude generation and model inference. [Benchmark script](scripts/benchmark_scoped_routes.py) · [Recorded results](RSI_SCOPED_ROUTING.json)

| Regression budgets | Separate CLI calls | Shared CLI | Separate resident Rust API | Shared resident Rust API | Resident Python bitset and DP, including JSON parse |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 8.08 ms | 8.06 ms | 0.406 ms | 0.407 ms | 4.86 ms |
| 128 | 1,287.49 ms | 21.45 ms | 49.85 ms | 6.26 ms | 9.75 ms |

For 128 limits, one CLI call was **60.03×** faster than independent calls. With both Rust paths starting from the same parsed input in one process the improvement was **7.96×**. The resident Python implementation completed the same 4,096 scope decisions in **9.75 ms**, versus **21.45 ms** for the end-to-end Rust CLI. Those two measurements have different startup and transport costs. The published 50× result applies to the separate-call workflow on this machine.

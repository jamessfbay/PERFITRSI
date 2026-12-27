# Exact candidate screening and query budgets in PERFITRSI 0.5.0

Use `rsi screen` to return every qualifying candidate from a complete score table. When each score requires a model call or test run, `rsi search` asks the host for individual scores until it can identify the first qualifying candidate in a frozen priority order. Use `rsi search-session` to reuse scores across rounds with a shared task roster and scoring context.

Each table contains binary scores. Subtract the parent's success count from the candidate's success count separately for the required and control tasks. Both differences must meet their respective integer minimums. An independent confirmation study assesses transfer to new tasks, cost, violations and eligibility for review. [Host and study protocols](README.md)

## Results

Six pinned BranchCert chains contain eight rounds each. Each round has eight candidates, 1,500 required MATH tasks and 1,500 control tasks. A candidate must solve at least 30 additional required tasks and lose at most 30 control tasks. Nine of 384 candidates qualify. Searching for the first qualifier selects a candidate in seven rounds and returns no candidate in 41. [Round totals and input fingerprints](RSI_QUERY_COST.json) · [Pinned upstream revision](https://github.com/ZenAlexa/pay-once-certify-every-round/tree/fb1c9c1897dcd2ec8a951029291c674380f4cbc2)

| Method on the same 48 rounds | Newly read scores | Share of full tables |
| --- | ---: | ---: |
| Full tables, including each round's shared parent | 1,296,000 | 100.00% |
| BranchCert official `parent_first_exact` | 581,241 | 44.85% |
| BranchCert Σ, mean of eight published reading orders | 300,229.75 | 23.17% |
| BranchCert Σ+H, mean of eight published reading orders | 251,117.25 | 19.38% |
| PERFITRSI single round, parent-based ordering | 365,241 | 28.18% |
| PERFITRSI single round, ordering includes earlier candidates | 293,112 | 22.62% |
| PERFITRSI session, score reuse with within-round ordering | 227,671 | 17.57% |
| **PERFITRSI session, score reuse with cross-round ordering** | **178,439** | **13.77%** |

The default session policy read **72,678.25 fewer cells (28.94%)** than the Σ+H mean. Its total was lower in each of the six chains. Both Σ variants have 384 records, eight orders times 48 rounds. Dividing each total by eight puts the methods on the same 48-round basis. Both completed every recorded decision and agreed with the full table. PERFITRSI certifies a decision using bounds over all possible values of the unread cells. These replay counts measure individual score requests. Actual inference bills, model queue times and host protocol overhead require a separate measurement. [Query replay](scripts/compare_query_cost.py)

On a separate 12-round pilot, the cross-round policy read 3,575 cells, the upstream deterministic method read 21,565 and the upstream Σ mean was 24,285.25. On round one, PERFITRSI read 1,246, four more than the deterministic method's 1,242. The pilot uses 300 different required tasks and shares all 300 control tasks with the main experiment. Savings depend on task distribution, candidate similarity and version reuse. [Pilot results](RSI_QUERY_COST.json)

| Median time to screen all 48 complete tables | PERFITRSI Rust | BranchCert official Python function | Optimized Python string counting |
| --- | ---: | ---: | ---: |
| Prepared in-memory inputs | 0.2004 ms | 3.1618 ms | 0.4191 ms |
| Parse the same in-memory JSON and screen | 0.5937 ms | 10.6241 ms | 2.0122 ms |

The arm64 macOS benchmark ran two warmups and 21 measurements in randomized order. Rust was **15.78×** and **17.90×** faster than the official complete-table function in the two settings. All 384 qualification decisions agreed. Timings exclude inference, process startup, disk I/O and output serialization. The compact Python control may skip control scores after a required-task failure. Rust validates every input score and returns both group differences. [Timings and platform](RSI_SCREEN_BENCHMARK.json) · [Upstream qualification function](https://github.com/ZenAlexa/pay-once-certify-every-round/blob/fb1c9c1897dcd2ec8a951029291c674380f4cbc2/branchcert/sigma.py#L260-L265)

## Complete tables

Encode each cell as ASCII `0` or `1`. The host freezes and retains the mapping between positions and tasks. Every version in a round uses the same task order within each group.

```sh
./rsi screen - <<'JSON'
{"schema":"perfit-rsi-score-tables/v1","rounds":[{"id":"r1","requirements":{"required":1,"control":0},"table":{"parent":{"required":"01","control":"1"},"v2":{"required":"11","control":"1"},"v3":{"required":"11","control":"0"}}}]}
JSON
```

The result has role `descriptive_only` and `rounds[0].qualifying` equals `["v2"]`. Candidate `v3` gains one required task but loses one control task and misses the control minimum.

## Single-round host protocol

Start `rsi search` and write one JSON plan to stdin. Both group sizes must be positive. List candidates in host priority order, using unique version names and reserving `parent` for the baseline. The budget limits new scores and can be zero. Read stdout one line at a time. For each `read`, look up or compute the score at the specified arm, split and zero-based index. Write `true` or `false` on a line and flush. A `result` ends the round.

In this plan the one-task control group has minimum −1, so every candidate satisfies it. The engine requests two required-task scores.

```json
{"schema":"perfit-rsi-search/v1","sizes":{"required":1,"control":1},"candidates":["v2"],"requirements":{"required":1,"control":-1},"budget":2}
```

| Engine output | Host response |
| --- | --- |
| `{"read":{"arm":"parent","index":0,"split":"required"}}` | `false` |
| `{"read":{"arm":"v2","index":0,"split":"required"}}` | `true` |
| `{"result":{"candidate":"v2","cells_read":2,"role":"finite_table_screen_only","terminal":"qualified"}}` | End of round |

For each group, the parent total and the minimum difference determine the candidate's minimum number of successes T. With s observed successes and r unread scores, the final total lies in [s, s+r]. The group passes when s ≥ T and fails when s+r < T. The engine returns `qualified` once a candidate passes both groups, `none_qualified` once all fail, or `budget_exhausted` when a decision requires another paid read. The latter two results carry a null candidate. Adaptive ordering preserves these bounds for any completion of the frozen table. Generalization requires fresh confirmation tasks.

## Sessions and cache identity

Keep one `rsi search-session` process open. Use the same JSON-line exchange, adding a `context_id` and `parent_version` to each round.

```json
{"schema":"perfit-rsi-search/v1","context_id":"fixture-1","parent_version":"v1","sizes":{"required":1,"control":1},"candidates":["v2"],"requirements":{"required":1,"control":-1},"budget":2}
```

The engine requests `v1` and `v2`. Responding with `false` and `true` yields two new reads and zero cache hits. Repeat the plan in the same process with budget zero to obtain the following result.

```json
{"result":{"cache_hits":2,"candidate":"v2","cells_read":0,"role":"finite_table_screen_only","terminal":"qualified"}}
```

The budget counts first reads in the current round. Cached cells remain available at zero budget. Closing stdin ends the session. Memory grows with the number of distinct stored cells. Each key identifies a version, split and task position within the session context. Bind the task roster and order, scorer, execution environment and randomness settings to the context, and bind each strategy to a stable version ID. Start a new session when any input that can change a score changes. The engine checks the context identifier and group sizes. The host establishes the meaning of the identifiers and the stability of the scores.

| `order` | Availability | Data used to order reads |
| --- | --- | --- |
| `parent` | Single round or session | The current parent's score on each task |
| `history` | Single-round default, also supported in sessions | Parent scores and already queried candidates in the round |
| `session_history` | Session default | At the start of a candidate's group, combine previously paid cells from distinct versions by task. Exclude the current candidate and count the parent once. Cache hits add no observations. |

Required tasks with a history of failure come first, allowing early rejection. Control tasks with a history of success come first, allowing early confirmation. Predictions change the read order. The integer bounds determine the decision. Rust hosts can call `search_with` or `SearchSession::search` and score cells through a callback. [Rust API](src/search.rs) · [JSON-line implementation](src/search_io.rs)

## Reproduction

Use a release toolchain and locally available Cargo dependencies. The first replay fetches the pinned public artifacts. Subsequent runs can use the cache. Interactive verification answers every individual request and takes longer than the in-memory replay.

```sh
cargo build --release --locked
python3 scripts/benchmark_screen.py target/release/rsi /tmp/perfit-screen-cache
python3 scripts/compare_query_cost.py /tmp/perfit-screen-cache
python3 scripts/verify_search_cli.py target/release/rsi /tmp/perfit-screen-cache
```

[Complete-table timing script](scripts/benchmark_screen.py) · [Interactive verification](scripts/verify_search_cli.py) · [Review and BI validation](RSI_REVIEW_VALIDATION.json) · [Public score comparisons](RSI_PUBLIC_RESULTS.json)

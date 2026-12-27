# Checking a host before enabling batched scoring

The session cache assumes that a version, split and task index always give the same binary score within a context. A scorer that sorts response rows, changes its random seed with batch width, or shares mutable state between tasks can violate this assumption while still returning a well-formed list. This preflight runs a small frozen panel through the actual scalar and batched Rust commands and compares both with the winner computed from every cell.

## Run the BI fixture

From the checkout, build the release executable and run the preflight.

```sh
cargo build --release --locked
python3 scripts/batch_preflight.py "$PWD/target/release/rsi" examples/batch-preflight.json
```

The example uses the 11 synthetic BI handoff cases, the frozen priority `["B", "C"]`, a batch size of four and a required gain of one success. Both sessions should select C. The fixture checks the local integration and gives no evidence about a production service. [Frozen plan and scores](examples/batch-preflight.json) · [Original BI threshold sweep](examples/bi-handoff-sweep.json)

## Run your scorer

Supply a fixture with a native session `plan`. Set the `context_id` to identify your task roster and order, scorer revision, environment and randomness settings. Freeze the candidate priority in the ordered `candidates` array and set the intended `batch_size` explicitly. The optional `table` provides expected answers for this exact snapshot. Omit it when checking repeatability and selection without a reference table.

Wrap the scoring entry point used by your host in a local Python module exposing `score(context_id, version, split, indices)`. The adapter must return a list with one Boolean per input index in the requested order. Preserve the real host's batching, ordering and state for the test. An explicit `false` records a scored failure. A missing result, `null`, integer or shortened list blocks the check. For the categorical ensemble protocol, an explicit null denotes a queried abstention and an absent member in a partial request denotes an unqueried member. Binary search accepts only scored Booleans.

```sh
python3 scripts/batch_preflight.py "$PWD/target/release/rsi" host-panel.json --scorer /absolute/path/to/host_adapter.py
```

Choose a small representative panel because the adapter will execute real requests. For a panel of N cells the preflight first requests each cell singly. It rechecks every cell in forward batches, then with the versions, splits and indices reversed. These three passes consume 3N response slots. Two fresh native sessions subsequently dispatch their actual requests, consuming up to twice the frozen per-search budget. The report counts these costs separately. A fixed table uses no model service. If the adapter serves cached scores, the result covers the cache path. Exercise fresh scoring to assess the underlying service.

Exit status zero means that all observed scores agreed, both sessions read the same cells in the same order and both returned the full-table decision. A terminal `none_qualified` is a valid agreement. An exhausted budget, malformed receipt or differing score blocks verification with a nonzero exit. A pass covers the specified panel, schedules and context. Recheck on the target host when changing the scorer or its serving configuration. [Native search protocol](RSI_EXACT_SEARCH.md) · [Preflight implementation](scripts/batch_preflight.py)

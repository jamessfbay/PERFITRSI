# Form D pre-registration preflight

Run from PERFITRSI on POSIX with Python 3.10+ and the standard library.
The public diagnostic always returns **hold**. The in-memory preflight can
establish **local structure only**. Neither operation creates a journal,
registers a plan, scores outcomes, contacts a service or grants authority.

## Public aggregate check

```sh
python3 -B -m tools.replication_preflight
```

`aggregate_readiness()` takes no arguments. It reads only the fixed sibling
`../CTOLoopRust/tests/fixtures/formd-reserve-v1.json` as data. It refuses
symlinks in the path, requires a regular file of 2,222 bytes, bounds the read
and checks SHA-256 before parsing. The required file digest is
`b9f1e0a583c0f39a28d676a74258092f32b58d4e7cb3838c73d890cb4f8bdcb9`.
Missing, changed or unsafe metadata yields a redacted blocker. No loader,
archive, labels or issuer records are needed.

The checked public metadata contains six panels and 21,638 issuers. Its
canonical inventory pin is
`b3a2cd3df8db4ca9b6f433c21923558cd14a52cf712de0e7f13585fbd6fc1cec`.
The diagnostic checks the inventory rules below. It cannot recompute issuer
order or weekly counts from the aggregate. It always reports the missing
bound plan, row manifests, prior exposure, dependencies and custodian
evidence. Read the JSON decision and blockers. A successful process exit
means the diagnostic ran.

## In-memory contract

```python
from tools.replication_preflight import preflight

report = preflight(plan, inventory, prior, expected=retained_pins)
```

Supply ordinary decoded JSON objects and lists with exactly the fields below.
Reject duplicate object keys before decoding loses them. Keep inputs stable
during the call. Digests are 64 lowercase hexadecimal characters. Positive
integers exclude booleans and floats. All references are inert strings.

`expected` has exactly the keys `plan`, `inventory` and `prior`. Each value
must be the independently retained `tools.replication.pin` of the corresponding
whole document, including list order. The recipe is
`sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()`
with Python's default ASCII escaping. File formatting does not enter these pins.
The caller must authenticate all three commitments separately from the
submission. Recomputing expected pins from submitted objects defeats drift
detection. Use the independently verified inventory pin for the intended
study. The reusable API also accepts structurally valid synthetic inventories.

On success the decision is `local_structure_only` and `binding` is
`pin(["formd-preflight/v1", expected])`. On failure the decision is `hold`
with a fixed reason code and no binding. Neither response echoes input
identities or exception text. Registration, scoring, custody verification,
L5 verification and production authorization flags remain false.

### Plan

The unchanged `tools.replication.validate` checks the [campaign protocol](meta-gate.md).

* Supply digest fields `root`, `objective`, `evaluator`, `start_model`, `learner`,
  `cost_meter` and `gate`. The gate must match `tools.replication.gate_id()`.
  Set `stopping` to `first_hold`. Supply positive `budget` and `registered_at`,
  at least three distinct positive `seeds` and exactly three ordered `families`.
* Each family has nonempty `train`, positive `settled` and two `panels` in
  primary then replication order. Each panel has digest `id`, digest `reviewer`,
  positive `opens` and `closes`, and nonempty `rows`. Reviewers must differ
  within a pair. Evaluation windows strictly follow registration and each
  previous close. Training must have settled by registration or the preceding
  family's final close, as applicable. These integers use the evaluation
  clock. Historical dates below never substitute for service times.
* Every row in `train`, `rows` or prior observations is a three-element list
  of case, dependence-group and source digests in that order. For a panel,
  the source is the opaque issuer key used by the inventory producer.
  Supply only digests. Do not supply issuer details or outcomes.

### Historical inventory

The exact `archive` value is
`b41e49d0dd3ef0bfa34286c9c31023bae132e1bf2e1c8d5766a14850d1b3cff6`.
The exact `source` string for equality comparison is
`https://huggingface.co/datasets/weio-ops/sec-form-d/resolve/4c185803226e8adb1891935e8fa452e1a6d06357/data/offerings.csv.gz`.
Require `historical` true and `outcome_scoring`, `production_authorized` and
`l5_verified` false. Top-level `issuers` must equal the sum over `panels`.

Match the six inventory entries by position to the flattened plan. Each has
exactly the following fields.

| Fields | Required values |
| --- | --- |
| `year`, `stage` | 2020, 2021, 2022 in order, each with `primary` then `replication` |
| `weeks`, `start` | 13 weeks starting at January 1 plus 0 or 26 weeks respectively |
| `close`, `settled` | Inclusive close 90 days after start, settlement 90 days after close, strictly before the next start. All dates use YYYY-MM-DD |
| `issuers`, `smallest_week` | Exact row count and smallest weekly block, at least 100 and 5 respectively. All 13 weeks must fit |
| `issuer_order` | Distinct digest of the ordered source list for this panel |

Compute `issuer_order` as `pin([row[2] for row in rows])`. This matches
SHA-256 of the compact JSON array in its original order. Never sort the
whole panel. Each group must occupy one contiguous block, with exactly
13 blocks and strictly increasing source digests inside each block. The first
hex digit of each source must be 0 through 7 under the producer's partition.

### Prior exposure and provenance

Supply one object with all four fields. The synthetic fixture in
[`tools/test_replication_preflight.py`](../tools/test_replication_preflight.py)
illustrates the format.

1. `training` is the exact ordered list of `pin(family["train"])` for the
   three families, including repetitions. Unchanged training rows may recur
   across families.
2. `observations` is a nonempty list of additional development rows, including
   earlier observations outside training such as selection and prior probes.
   List each once. Training rows already counted above cannot stand in for
   additional history.
3. `roots` contains each distinct training manifest pin and
   `pin(observations)`. It may also include explicitly used training or
   observation source digests and plan `root`, `start_model` or `objective`.
   No duplicates or other leaves are allowed.
4. `dependencies` is a nonempty list of summaries in topological order.
   Each has a fresh digest `id` and a nonempty list `inputs` of distinct
   declared roots or earlier summary IDs. Every root and intermediate must
   feed the final summary, directly or transitively. Unknown, forward,
   circular, shadowed and disconnected references fail.

Identity checks use a common namespace across roles. A panel group can
repeat only within its week. Development groups may cover multiple rows.
Reviewers may recur across pairs. Cases and sources must be unambiguous.
Panel identities, panel IDs, row pins, row-list pins, panel pins, issuer
orders and inventory summaries must remain separate from development rows
and manifests, plan origins, reviewers, summary IDs and dependency inputs.
Checks also cover enclosing plan and inventory commitments, dependency
records, input lists and the prior document.

## Trust boundary and tests

Opaque digests cannot establish a real entity mapping, actual week membership,
historical visibility, complete observation logs or independence. The inventory
lacks per-week boundaries and case mappings. A coordinated rewrite of the
documents and their trusted pins can preserve structural consistency. An
independent custodian must verify the mapping, source, timing, provenance,
unseen status, commitments, reviewers and single authorized history.
Later registration, freezes, metering and paired evaluation require their
own evidence. This check establishes no accepted generation, gain, L5 status
or production readiness. Production validation and release are separate.

Run the synthetic checks offline from the checkout root.

```sh
TMPDIR="$PWD" python3 -B -m unittest discover -s tools -p test_replication_preflight.py -v
TMPDIR="$PWD" python3 -B -m unittest discover -s tests -p test_replication.py -v
TMPDIR="$PWD" python3 -B -m unittest discover -s tests -p test_meta_gate.py -v
```

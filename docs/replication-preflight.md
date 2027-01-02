# Form D preflight and local paired journal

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

The public run on 2027-01-01 returned `aggregate_checked=true`, `decision=hold`,
six panels, 21,638 issuers and the inventory pin above. The five returned
blockers describe evidence unavailable to this diagnostic. They make no
claim about what an external custodian might hold.

| Blocker | Evidence the custodian must supply or verify |
| --- | --- |
| `missing_bound_plan` | Pre-access plan, gate revision and independently retained commitments |
| `missing_row_manifests` | All six ordered case, week and issuer manifests with verified mapping and partition |
| `missing_prior_exposure` | Complete development, selection and observation history |
| `missing_dependencies` | Closed provenance graph with authentic source and summary identities |
| `missing_custodian_evidence` | Independent access logs, timing, reviewer separation, unique journal and authenticated meter receipts |

**Zero real independent confirmations were verified.** Only public aggregate
metadata was checked. No reserve access or outcome evaluation was performed
for this readiness report.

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

The standalone guard and the bound journal share the
[campaign checks](meta-gate.md). Choose the protocol before pinning the plan.

* Supply digest fields `root`, `objective`, `evaluator`, `start_model`, `learner`,
  `cost_meter` and `gate`. The standalone v1 preflight above uses
  `tools.replication.gate_id()`. A new bound journal requires
  `tools.formd_replication.gate_id()` and its own preflight below.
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

## Bound journal for a future custodian

Use `tools.formd_replication` for **formd-paired/v1**. This protocol uses the
same Form D structural checks and the actual paired replay, trial receipts,
canonical storage and decision rules in `tools.replication`. The generic
journal uses a plan digest as its first line and a different gate. It
cannot register a Form D plan or award Form D status. The standalone
preflight proof alone cannot open a journal. Historical registrations
stay with their original source revision. Editing `replication.py` changes
the generic source pin too. Never re-pin an existing study, rewrite a
header or import earlier receipts to upgrade a history.

Use an immutable, independently reviewed checkout. Obtain the required gate
before freezing the plan.

```sh
python3 -B -c 'from tools.formd_replication import gate_id; print(gate_id())'
```

The gate commits to the protocol tag, the generic paired gate (including
`meta_gate.py`) and the SHA-256 digests of the guard and bound journal source.
The plan must already contain that gate when independently committed.
Supply the original three documents and three retained pins on **every**
call. A new set of self-consistent pins cannot replace the commitments in
an existing journal.

```python
from tools import formd_replication as journal

docs = (plan, inventory, prior)
preview = journal.preflight(*docs, expected=retained_pins)
if preview["decision"] != "local_structure_only":
    raise ValueError("preflight hold")
# Independently verify and retain the preview binding before registration.
initial = journal.register(path, *docs, expected=retained_pins)
if initial.get("head") != preview["binding"]:
    raise ValueError("registration hold")
retained_head = initial["head"]
# Keep the head outside this journal and authenticate the next event.
result = journal.record(path, *docs, event, expected=retained_pins,
                        expected_head=retained_head)
# Retain any newly committed head, including a terminal statistical hold.
if "head" not in result:
    raise ValueError("submission rejected")
retained_head = result["head"]
replayed = journal.audit(path, *docs, expected=retained_pins,
                         expected_head=retained_head)
```

The preview opens no journal. Registration exclusively creates a new file.
Use a protected local directory under custodian control. The first line is
the canonical encoding of this object followed by a newline.

```python
from tools.replication import pin

header = dict(protocol="formd-paired/v1", gate=plan["gate"],
              expected=retained_pins, preflight=pin(["formd-preflight/v1", retained_pins]))
binding = pin(header)
```

The binding is the initial head. Each following line is exactly one canonical
event plus newline. Its pin becomes the next head. Audit opens read-only.
Record locks exclusively, compares the entire header and retained terminal
head and replays the chain from genesis. Missing required arguments are
Python call errors. Invalid inputs, drift, forks, truncation, noncanonical
lines, disconnected graphs, unmetered submissions and extra looks receive
a hold without a new head or an append. No untrusted reason text or score
details are returned.

### Event contract

Use exactly the following fields. See the executable
[synthetic example](../tools/test_formd_replication.py) for construction.

* Every event contains `kind`, `binding`, `previous`, `family`, `at`, `parent`
  and `child`. Use the retained binding, current head, `pin([binding, g])`
  for zero-based family `g` and a strictly increasing positive evaluation
  time. Each family has one freeze and two scores in order.
* A `freeze` adds `reads` and `reads_sha256=pin(reads)`. Parent and child are
  algorithm digests. Start at the registered root and inherit the previous
  pair's child. Freeze after training settlement and before primary opening.
  Every read node has a fresh `id` and distinct nonempty `inputs`. Permitted
  leaves are the current parent, current training manifest and sources,
  common start model and objective. Every intermediate must lead to the last
  node, the child, which directly consumes parent and training manifest.
  The prior exposure graph is evidence of history, never an extra training
  permission. No read output can alias it, a reserved identity, a reviewer,
  a previous output or a score commitment.
* A `score` adds `panel=pin(panel_document)` and the registered `reviewer`.
  Score after that panel closes and before the next opening for the primary.
  Each arm has `algorithm`, `train` (manifest pin), `start_model`, `evaluator`,
  `objective`, `cost_meter`, `budget` and ordered `runs`.
* Each run has `seed`, positive `fit` and `evaluation`, nonnegative `search`
  and `retries`, fresh opaque meter digests `fit_id` and `evaluation_id`,
  `hits` and `receipt`. Use integer charges and ordered [case digest, integer
  bit] pairs. Meter identities must be unique across roles, seeds, panels,
  generations and other identities. Re-sealing reused IDs fails. After
  assembling the event compute each receipt with
  `tools.replication.trial_receipt(event, role, trial)`. It covers the
  binding, chain, scope, arm configuration, meter IDs, charges and hits.
  Authenticate actual work and charge all search, fitting, evaluation and
  retries externally. Freshly invented digests cannot establish fresh work.

A structurally valid score is flushed and synced **before** judgment. A
failed paired gate, six-panel adjustment or aggregate or per-seed efficiency
test consumes that look, returns `hold` with its head and permanently stops
the campaign. Keep that head. Never retry a failed look. A suffix after a
hold is invalid. On storage errors stop and reconcile the file and external
head independently. Rollback after write errors is best effort and a crash
can interrupt it.

Success returns `local_structure_only`. After registration and each accepted
event it includes the binding, head, `completed_families` and `next_event`
(`freeze`, `first_panel`, `independent_panel` or null after nine events).
These are structural positions. Even a complete synthetic run reports zero
independent confirmations and all authority flags remain false.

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
TMPDIR="$PWD" python3 -B -m unittest tools.test_formd_replication tools.test_replication_preflight -v
TMPDIR="$PWD" python3 -B -m unittest discover -s tests -p test_replication.py -v
TMPDIR="$PWD" python3 -B -m unittest discover -s tests -p test_meta_gate.py -v
```

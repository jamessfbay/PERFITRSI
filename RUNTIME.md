# PERFITRSI Runtime 0.15.0

The Rust runtime owns a durable round for each tenant, project and versioned strategy profile. It selects a bounded change, requests work, runs the existing paired evaluator, waits for release approval, and reconciles host state. The host owns real observations, effect identities and the binding used by the business application. A timer can restart at any point.

## Sessions and batched feedback

After registration and binding, start `rsi runtime-session /absolute/path/to/db` with one acting credential in `RSI_TOKEN`. Use local pipes accessible only to that principal. Each newline-delimited JSON command receives one reply. The process reuses a local SQLite connection and prepared statements. Every command checks the credential and scope again, including expiration and revocation. Use `rsi runtime` for initialization, rotation and PostgreSQL. Close sessions before replacing or restoring a database.

```json
{"op":"signals","tenant":"example-org","project":"helpdesk","profile":"support-routing/v1","signals":[{"event_id":"e1","evidence_id":"r1","case_id":"a","kind":"misrouted_ticket","version":"router-2026.12"},{"event_id":"e2","evidence_id":"r2","case_id":"b","kind":"misrouted_ticket","version":"router-2026.12"}]}
```

The host can submit 1 to 256 signals in one command on either backend. Single-signal validation, ordering and deduplication apply. All rows belong to the outer scope. Conflicting identities, invalid rows or queue overflow abort the whole transaction. A successful response reports `batch.accepted` and `batch.ignored`. Accepted events may update an existing pending case. The event ledger retains individual identities while one audit summary covers the state-changing batch. No job is dispatched by ingestion. If the response is lost, resend identical event and evidence IDs.

For cascade planning, start `rsi cascade-session`. Each line carries a complete plan with its observed prefix. Keep the same session ID and policy between requests, and persist the evidence outside the process. Both session commands return a JSON error on an invalid request and continue after a recoverable error. Oversized or unreadable frames terminate the process. Reconcile a lost job response with `lookup` before executing another effect. See [session benchmarks](RUNTIME_PERFORMANCE.md).

## Adaptive policies

Use [`exact-route`](INPUT_ROUTING.md) before model dispatch when the host has an explicit input contract. To enforce an observed spending limit, set `policy.min_cost_reduction_bps` to `5000` for at least 50% savings against a positive baseline. Enter comparable costs for every pair. Missing observations block admission. Combine with `policy.measurement.max_case_loss_ppm: 0` for a per-case veto. This option adds a condition to the existing gate and preserves its quality, evidence and approval requirements.

For repeated tasks with a trusted historical grade, [freeze both thresholds per task](COST_CONTROL.md#host-integration) before dispatch. Use `cascade-panel` for shared policy experiments only when the same execution is valid across policies. Keep independent confirmation and production approval separate.

These options are disabled when omitted. A new plan must be frozen before paid dispatch.

* Add `min_support` to a `learn` generator to search all single features and pairs. It must be between 2 and `limits.batch_size`. Cases need distinct IDs. Any conflicting label disqualifies a guard. An untried rule with greater support wins, then fewer features, then the patch digest. A partial batch without a qualifying guard waits for new evidence without consuming a round. A full unsuccessful batch counts toward the existing stop limit. The original greedy generator remains available for longer conjunctions.
* Set `policy.measurement.max_case_loss_ppm` in the range 0 through 1,000,000. Zero protects every comparable primary score. A value of 10,000 permits an absolute loss of 0.01 on the unit scale. For repeated scores, compare within-case means. Losses strictly above the limit veto admission and appear in `slices.case_loss.lost_cases`. Early canary protection uses `limits.harm_min_pairs`. The next round receives `prior_outcome.case_loss` after rollback. Combine with `preserve_level` to enforce both conditions.
* An optional `routing` object in the [cascade document](OPENPHYSICS.md#host-contract) maps task IDs to frozen segments and segment names to ordered subsets of the registered stages. Both maps may be omitted to retain one shared path. The example below assumes `tasks` contains `a` and `b` and the registered stages include all three names.

```json
{
  "routing": {
    "segments": {"a":"routine","b":"critical"},
    "paths": {"routine":["economy","primary"],"critical":["primary","specialist"]},
    "preserve_both": true
  }
}
```

With `preserve_both` the incumbent result is replaced only if neither score nor level decreases and at least one improves. To challenge only strong results, set `routing.refine_from_level` and enable `preserve_both`. A first result below that level ends the task as a miss unless it already met both targets. For example, use level 4, a score floor of 1,000,000 and a refinement threshold of 4 to challenge only unsaturated L4 results. This is selective refinement, so it will not rescue an invalid first attempt. The complete routing configuration is included in the policy digest. Leave it out to preserve 0.14 request identities. Check score and milestone regressions again against the deployed baseline before promotion.

## Register a project

The same binary can serve independent projects. The database scope consists of `tenant`, `project` and `profile`. Two projects may share both a tenant and a profile name. Scope-specific credentials, event keys, versions, reservations, approvals and audit rows keep their runs separate. The worker runs one scope at a time. Start one worker per active scope or schedule multiple embedded workers.

```sh
cargo build --release --locked
python3 examples/support_runtime.py "$PWD/target/release/rsi"
```

This exercise uses synthetic tickets and isolated databases. It starts a new native Rust worker process for each step. The first canary triggers rollback, the second passes, and the adapter verifies the selected version and four reserved jobs. Python implements the example project's ticket classifier and test harness. The scheduler and decision engine run in Rust. [Standalone client and adapter](examples/support_runtime.py)

Use the [registration document](examples/support-runtime.json) as a template. The owner registers three distinct service credentials as described below. The host then reports its real baseline, current writer epoch and empty canary. A new installation can start with this confirmation alone.

```sh
target/release/rsi runtime "$RSI_DB" < examples/support-runtime.json
```

The following operations use the host credential in `RSI_TOKEN`. Submit each JSON object separately on stdin.

```json
{"op":"bind","tenant":"example-org","project":"helpdesk","profile":"support-routing/v1","active":"router-2026.12","epoch":"install-1","simulated":true,"canary":null}
```

```json
{"op":"signal","tenant":"example-org","project":"helpdesk","profile":"support-routing/v1","signal":{"event_id":"event-1","evidence_id":"decision-1","case_id":"ticket-1","kind":"misrouted_ticket","version":"router-2026.12"}}
```

| Registration field | Project contract |
| --- | --- |
| `baseline` | Current strategy version in the host's own namespace. The host confirms this same value at bind and freeze. |
| `metrics` | One Boolean or bounded numeric primary metric and a map of nonnegative numeric protected metrics with direction `lower` or `higher`. The existing evaluator validates and fingerprints the profile. Register a new profile version for a metric change. |
| `rules` | Optional with a generator. Ordered array of signal kinds in `on`, a nonempty JSON `patch`, a measurable `goal` and a `falsifier`. The host interprets and validates its own patch vocabulary. |
| `simulated` | Immutable mode echoed by the host. Keep test projects and live workloads in separate scopes. |
| `budget`, `max_stalled` | Total reservation units and consecutive unsuccessful rounds allowed for this registration. |
| `canary_percent`, `window_seconds` | Integer percentage from 1 to 25 and observation window from one second to 30 days. |

The engine selects an untried patch for the oldest signal it can serve. It ranks eligible rules by family history, number of matching cases, smaller patch size and registration order. Each candidate records the parent, targeted failures, prior outcome and falsifier. A rollback creates a `regression` signal. Unmatched evidence waits for additional rules. In `idle` or `awaiting_rules`, the owner can append rules from a generator using `extend` and the current `parent`. The command preserves spent units and prior evidence. The next test still needs a matching signal. New rules never change an in-flight experiment.

The optional `family` field groups related patches. Add `"family":"retry","vary":{"field":"attempts","values":[1,2,3]}` to a rule with an existing nonempty patch that omits `attempts`. The engine expands up to 32 scalar choices for one field. It ranks a family by `(promoted + 1) / (promoted + failed + 2)`. Unseen families start at 0.5. Rejections, denials and confirmed rollbacks count as failures. Use `limits.patch_keys` to restrict top-level keys. This ranking is a scheduling heuristic. The host must enforce domain semantics, permitted values and equivalence of alternate patch encodings.

## Evidence policy

The owner may set `policy` and `limits` during registration or send `configure` with the scope identifiers when idle, observing before initial binding, awaiting rules or stopped. Supply each nested object in full. Omitted keys in a supplied object revert to defaults. The following example uses a five-minute canary and requires cumulative safety panels at least every 30 seconds.

```json
{
  "op": "configure",
  "tenant": "example-org", "project": "helpdesk", "profile": "support-routing/v1",
  "window_seconds": 300, "canary_percent": 5,
  "policy": {"min_pairs": 30, "gain_bps": 500, "protected_bps": 200, "cost_bps": 1500, "alpha_bps": 500},
  "limits": {
    "max_pending": 1024, "batch_size": 32, "lookup_seconds": 30,
    "monitor_seconds": 30, "harm_min_pairs": 10, "rollback_seconds": 300,
    "require_allocation": true,
    "quota": {
      "per_job": {"cases": 100, "tokens": 100000, "micros": 500000},
      "total": {"cases": 1000, "tokens": 1000000, "micros": 5000000}
    }
  }
}
```

The policy shown gives the defaults in basis points. Save just the inner `policy` object for `review --policy FILE` or `review-gate --policy FILE`. Relative gain, protected regression and cost thresholds use exact rational comparisons. The cost threshold permits higher spend with better unit efficiency. Missing observations block release. The report includes worst and best net fixes for missing primary values. Mandatory checks and zero policy violations remain hard requirements.

A fixed binary shadow or observed panel also has to pass a one-sided paired sign test against equal fix and regression probabilities. Only discordant pairs enter the test. With one fix and no regressions, the p-value is 0.5. The test checks the direction of the effect. The separate observed gain requirement does not establish a confidence bound on its magnitude. Under independent, fresh, fixed panels, shadow attempt `i` spends `alpha / (i × (i + 1))`. Attempts start at one and persist across retries and reconfiguration. Final online confirmation must independently pass at the same level. Standalone CLI invocations have no shared attempt ledger. Select the sample size and independent units in advance. Reusing outcomes, selecting cases after seeing results or repeatedly inspecting an unfinished panel invalidates the interpretation.

Use `rsi power 5 0.8 0.05` to plan a fixed sign test. With five discordant pairs and a true fix share of 0.8, all five must favor the candidate. Conditional power is 0.32768. The calculation excludes concordant pairs, missing data and the other admission checks.

A normal queue accepts 1,024 pending case groups and takes 32 per round by default. Backpressure returns an error and rolls back both ID claims. Confirmed rollback feedback can exceed the normal queue limit. An optional `quota` reserves all three per-job maxima before a proposal, replay or shadow job. The host must enforce `resource_cap` and report actual `usage` in the same units, including the exact number of pairs. Define one currency per project for millionths (`micros`). Uncertain delivery holds the full reservation. A valid receipt releases the unused portion once. The demo adapter uses the default job-only budget.

Use `configure` with `restart: true` and sufficient `budget` and `max_stalled` to reopen a stopped scope for fresh feedback. This preserves attempts, spent resources and evidence identities. Existing approvals are cleared. A new metric definition requires a new profile version.

## Canary safety

During `observe`, send `monitor` with the scope, a unique `look_id`, `epoch`, `baseline`, candidate `version`, `snapshot`, `canary_percent`, `window_start` equal to `due - window_seconds`, and cumulative observed `pairs`. Each update appends new observations in order. The final `observed` receipt must include the entire unchanged prefix, followed by any additional pairs. Each execution and arm identity is claimed once. The host pushes these updates separately from the worker. See the [executable fault scenarios](tests/test_runtime_safety.py).

* Contract or policy failures and missing required observations stop the canary immediately. After `harm_min_pairs` (default 10), a protected metric breach or a one-sided regression sign test at `0.05 / (look × (look + 1))` also requests rollback. Protected metric thresholds are operational stops. The statistical spending rule applies to the sign test at prescheduled looks only.
* With `require_allocation`, supply `"allocation":{"canary":50,"control":950}` on each look and the final observation. Counts must be cumulative across all assignments. A two-sided Hoeffding alarm compares the observed split with the requested share using `0.01 / (look × (look + 1))`. Counts alone cannot establish randomization, balance within subgroups or completeness.
* Windows over 60 seconds default to a 60-second heartbeat. A shorter interval can be configured. Short windows allow optional updates by default. The next tick requests rollback if a required update is overdue, the wall clock moves behind the last persisted transition, or observations time out. Keep a worker running and install a host-side expiry for outages. No intermediate look can promote.

## Generating new candidates

A named project may omit `rules` when it registers a `generator`. Both generation modes require a nonempty `limits.patch_keys` allowlist. Static rules take priority when any untried one matches. Generated patches have the same version archive, duplicate checks, approval binding and rollout limits as static ones. Changes remain declarative data. Only the host can interpret them.

**Native learning** uses the following registration fields.

```json
{
  "generator": {"kind":"learn", "features":["topic","locale"], "actions":["billing","tech"]},
  "limits": {"patch_keys":["override"], "batch_size":32}
}
```

Each failure carries `features` with declared scalar fields and a `desired_action` from the action list. The solver builds conjunctions of observed feature values, preferring predicates that exclude conflicting labels. It selects an untried consistent rule with the highest observed coverage and then the fewest predicates. For example, two refund failures and one device failure can yield `{"override":{"when":{"topic":"refund"},"action":"billing"}}`. Apply the override only when every predicate matches. Conflicting or exhausted examples can end a round without dispatch. After a rollback the engine requeues labeled triggers subject to capacity and excludes the failed patch. Use pseudonymous, non-sensitive features.

**Open-ended generation** is a metered adapter operation. Register `"generator":{"kind":"adapter","protocol":"ticket-phrases/v1"}` with `"limits":{"patch_keys":["terms"]}`. The `propose` job includes `generator`, `failures`, `prior_outcome`, `baseline`, `policy`, `patch_keys` and a null candidate. The adapter can implement a domain program, search process or model. Give any external service the original job ID for idempotency. Return the normal receipt envelope plus `version: null`, `parent` equal to the baseline, and exactly one `rule` with `on`, `patch`, `goal` and `falsifier`. With quotas, report zero evaluated cases and actual token and currency usage. A valid proposal advances to freeze. Duplicate patches end the attempt. Code execution, patch semantics and isolation belong to the host. See [the two-round example](examples/autonomous_runtime.py).

## Continuous and repeated measurements

Add a `measurement` object inside the owner-controlled `policy` or use this JSON as the CLI `--policy` file.

```json
{
  "measurement": {
    "repeats": 3, "judge_version": "quality/v1",
    "latency_metric": "latency_ms", "groups": ["chat","email"],
    "min_group_pairs": 20, "max_group_loss_bps": 100
  }
}
```

* The default `repeats: 0` uses Boolean outcomes. One uses a single number in [0,1]. Values from 2 through 128 require a pinned judge and exactly that many numeric scores per arm. Use independent repeat seeds and store the frozen judge version on both arms. Missing scores block admission. Version drift or invalid numbers invalidate the input.
* For numeric outcomes, compute the mean of each arm within a case. Each independent case contributes one difference in [−1,1]. The one-sided Hoeffding bound is `exp(−n × max(mean_delta,0)² / 2)`. The final gate compares this bound to the allocated level. Early safety checks use the opposite direction. The report includes paired variance, average within-case variance, case counts and worst/best mean bounds with missing values. The bound assumes independent cases from a fixed sampling design. More repeats cannot create additional cases.
* Supply a nonnegative latency field on both arms. The nearest-rank p95 and p99 are compared separately with `protected_bps`. A positive tail against a zero baseline is a breach. Declare required labels in `groups` and put `group` on each pair. An unknown group invalidates the panel. An undersized required group blocks final admission. An adequately sampled group losing more than `max_group_loss_bps / 10000` in absolute mean utility vetoes release. These are operational limits, with no claim of subgroup statistical significance.

## Preserving checker milestones

Set `policy.measurement.preserve_level` to an integer from 0 to 4 to protect a previously achieved level. Both arms must supply an integer `milestone` from −1 (explicitly invalid) through 4. Missing levels block admission. A candidate dropping below the configured level on any previously qualifying case is rejected even if it improves the primary mean. The report separates `slices.milestone.lost_cases` and `gained_cases`. Omit `preserve_level` for the existing contract.

For example, a threshold of 4 protects a move from 4 down to 3. A threshold of 3 allows that move and protects a move from 3 down to 2. The existing canary minimum `limits.harm_min_pairs` applies to the early protection check. A confirmed rollback passes the affected case IDs to the next candidate through `prior_outcome.milestone`. Signed panels must include the levels in the original capture.

Use the [cascade planner](OPENPHYSICS.md#host-contract) in a host adapter to request only the next unresolved stage. The adapter remains responsible for the session, individual effects and spending limits. Planning does not grant approval, bypass a holdout or replace the normal runtime ledger.

## Signed captures

New named projects with `simulated: false` must include `trust` with `source_key` and `receipt_key`, distinct hex-encoded 32-byte Ed25519 public keys. Existing registrations retain their old mode. An owner can enroll keys once with `configure` while quiescent. Key replacement requires a separate registration. Do not share private keys or pass them in runtime commands. The signed path covers receipts and monitoring panels. Other commands retain their role credentials.

1. The independent capture service writes an immutable UTF-8 JSON record. For a receipt this is the exact receipt body without `proof`. For a safety look it is the complete scoped `monitor` command without `proof`. Give each arm a unique immutable `source_record_id` in addition to its evidence ID. Keep source records available to auditors.
2. Calculate `H` as lowercase hexadecimal SHA-256 of the original UTF-8 bytes. The source signs the UTF-8 bytes of `perfit-rsi/source/v1\nH`. Replace `H` with the actual digest and `\n` with one LF byte. Encode the 64-byte signature as hexadecimal `S`.
3. After checking the source and actual execution, the adapter signs `perfit-rsi/receipt/v1\nH\nS` with its independent key. Attach `proof` with `raw` (the original JSON string), `source_signature` (`S`) and `receipt_signature` (hex). Use no trailing newline in either signing message.
4. The runtime verifies both signatures, checks parsed capture equality, binds the job or look ID to the source hash and checks the original arm identities. A changed receipt, mismatched scope, reused record or invalid signature leaves the transaction uncommitted. The audit retains the hash and signatures. The 32 MiB message limit includes the embedded raw record.

Run `python3 examples/signed_capture.py "$PWD/target/release/rsi"` with an Ed25519-capable OpenSSL executable. The [interoperability demo](examples/signed_capture.py) generates two temporary key pairs, changes the payload, changes the raw bytes only and substitutes a signature. It requires three rejections followed by successful replay of the original capture. Both signers run locally for this exercise.

The [signed integration test](tests/runtime.rs) includes a reference encoder using test keys. This proves what the two key holders attested. It cannot detect collusion, fabricated upstream logs or omitted traffic. Keep collection, signing and adapter operation independent.

## Shared PostgreSQL storage

```sh
cargo build --release --locked --features postgres-store
target/release/rsi runtime postgres < registration.json
target/release/rsi worker postgres "$TENANT" "$PROJECT" "$PROFILE" "$ADAPTER_PATH"
```

Load `RSI_DATABASE_URL` through a secret manager on each worker. Use a PostgreSQL connection configuration with one or more host names, ports, database and user, for example `host=db-a,db-b port=5432,5432 dbname=rsi user=rsi_service`. TCP connections require TLS with trusted server certificates. A private Unix socket can be used locally. The service account needs privileges to initialize the `perfit_rsi` schema on first registration. Avoid putting credentials in arguments. A binary without the feature rejects the reserved `postgres` name.

The client selects a read-write endpoint. Each mutation takes a transaction-scoped advisory lock derived from the project scope. Lease deadlines use database time. Reads use a repeatable snapshot. State, audit, reservations, claims, versions and lease generations use the same transaction. The host effect ledger must also be shared and enforce job uniqueness and monotonic fences atomically. A SQLite file on each worker cannot coordinate cross-machine effects.

Provision replication, fencing of the old primary, backups and failover externally. The runtime sets synchronous commit on writes. Durable replication depends on the PostgreSQL cluster having synchronous standbys. `health` reports whether the server is in recovery and whether synchronous standbys are configured. Configuration alone cannot prove a healthy replica. Use a common writable service endpoint or a multi-host configuration. Keep deployment clocks aligned. Ambiguous failures require reconciliation with the original job ID. The SQLite backup commands operate only on SQLite files. Changing the backend does not migrate existing scopes.

## Run continuously or embed in Rust

```sh
target/release/rsi worker "$RSI_DB" example-org helpdesk support-routing/v1 /absolute/path/to/adapter
```

Use `worker --once` for a scheduler that wakes the engine on demand. A worker accepts a local executable with additional arguments, writes one job to stdin and reads one receipt from stdout. The child starts with a cleared environment. Pass a comma-separated allowlist in `RSI_ADAPTER_ENV`. Names beginning with `RSI_` are reserved. Adapter stderr is discarded. The CLI defaults to a 20-second timeout per exchange. A long-running adapter can persist the job and report pending until a later lookup. Keep effect identifiers stable across retries. A host that starts an external paid action must propagate the job key to its provider.

The Rust API accepts explicit credentials so projects in one process can use different accounts without changing global environment variables. Use `runtime::execute(path, &document, actor_key, Some((host_key, reviewer_key)))` for initialization and `None` for subsequent commands. The following function drives an existing registration. Keep the worker alive between calls and invoke it on events or a timer.

```rust
use perfit_rsi::runtime::Worker;
use serde_json::Value;

fn advance(worker: &mut Worker<'_>, adapter: impl FnMut(&Value) -> Result<Value, String>)
    -> Result<Value, String>
{
    worker.step(adapter)
}
```

Construct the worker with `Worker::new(path, host_key, tenant, project, profile)`. The callback receives JSON outside the database transaction and returns a committed receipt, an explicit absence response to lookup, or an error for pending work. [Rust worker](src/runtime/worker.rs)

| Phase | Action and exit condition |
| --- | --- |
| observer | Accept signals while waiting for host baseline confirmation. Existing installations can import a writer fence instead. |
| idle | Group pending cases by tenant, project, profile, baseline, case and issue type. Wait for new evidence. |
| propose | For adapter generation, reserve one unit and request a fresh hypothesis using the current parent, failure batch and last online feedback. |
| freeze → replay | Preserve the parent, targeted cases, patch, hypothesis and falsifier. Run a frozen history panel. |
| shadow | A replay verdict of `test_further` requests fresh executions. Execution and evidence identities cannot be counted twice. |
| evidence / evaluator_fault | Record the missing fields, sample shortfall or evaluation error. Wait for an owner retry with a new input identity and fresh snapshot. |
| approval | A shadow verdict of `recommend_review` waits for a separate release credential. A rejection ends that candidate. A study unblinding receipt cannot authorize a release. |
| canary → observe | Verify actual parent, candidate and percentage. Monitor for harm throughout the window and require the full window for promotion. Apply the same protected checks, cost and primary gain gates to online pairs. |
| promote / rollback | Require the intended effective version and zero remaining canary traffic. The release approval covers promotion after a passing online check. Failure, incomplete evidence, a pause or a missed observation deadline triggers restoration. |
| awaiting_rules | Keep unmatched signals until a new rule or applicable signal arrives. |
| stopped | No further budget, consecutive non-improvement limit or owner stop. |

## Command and authority

`rsi runtime DATABASE` reads one JSON object on stdin. The Rust library exports `runtime::command`. Use a persistent local filesystem and protect the database and host ledger under the service account. A process with direct write access to either database is trusted. Generate three distinct random credentials per tenant, project and profile. Set `RSI_TOKEN` to the owner credential at initialization, with `RSI_HOST_TOKEN` and `RSI_REVIEW_TOKEN` available only during registration. Credentials must be at least 24 bytes. Later calls supply only `RSI_TOKEN` for the acting role. Keep credentials out of command bodies. Commands contribute a digest to the audit log.

All project commands repeat `tenant`, `project` and `profile`. The primary response fields are `state`, `next` and `dispatch`. Only a non-null top-level `dispatch` authorizes host work. The state includes the current reservation, latest confirmed version, pending work, active candidate, per-case audit, approval, cost and waiting reason. Use `audit` to retrieve transition summaries and `version` to retrieve an archived patch. Keep source receipts in the host ledger. Use pseudonymous case identifiers and keep the audit database restricted.

| Credential | Commands and additional fields |
| --- | --- |
| All three | `status`, `health`, `audit`, `version` with a version ID |
| Owner | `init`, `configure`, `rotate`, `prune_audit`, `extend` with parent and additional rules, `takeover` with the host manifest's `sha256`, `pause`, `resume`, `retry` with a fresh `new_input_id`, `stop` with a reason when no effect or rollout is unresolved |
| Host | `bind`, `monitor`, `signal`, `fence` with a manifest, `tick`, `receipt` with the resulting receipt, `lookup` on recovery, `absent` with a matching probe and job ID after confirmed absence |
| Release reviewer | `approve` or `deny` with `reviewer` and the exact `state.approval.binding`. The credential is bound to the registered `reviewer_id`, which defaults to `release-reviewer`. |

Registered signal names supplement `failure`, `regression` and `cost`. An identical event is idempotent. A changed event under an accepted ID conflicts, including changes to metadata. New stale signals consume neither ID. A new event for the same evidence, case, kind and version produces no extra work. The queue keeps only the five documented signal fields. Budget units count reserved proposal, replay and shadow jobs. A reservation survives an uncertain delivery. Monetary billing and the per-arm compute costs recorded by the evaluator require host measurements.

## Delivery and recovery

State, claim identities, reservations and audit events commit together. SQLite uses an immediate transaction for mutations. PostgreSQL serializes mutations for each scope. Transport is at least once. The host must enforce unique job IDs atomically with effects, or propagate that key to a provider that guarantees idempotency. An ambiguous provider result must remain pending. After `limits.lookup_seconds` (default 30) the next tick issues a lookup. Only authoritative absence can reissue the original job and key. A retry after missing evidence or an evaluator fault is a separately budgeted experiment.

The worker invokes an absolute adapter executable with one JSON request and expects a single JSON receipt. For a Python adapter, pass the absolute interpreter path and the script path as its first argument. On lookup, return a committed receipt or `{"absent":"job-id"}` when the host can prove absence. A pending job exits nonzero and the worker polls again. Rollout lookups read the actual binding.

| Message | Required contents |
| --- | --- |
| Request | Frozen tenant, project, profile, epoch, round, simulated flag, job ID, action, parent, candidate patch and version, reserved units, snapshot, rollout limits and approval where applicable |
| Every receipt | Echo tenant, project, profile, epoch, round, simulated flag, job ID and action. Return candidate `version` and `units` equal to the reservation. |
| freeze | Unique immutable `snapshot`, confirmed `active` and null `canary` |
| replay / shadow / observed | Matching `kind`, snapshot and evaluator `pairs`. Each case uses that batch snapshot ID and distinct evidence IDs for both arms. Shadow and observed pairs require a unique `execution_id`. |
| observed | Also return the actual binding, percentage, window start and end. The worker allows one lookup interval after the due time for a missing observation. |
| canary / promote / rollback | Read back `active`, `canary` and `canary_percent`. Restoration requires the parent, null challenger and zero percent. |

Production approval binds the exact candidate and parent, tenant, project, profile, epoch, simulated flag, round, rule version, shadow review and evidence digest, budget and rollout limits. The host must give every independent execution a stable identity. The engine cannot detect relabeled copies of a past run. The study registry remains available for separately preregistered confirmation.

The native worker acquires a lease before each dispatch and releases it on a successful receipt. CLI leases last for the adapter timeout plus ten seconds. Embedded workers default to 30 seconds and can call `set_lease_seconds`. Set the timer longer than any synchronous callback. A lost callback leaves the job pending until lease expiry. A takeover advances `worker_fence`. The adapter must remember the largest generation per scope atomically with the effect, reject lower generations and exclude this transport field from job payload equality. The [example ledger](scripts/runtime_host.py) shows the transaction. The low-level host API is for a single trusted dispatcher. Avoid mixing manual dispatch and worker ownership.

When rollback exceeds `rollback_seconds`, automatic ticks stop probing and `next` becomes `operator_reconciliation`. Check `health`, look up the original job and submit a verified receipt. A proven absence can reissue the same job. Never clear the database to recover a pending effect. The confirmed canary stays visible until the host reports the baseline and zero canary traffic.

## Upgrade and operate

1. Drain in-flight approvals and rollouts on the prior version, stop writers and restrict the database to the service account. On Unix the file must have mode 0600 or stricter. Use a private local directory. SQLite and its backups contain plaintext state. Use encrypted storage where required.
2. Copy a consistent backup with `rsi backup DATABASE NEW_BACKUP`. Restore into a fresh path with `rsi restore BACKUP NEW_DATABASE`. Both operations check SQLite integrity and refuse existing destinations. Keep the host effect ledger consistent with the restored scope. Reconcile any newer effects and fence generations before dispatch.
3. First runtime access migrates unversioned storage to `PRAGMA user_version=1` and enables WAL. Older event IDs lack content hashes and remain deduplication tombstones. Existing role hashes gain random salts on the next authenticated write. Earlier full audit records remain on disk until pruned. Current state retains the baseline and latest candidate, with older artifacts accessible through `version`.
4. Use `health` for SQLite quick checks, queue depth, spending, attempts, pending probes, clock regression and overdue recovery. Page through `audit` with `after` and `limit` (default 50, maximum 200). Use the returned cursor while `has_more` is true. After archival, the owner may `prune_audit` through a sequence number with `through`. The latest event and all deduplication claims survive.
5. The owner can `rotate` a `role` using `RSI_NEW_TOKEN` outside the JSON body. Supply `reviewer_id` for a new reviewer. Host and reviewer credentials accept optional Unix `expires_at` or `revoke: true`. The owner needs a persistent replacement. Use high-entropy tokens and keep identity verification, key distribution and raw evidence provenance in the host.

Set `RSI_ADAPTER_TIMEOUT` in seconds (default 20) and `RSI_POLL_MS` in milliseconds (default 1000). Errors use capped exponential backoff and jitter. Unix workers handle SIGINT and SIGTERM and kill the adapter process group on shutdown or timeout. File input, stdin documents, individual session lines and adapter output are limited to 32 MiB. The parser also limits depth to 128, arrays to 1,000,000 entries, objects to 100,000 fields and numeric tokens to 256 bytes.

CLI errors include `code` and `error`. Exit 2 indicates a request or adapter error, 3 storage failure, 4 credential or role failure, 5 a worker reporting overdue rollback and 6 a lease conflict. The CLI retains its per-command decision codes. The embedded Rust API continues to return string errors.

## Deployment boundaries

| Area | What the operator still owns |
| --- | --- |
| Evidence | Operate an independent signer, retain source logs, verify collection completeness and enforce independent sampling. |
| Measurement | Opt into the required tail and group limits and validate the sampling plan. For stochastic judges, freeze the scoring protocol and validate repeatability before using exact search. |
| Operations | Choose single-machine SQLite or provision a replicated PostgreSQL service. The current state is still a JSON document. History and claims require storage planning. Use a supervisor, backup drills, external monitoring and host-side cancellation or expiry. |
| Isolation | Credentials identify roles within one scope. Database administrators and executable adapters remain trusted. A process group and a clean environment do not isolate arbitrary code. |
| Testing | Run `python3 scripts/check_target.py` on the actual deployment machine. Repeat the drills below with deployment-specific traffic and a native OS runner. |

## Verification and fault injection

Build the release binary from the repository root. The commands below run against disposable projects only. The failover exercise requires a non-root account with PostgreSQL server tools available in `PATH`. It creates two private socket-only instances, enables synchronous replication, races eight processes for one paid job, stops the primary and promotes the replica. It then verifies that lookup returns the original pending job and that the reservation count is one.

```sh
python3 scripts/check_target.py
cargo build --locked --release --features postgres-store
python3 scripts/postgres_failover.py "$PWD/target/release/rsi"
python3 scripts/runtime_soak.py "$PWD/target/release/rsi" --seconds 3600 --clients 4
```

To exercise actual network clients, run `python3 scripts/postgres_cluster.py /path/to/linux/rsi` on a Docker host with OpenSSL and a local `postgres:16` image. Build the binary for the container's Linux architecture with `postgres-store`. The script creates an internal network, two database nodes and two client containers. It uses short-lived test keys, TLS and synchronous physical replication. No host ports are published. After an immediate primary shutdown and explicit standby promotion, one worker loses a lookup response. A competing worker must see a lease conflict, then recover the same job with a higher fence after expiry. The script stops the test containers on exit.

The soak periodically redelivers a signal. It compares the count of committed event identities to unique submissions and checks database integrity. Report the elapsed time and workload alongside the result. The sampled latencies cover two CLI calls, including process startup.

Run [the disk exhaustion test](scripts/disk_full.py) only in a disposable Linux container with a private empty `/dev/shm`, such as `--shm-size=8m`. With no other writers, run `RSI_DISPOSABLE_SHM=yes python3 scripts/disk_full.py /absolute/path/to/rsi`. The test fills that temporary filesystem after freeze, checks that the failed paid dispatch emitted no job and left state unchanged, frees the space and verifies exactly one reservation on retry. Never point this drill at production storage.

For a native Windows x64 run, use a Developer PowerShell with Python and Rust installed. Run `.\scripts\check_windows.ps1`. The script enforces a native Windows host toolchain, runs acceptance, exercises two rollout paths and prints the binary hash. A GNU cross-build or Wine execution provides separate compatibility evidence.

## 0.13.0 validation results

These checks used synthetic workloads on one Apple Silicon host. The same Rust files, Rust test files and lockfile were used for all three targets. The Windows run used the default SQLite feature set. The database drills exercised the optional PostgreSQL build separately.

| Environment or drill | Observed result | Boundary |
| --- | --- | --- |
| macOS ARM64, Rust 1.91.1, Python 3.14.3 | 63 Rust tests including the doc test, 62 Python tests, 28/28 self-checks and 102/102 reference cases passed. The optional timing test passed separately in release mode. | The timing study has no speed threshold. |
| Ubuntu 24.04.5 x86-64, Rust 1.101.0, Python 3.12.3 | Locked release build, 63 Rust tests, 62 Python tests, 28/28 self-checks and 102/102 reference cases passed. One timing study was ignored. | QEMU on ARM64. Functional recheck of the original software stack. No native x86 timing comparison. |
| Windows x64 GNU, Rust 1.101.0 | 62 Rust tests, 28/28 self-checks, registration, binding and SQLite health passed. | Cross-compiled and executed under Wine 9 on QEMU. Used `QEMU_RESERVED_VA=0x800000000000` and serial test execution after Wine hit an address-space assertion. The batch test binary was built separately. No native Windows, Python or doc-test result. |
| PostgreSQL 15, two local instances | Eight processes contended for one paid replay. One reservation survived explicit standby promotion. | Private Unix sockets on one Linux host. |
| PostgreSQL 16, four networked containers | Eight competing requests produced one paid dispatch. The standby recovered the same job after immediate primary shutdown. The second Rust worker was blocked before expiry, then acquired fence 2 after fence 1 with no extra reservation. | TLS and synchronous replication on one Docker host. No physical host loss, network partition or automatic leader election tested. |
| Signed capture | OpenSSL-generated signatures were accepted. A changed body, changed raw bytes and substituted countersignature were each rejected. | Two disposable keys. Upstream truth and organizational independence require operational controls. |
| Disk exhaustion | SQLite returned a storage error without dispatch or state change. One retry reserved one unit. Integrity was OK. | Private Linux tmpfs at 8 MiB on ARM64 and 64 MiB on emulated x86-64. |
| One-hour SQLite soak | Two clients sent 1,011,987 unique events and 31,625 duplicate deliveries in 3,600.01 s. The database recorded exactly 1,011,987 event identities, passed the integrity check and occupied 1,092,857,856 bytes. | macOS release CLI, one shared scope. Sampled original-plus-duplicate delivery took 12.50 ms at the median and 26.40 ms at p99, including both process launches. |
| Concurrent delivery | In 600.01 s, four clients delivered 117,375 unique events and 3,670 duplicates. The database retained exactly 117,375 event identities. Integrity was OK. | Release CLI on macOS with concurrent builds. The drill measured local durability and deduplication. |

Reproduce the one-hour workload with `python3 scripts/runtime_soak.py "$PWD/target/release/rsi" --seconds 3600 --clients 2`. Each client reuses its own case ID with fresh event and evidence IDs. The run exercises deduplication and sustained transactional writes. It does not measure a growing backlog of unique cases, multi-day retention, model throughput or production latency.

The original support example on Ubuntu completed with four paid jobs, eight improvements, 32 both-correct pairs and zero regressions on its second canary. The dropped-receipt drill restored A, retained two paid jobs and opened round two. The adaptive example generated two different proposals and reserved six units. These results describe simulated behavior only.

## Optional adapters and 0.10 compatibility

Scopes created in 0.10 retain their original tenant/profile keys and the fence and takeover commands. Continue to omit `project` for those scopes. Existing jobs keep their original IDs. The [preset file](examples/runtime-presets.json) supplies candidate rules for these profiles. The migration fields below apply only to the existing host bridge.

The two bounded BI variants affect only “Test with a customer” decisions with open questions. The first stops further research on a repeated question without new sources. The stricter variant stops whenever there are no new sources. The CTO generator caps recovery at two attempts or one, with new evidence required. A cost signal selects the stricter variant first. After a confirmed rollback the next proposal references the failed version, online verdict and regressed cases. These are hypotheses subject to a new replay, shadow and approval.

The simulated recovery exercise runs `python3 scripts/runtime_demo.py "$PWD/target/release/rsi"`. It duplicates delivery, loses a rollback receipt and restarts both processes. A host lookup must confirm restoration before the next generation starts.

Run these from PERFITRSI with paths to the host checkouts. Use the BI API Python environment for BI. Reading the CTO example TOML requires Python 3.11+.

```sh
python3 scripts/runtime_demo.py "$PWD/target/release/rsi" --bi ../BI-factory-loop
python3 scripts/runtime_demo.py "$PWD/target/release/rsi" --cto ../CTOLoopRust
```

BI revision `4df047e` exposes the handoff experiment in `app.handoff_replay`. The adapter compares the bounded rule against the host's own decisions on eleven published synthetic holdout cases. Seven were correct for both, one failed for both, two improved and one regressed. Costs, contracts and policy checks stay missing. The resulting state is `evidence` with A active. The CTO adapter applies the bounded change to the checkout's workflow configuration and runs synthetic repair outcomes through the same state machine. [Domain adapters](scripts/runtime_adapters.py)

The opt-in [BI host bridge](scripts/runtime_bi.py) uses a separate local SQLite binding and immutable effect ledger. To integrate on a single host, use one shared database for all instances of the bridge. Route BI's project advice reads through `HandoffHost.advise(project, execution, original, research)` with the original `next_action` and newest-first reports. It returns advice and the selected version. Give each decision a stable execution ID and label it independently via `label` with actual checks and costs. Canary membership uses a deterministic tenant and project hash. An expired canary falls back to the champion on reads even while the scheduler is offline.

1. Observe real signals with A active. Guard each legacy handoff scan, dispatch and promotion commit with `legacy_write(operation)`. Drain or reconcile external jobs and retain their original effect identities.
2. In `transfer`, provide tenant, profile, unique epoch, `simulated: false`, `active: "A"`, positive `observed_events`, `legacy_scan`, `legacy_dispatch` and `legacy_promotion` all false, `unsettled_jobs: 0`, the `versions` mapping including A, consumed `nox_ids` and an `inflight` array. Each remaining round has a unique `round_id`, parent A, `settled: true` and its unprocessed signal. This imports pending hypotheses after draining old effects. C and D are historical artifacts only. Send the returned manifest to `fence`, then have the owner confirm its digest with `takeover`.
3. Register a frozen panel using `stage_history(candidate_version, panel_id, history)`. Each row supplies project, execution, original advice, research and a label array containing the independent reference and both arms' measured checks. The bridge records shadow predictions before labeling and waits for at least 30 fully labeled projects. During the canary, it captures paired advice on exposed projects and scores both against the independent reference. This measures advice quality, not causal revenue uplift.
4. Run the worker with the host credential, `BI_HANDOFF_DB` and `BI_WORKSPACE` configured. Use a service supervisor to restart it. The optional `--once` processes one step.

```sh
python3 scripts/runtime_worker.py "$PWD/target/release/rsi" "$RSI_DB" "$BI_WORKSPACE" bi-handoff/v1 "$PWD/scripts/runtime_bi.py"
```

The local bridge test exercises serving, capture, independent labels, fencing and rollback on a temporary database. Actual BI deployment requires installing those hooks in the serving and legacy worker processes. The existing BI checkout has no separate legacy strategy type for this handoff. Other BI strategy types must keep their own bindings. A multi-machine deployment needs the fencing check and binding update in the host's shared transactional store. The checkout contains no production tenant transfer or live CTO issue runs.

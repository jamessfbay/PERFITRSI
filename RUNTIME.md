# PERFITRSI Runtime 0.12.0

The Rust runtime owns a durable round for each tenant, project and versioned strategy profile. It selects a bounded change, requests work, runs the existing paired evaluator, waits for release approval, and reconciles host state. The host owns real observations, effect identities and the binding used by the business application. A timer can restart at any point.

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
| `metrics` | One Boolean primary metric and a map of nonnegative numeric protected metrics with direction `lower` or `higher`. The existing evaluator validates and fingerprints the profile. Register a new profile version for a metric change. |
| `rules` | Ordered array of signal kinds in `on`, a nonempty JSON `patch`, a measurable `goal` and a `falsifier`. The host interprets and validates its own patch vocabulary. |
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

A fixed shadow or observed panel also has to pass a one-sided paired sign test against equal fix and regression probabilities. Only discordant pairs enter the test. With one fix and no regressions, the p-value is 0.5. The test checks the direction of the effect. The separate observed gain requirement does not establish a confidence bound on its magnitude. Under independent, fresh, fixed panels, shadow attempt `i` spends `alpha / (i × (i + 1))`. Attempts start at one and persist across retries and reconfiguration. Final online confirmation must independently pass at the same level. Standalone CLI invocations have no shared attempt ledger. Select the sample size and independent units in advance. Reusing outcomes, selecting cases after seeing results or repeatedly inspecting an unfinished panel invalidates the interpretation.

Use `rsi power 5 0.8 0.05` to plan a fixed sign test. With five discordant pairs and a true fix share of 0.8, all five must favor the candidate. Conditional power is 0.32768. The calculation excludes concordant pairs, missing data and the other admission checks.

A normal queue accepts 1,024 pending case groups and takes 32 per round by default. Backpressure returns an error and rolls back both ID claims. Confirmed rollback feedback can exceed the normal queue limit. An optional `quota` reserves all three per-job maxima before replay or shadow. The host must enforce `resource_cap` and report actual `usage` in the same units, including the exact number of pairs. Define one currency per project for millionths (`micros`). Uncertain delivery holds the full reservation. A valid receipt releases the unused portion once. The demo adapter uses the default job-only budget.

Use `configure` with `restart: true` and sufficient `budget` and `max_stalled` to reopen a stopped scope for fresh feedback. This preserves attempts, spent resources and evidence identities. Existing approvals are cleared. A new metric definition requires a new profile version.

## Canary safety

During `observe`, send `monitor` with the scope, a unique `look_id`, `epoch`, `baseline`, candidate `version`, `snapshot`, `canary_percent`, `window_start` equal to `due - window_seconds`, and cumulative observed `pairs`. Each update appends new observations in order. The final `observed` receipt must include the entire unchanged prefix, followed by any additional pairs. Each execution and arm identity is claimed once. The host pushes these updates separately from the worker. See the [executable fault scenarios](tests/test_runtime_safety.py).

* Contract or policy failures and missing required observations stop the canary immediately. After `harm_min_pairs` (default 10), a protected metric breach or a one-sided regression sign test at `0.05 / (look × (look + 1))` also requests rollback. Protected metric thresholds are operational stops. The statistical spending rule applies to the sign test at prescheduled looks only.
* With `require_allocation`, supply `"allocation":{"canary":50,"control":950}` on each look and the final observation. Counts must be cumulative across all assignments. A two-sided Hoeffding alarm compares the observed split with the requested share using `0.01 / (look × (look + 1))`. Counts alone cannot establish randomization, balance within subgroups or completeness.
* Windows over 60 seconds default to a 60-second heartbeat. A shorter interval can be configured. Short windows allow optional updates by default. The next tick requests rollback if a required update is overdue, the wall clock moves behind the last persisted transition, or observations time out. Keep a worker running and install a host-side expiry for outages. No intermediate look can promote.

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

Registered signal names supplement `failure`, `regression` and `cost`. An identical event is idempotent. A changed event under an accepted ID conflicts, including changes to metadata. New stale signals consume neither ID. A new event for the same evidence, case, kind and version produces no extra work. The queue keeps only the five documented signal fields. Budget units count reserved replay and shadow jobs. A reservation survives an uncertain delivery. Monetary billing and the per-arm compute costs recorded by the evaluator require host measurements.

## Delivery and recovery

SQLite commits the state, claim identities, reservation and audit together under an immediate transaction. Transport is at least once. The host must enforce unique job IDs atomically with effects, or propagate that key to a provider that guarantees idempotency. An ambiguous provider result must remain pending. After `limits.lookup_seconds` (default 30) the next tick issues a lookup. Only authoritative absence can reissue the original job and key. A retry after missing evidence or an evaluator fault is a separately budgeted experiment.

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
| Evidence | Store the original logs, verify provenance and enforce independent sampling. A trusted host can relabel a run, omit a subgroup or misstate a bill. The protocol has no independently signed log feed. |
| Measurement | Primary outcomes are binary. Protected checks use aggregate means. Measure tail latency and subgroup harm separately. For stochastic judges, freeze the scoring protocol and validate repeatability before using exact search. |
| Operations | This release uses a single local SQLite writer. The current state is still a JSON document. History and claims require storage planning. Use a supervisor, backup drills, external monitoring and host-side cancellation or expiry. |
| Isolation | Credentials identify roles within one scope. Database administrators and executable adapters remain trusted. A process group and a clean environment do not isolate arbitrary code. |
| Testing | Run `python3 scripts/check_target.py` on the actual deployment machine. Deterministic parser comparisons and short failure drills leave long-running load, disk exhaustion and Windows process supervision unverified. |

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

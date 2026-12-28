# PERFITRSI Runtime 0.10.0

The Rust runtime owns a durable round for each tenant and versioned strategy profile. It selects a bounded change, requests work, runs the existing paired evaluator, waits for release approval, and reconciles host state. The host owns real observations, effect identities and the binding used by the business application. A timer can restart at any point.

## Run the recovery exercise

Use stable Rust with a C compiler for bundled SQLite, and Python 3.10+ for the example host. These commands use temporary, isolated databases.

```sh
cargo build --release --locked
python3 scripts/runtime_demo.py "$PWD/target/release/rsi"
python3 scripts/runtime_demo.py "$PWD/target/release/rsi" --profile ctoloop-repair/v1 --success
python3 scripts/check_target.py
```

The default exercise runs a fresh CLI process for each transition. It submits the same paid request twice and delivers its receipt twice. Replay and shadow each consume one unit. An independent simulated reviewer accepts a 5% canary. After a one-second test window the candidate regresses. The host commits rollback and discards the response. A new host connection reads the actual version on lookup. Only the confirmed restoration to A clears the rollback. The simulation requires two paid jobs in total and a changed second hypothesis. All data and approval credentials in this exercise are simulated. [Exercise](scripts/runtime_demo.py) · [Integration tests](tests/test_runtime.py)

| Phase | Action and exit condition |
| --- | --- |
| observer | Record failure, regression and cost signals. Import the host fence and require explicit owner acceptance. |
| idle | Group pending cases by tenant, profile, baseline, case and issue type. Wait for new evidence. |
| freeze → replay | Preserve the parent, targeted cases, patch, hypothesis and falsifier. Run a frozen history panel. |
| shadow | A replay verdict of `test_further` requests fresh executions. Execution and evidence identities cannot be counted twice. |
| evidence / evaluator_fault | Record the missing fields, sample shortfall or evaluation error. Wait for an owner retry with a new input identity and fresh snapshot. |
| approval | A shadow verdict of `recommend_review` waits for a separate release credential. A rejection ends that candidate. A study unblinding receipt cannot authorize a release. |
| canary → observe | Verify actual parent, candidate and percentage. Wait for the full registered window. Apply the same protected checks, cost and primary gain gates to online pairs. |
| promote / rollback | Require the intended effective version and zero remaining canary traffic. The release approval covers promotion after a passing online check. Failure, incomplete evidence, a pause or a missed observation deadline triggers restoration. |
| stopped | No further budget, no untried bounded rule, consecutive non-improvement limit or owner stop. |

The two bounded BI variants affect only “Test with a customer” decisions with open questions. The first stops further research on a repeated question without new sources. The stricter variant stops whenever there are no new sources. The CTO generator caps recovery at two attempts or one, with new evidence required. A cost signal selects the stricter variant first. After a confirmed rollback the next proposal references the failed version, online verdict and regressed cases. These are hypotheses subject to a new replay, shadow and approval.

## Command and authority

`rsi runtime DATABASE` reads one JSON object on stdin. The Rust library exports `runtime::command`. Use a persistent local filesystem and protect the database and host ledger under the service account. A process with direct write access to either database is trusted. Generate three distinct random credentials per tenant and profile. Set `RSI_TOKEN` to the owner credential at initialization, with `RSI_HOST_TOKEN` and `RSI_REVIEW_TOKEN` available only during registration. Credentials must be at least 24 bytes. Later calls supply only `RSI_TOKEN` for the acting role. Keep credentials out of command bodies, which are audited.

```json
{"op":"init","tenant":"workspace-1","profile":"bi-handoff/v1","owner":"team-lead","simulated":true,"budget":6,"max_stalled":2,"canary_percent":5,"window_seconds":60}
```

All commands repeat `tenant` and `profile`. The primary response fields are `state`, `next` and `dispatch`. Only a non-null top-level `dispatch` authorizes host work. The state includes the current reservation, latest confirmed version, pending work, active candidate, per-case audit, approval, cost and waiting reason. Use `audit` to retrieve prior rounds and receipts. Use pseudonymous case identifiers and keep the audit database restricted.

| Credential | Commands and additional fields |
| --- | --- |
| All three | `status`, `audit` |
| Owner | `init`, `takeover` with the host manifest's `sha256`, `pause`, `resume`, `retry` with a fresh `new_input_id`, `stop` with a reason when no effect or rollout is unresolved |
| Host | `signal` with the object below, `fence` with a manifest, `tick`, `receipt` with the resulting receipt, `lookup` on recovery, `absent` with a matching probe and job ID after confirmed absence |
| Release reviewer | `approve` or `deny` with `reviewer` and the exact `state.approval.binding`. The caller authenticates the named reviewer in its own identity system. |

```json
{"op":"signal","tenant":"workspace-1","profile":"bi-handoff/v1","signal":{"event_id":"nox-312","evidence_id":"decision-20","case_id":"project-22","kind":"failure","version":"A"}}
```

The other signal kinds are `regression` and `cost`. The runtime de-duplicates NOX event IDs and immutable evidence IDs. A stale version cannot open a new round. Budget units count reserved replay and shadow jobs. A reservation survives an uncertain delivery. Monetary billing and the per-arm compute costs recorded by the evaluator require host measurements.

## Delivery and recovery

SQLite commits the state, claim identities, reservation and audit together under an immediate transaction. Transport is at least once. The host must enforce unique job IDs atomically with effects, or propagate that key to a provider that guarantees idempotency. An ambiguous provider result must remain pending. After 30 seconds the next tick issues a lookup. Only authoritative absence can reissue the original job and key. A retry after missing evidence or an evaluator fault is a separately budgeted experiment.

The worker invokes an absolute adapter executable with one JSON request and expects a single JSON receipt. A Python adapter runs with the worker's interpreter. The adapter receives no runtime role credentials. On lookup, return a committed receipt or `{"absent":"job-id"}` when the host can prove absence. A pending job exits nonzero and the worker polls again. Rollout lookups read the actual binding.

| Message | Required contents |
| --- | --- |
| Request | Frozen tenant, profile, epoch, round, simulated flag, job ID, action, parent, candidate patch and version, reserved units, snapshot, rollout limits and approval where applicable |
| Every receipt | Echo tenant, profile, epoch, round, simulated flag, job ID and action. Return candidate `version` and `units` equal to the reservation. |
| freeze | Unique immutable `snapshot`, confirmed `active` and null `canary` |
| replay / shadow / observed | Matching `kind`, snapshot and evaluator `pairs`. Each case uses that batch snapshot ID and distinct evidence IDs for both arms. Shadow and observed pairs require a unique `execution_id`. |
| observed | Also return the actual binding, percentage, window start and end. The worker allows 30 seconds after the due time for a missing observation. |
| canary / promote / rollback | Read back `active`, `canary` and `canary_percent`. Restoration requires the parent, null challenger and zero percent. |

Production approval binds the exact candidate and parent, tenant, profile, epoch, simulated flag, round, rule version, shadow review and evidence digest, budget and rollout limits. The host must give every independent execution a stable identity. The engine cannot detect relabeled copies of a past run. The study registry remains available for separately preregistered confirmation.

## BI handoff and CTOLoopRust adapters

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

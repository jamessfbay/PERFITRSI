# PERFITRSI

**PERFITRSI is a standalone Rust runtime for recursive self-improvement (RSI).** It turns project feedback into controlled experiments, tracks which cases a change fixes or breaks, and verifies which strategy the host actually runs after a release or rollback.

[Run the demo](#quick-start) · [Connect a project](#connect-a-project) · [Runtime API](RUNTIME.md) · [CLI reference](#choosing-an-interface) · [Benchmarks](#comparison-with-other-projects)

![Projects send signals to PERFITRSI. The Rust runtime evaluates candidates and requests approval. The host executes jobs and reports the active version. SQLite preserves state for each project.](docs/images/runtime-architecture.svg)

Each project defines its own baseline, success metric, protected metrics and permitted changes. You can run one **Rust worker** per project profile or embed **`runtime::Worker`** in an application. Projects sharing a SQLite or PostgreSQL database have separate credentials, job IDs, evidence, budgets and approval records.

For fully observed, paired outcomes, see [the optional Python shadow learning adapter](docs/heuristic-learning.md).

## Quick start

Build **0.15.0** from the repository root with Rust 1.89 or later, Cargo and a C compiler for bundled SQLite. The example uses Python 3.10+ for the ticket router and test harness. The first build needs access to the locked dependencies or a populated Cargo cache.

```sh
cargo build --release --locked
target/release/rsi self-test
python3 examples/support_runtime.py "$PWD/target/release/rsi"
```

### Two rounds of ticket routing

A support team wants to route refund requests to billing while keeping technical questions in support. The example registers two candidate rules and runs the complete lifecycle in temporary databases. Each step starts a fresh Rust worker process.

![On 40 simulated tickets per round, the baseline gets 32 right. The broad rule gets 16 right and rolls back. The narrower rule gets 40 right and is promoted.](docs/images/support-canary.svg)

1. **Roll back.** The first rule sends “refund” or “charge” to billing. It passes replay and shadow evaluation. The canary includes “device will not charge,” a request absent from both earlier tests. The rule fixes eight tickets and misroutes 24 previously correct ones. The runtime waits for the host to confirm restoration of the original router.
2. **Promote.** The rollback triggers a second experiment. The next rule keeps “refund” and narrows “charge” to “invoice charge.” It fixes eight tickets without breaking any of the other 32. The host confirms the new version is active and the canary is closed.

The demo uses synthetic tickets and a simulated reviewer. Its four budget units cover one replay and one shadow job per round. The returned JSON includes `phases`, `paid_jobs`, `active` and `online_counts`. [Registration file](examples/support-runtime.json) · [Runnable adapter and client](examples/support_runtime.py)

## What's new in 0.15

* **Route without historical grades.** On 300 [BIG-Bench Hard](https://github.com/suzgunmirac/BIG-Bench-Hard) tasks, a frozen Rust router handled 240 structured inputs locally and deferred 60 to Ministral 3B. Total model tokens fell **78.21%** with zero observed correct-to-wrong changes. The balanced subset saved 64.17%. Another 100 newly generated structured cases all passed locally. Free-form tasks retained the original model cost and all 25 errors. [Results and limitations](INPUT_ROUTING.md) · [Frozen protocol](BLIND_PROTOCOL.md) · [Case-level data](BLIND_RESULTS.json)
* **Test a cost target against every task.** With existing GPT-6.2 Astra grades, a conditional route cost $2,396.45 versus $4,857.30 for direct GPT-6.3 Astra on 50 archived tasks. That exploratory **50.66%** saving held with three score gains and zero losses. The rule was chosen after inspecting the results. Buying the prior grades raises the total to $6,642.43. Switching to Sol grades lost nine tasks. [Evidence, sensitivity and limitations](COST_CONTROL.md) · [OpenRSI Foundation, CC BY 4.0](https://github.com/OpenRSI-Foundation/openrsi-physics#license)
* **Keep the runtime open.** `runtime-session` reuses a SQLite connection. `signals` accepts up to 256 feedback events in one transaction. In a four-client, 30-second local test, individual writes reached 4,215 unique events/s versus 406 with the 0.14 CLI. `cascade-session` reduced median planning latency from 5.60 to 0.43 ms. [Measurements and reproduction](RUNTIME_PERFORMANCE.md)
* **Protect both score and level.** Choose a model path from a frozen task segment, then use the first verified result to decide on further review. Selective L4 review raised the archived 50-task mean from 54.5127 to 54.6077, with three gains and zero losses at 8.24% higher cost. This exploratory result needs fresh confirmation. [OpenRSI Foundation data, CC BY 4.0](https://github.com/OpenRSI-Foundation/openrsi-physics#license)
* **Require repeated evidence.** The built-in generator can require a minimum number of distinct supporting cases. Set `max_case_loss_ppm` in the measurement policy to veto individual losses that averages can hide. [Configuration and restart behavior](RUNTIME.md#sessions-and-batched-feedback)

## Milestone routing in 0.14

`rsi cascade` requests a more expensive attempt only when the current checker result misses a required level or point floor. `review-gate` and the runtime can also protect milestones that an existing strategy already achieves. Both features are opt-in.

```sh
target/release/rsi cascade examples/cascade.json
python3 scripts/replay_openphysics.py "$PWD/target/release/rsi" --fetch --check
```

We reproduced the 27 Full and 27 Lite means from 1,550 [OpenRSI Physics](https://openrsi.foundation/openrsi-physics/) runs. On 50 tasks, the following policies reused one archived run per requested stage. The direct path used GPT-6.3 Astra. The two-stage path tried DeepSeek V4.1 Flash (1214) first. The three-stage path also tried Gemini 4 Carbon before Astra.

| Policy | Runs | L3+ | L4 | Mean points | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct | 50 | 41 | 21 | 54.51 | $4,857.30 |
| Stop at L3, three stages | 99 | 41 | 13 | 44.09 | $2,789.65 |
| Stop at L4, two stages | 95 | 41 | 21 | 54.01 | $4,655.98 |

The L3 policy cut estimated cost by 42.57% and lost eight L4 results. Set `policy.measurement.preserve_level` to 4 to veto such losses. The L4 policy still lost points on three tasks. Neither policy demonstrated higher accuracy. These exploratory replays use different compute budgets and provide no official PERFITRSI leaderboard score. [Methods and all comparisons](OPENPHYSICS.md) · [Derived results](OPENPHYSICS_REPLAY.json) · [OpenRSI Foundation data, CC BY 4.0](https://github.com/OpenRSI-Foundation/openrsi-physics#license)

## Runtime capabilities

| Capability | How to use it |
| --- | --- |
| Distributed scheduling | Build with `--features postgres-store`. Workers on separate machines coordinate through a writable PostgreSQL endpoint, database time and per-scope transaction locks. [Failover protocol](RUNTIME.md#shared-postgresql-storage) |
| Verified receipts | Pin two Ed25519 verification keys. The source signs the raw record, the adapter countersigns it and the engine checks it against the submitted result. New live named projects require both keys. [Wire format](RUNTIME.md#signed-captures) · [OpenSSL example](examples/signed_capture.py) |
| Noisy and continuous outcomes | Set a repeat count, judge version, latency metric and required groups. The gate averages repeated scores within each case, checks p95 and p99 and blocks under-sampled or harmed groups. [Measurement policy](RUNTIME.md#continuous-and-repeated-measurements) |
| Autonomous proposals | Start without a rule list. Learn a conditional override from labeled failures or connect an open-ended proposal adapter. Both enter replay, shadow and approval through the same state machine. [Generator contracts](RUNTIME.md#generating-new-candidates) |
| Reproducibility | [Run the failover, load and disk drills](RUNTIME.md#verification-and-fault-injection). The project ships under the [MIT License](LICENSE). |

In a one-hour SQLite test, two clients submitted **1,011,987 unique events** and **31,625 repeat deliveries** to one scope. The database retained exactly 1,011,987 event identities and passed its integrity check. In a separate four-container PostgreSQL exercise, eight concurrent requests produced one paid dispatch. The same job and reservation survived an immediate primary shutdown and manual standby promotion.

[Read the 0.13.0 validation results](RUNTIME.md#0130-validation-results) for platform details, failover, duplicate delivery and full-disk recovery. The Ubuntu x86-64 run used QEMU. The Windows x64 tests ran under Wine. Native Windows acceptance and physical multi-host failure testing remain open.

### Run a feedback-driven generator

```sh
python3 examples/autonomous_runtime.py "$PWD/target/release/rsi"
```

The [example adapter](examples/autonomous_runtime.py) starts with two misrouted tickets and no predefined candidate list. It proposes the common word `charge`. The first simulated canary exposes errors on device charging questions. After confirmed rollback, the generator removes phrases that matched those mistakes and proposes `account` and `invoice`. A fresh online panel records 48 improvements, 32 ties and zero losses on 80 synthetic tickets. Three scores per case still count as one case. The six reserved jobs cover two proposals, two replays and two shadow runs. The test harness supplies an independent simulated approval for each rollout.

## Operational safeguards

| Risk | Runtime behavior | Check |
| --- | --- | --- |
| A noisy win reaches review | Moving from 20 to 21 successes on 30 pairs with one fix and zero regressions gives a one-sided p-value of 0.5. Both `review` and `review-gate` return `insufficient_evidence`. The runtime also reduces the significance level on later shadow attempts. | [Gate tests](tests/quality_gate.rs) |
| A harmful canary runs for the entire window | The host can stream cumulative safety panels. A contract violation stops the rollout on the first observation. A long window requires heartbeats. Promotion still requires the final panel and deployment readback. | [Safety tests](tests/test_runtime_safety.py) |
| A duplicate signal changes meaning | Reusing a current event ID with different content raises a conflict. New stale events leave both identifiers available for corrected delivery. | [Signal handling](src/runtime/cycle.rs) |
| Two workers race to deliver a paid job | An expiring database lease covers adapter execution. Takeover advances a host-visible fence and reconciles the original job key. The adapter must enforce both the fence and job idempotency. | [Lease takeover test](tests/runtime.rs) |
| The rollback receipt disappears | After the recovery deadline the scope requests operator reconciliation. Only a verified host binding completes restoration. | [Recovery protocol](RUNTIME.md#delivery-and-recovery) |

**Upgrading an existing installation** requires a private database, a backup and a review of the adapter contract. Read the [upgrade guide](RUNTIME.md#upgrade-and-operate) before starting a worker. Use SQLite on a single machine or the PostgreSQL backend with a shared effect ledger across machines. A host remains responsible for the origin of its evidence and for the real effects of each job.

## Connect a project

| What your project supplies | What the runtime does |
| --- | --- |
| A tenant, project name, versioned profile and current strategy | Keeps each project's state and audit history separate. The host confirms the baseline before work begins. |
| A Boolean or bounded continuous primary metric and numerical guardrails | Compares baseline and candidate on paired cases, checks cost and protected metrics, and reports fixes and regressions. |
| Feedback events and ordered candidate rules | Ranks untried patches by the oldest matching signal, past outcomes for related changes, coverage and patch size. If no rule matches, it keeps the evidence and waits. An owner can add hypotheses from an external generator with `extend`. |
| An adapter that executes jobs and returns receipts | Reserves budget before dispatch, reconciles pending jobs on restart and checks the effective version after a rollout. |
| An independent release reviewer | Binds approval to the candidate, evidence, evaluation rules, budget and canary limits. |

**Run a worker.** Register the project with `init`, confirm its baseline with `bind` and submit feedback with `signal`. Then start the scheduler with the host credential in `RSI_TOKEN`. The adapter can be any executable that reads a JSON job from stdin and writes a JSON receipt to stdout. [Registration and credential setup](RUNTIME.md#register-a-project) · [Delivery and recovery](RUNTIME.md#delivery-and-recovery)

```sh
target/release/rsi worker "$RSI_DB" "$TENANT" "$PROJECT" "$PROFILE" "$ADAPTER_PATH"
```

**Embed in Rust.** Call `Worker::new(database, host_token, tenant, project, profile)` once, then call `step` on a timer or when feedback arrives. The adapter runs outside the database transaction. Use `runtime::execute` for registration, signals and release decisions. [Rust API](RUNTIME.md#run-continuously-or-embed-in-rust)

```rust
use perfit_rsi::runtime::Worker;
use serde_json::Value;

fn drive_once(
    worker: &mut Worker<'_>,
    adapter: impl FnMut(&Value) -> Result<Value, String>,
) -> Result<Value, String> {
    worker.step(adapter)
}
```

### Recovery and release controls

A host must honor the same job ID across retries, including at any paid provider. After a timeout, the runtime asks the host about the original job. It reissues that job only after the host confirms absence. If a rollback receipt is lost, the runtime waits for the host to report the restored version and zero canary traffic.

The recovery exercise delivers one paid request twice, drops a rollback receipt and reopens the host ledger. It verifies that two evaluation jobs were charged and a new candidate was generated after restoration. The integration tests also cover concurrent workers, project isolation and stale approvals. [Recovery exercise](scripts/runtime_demo.py) · [Runtime tests](tests/test_runtime.py)

```sh
python3 scripts/runtime_demo.py "$PWD/target/release/rsi"
```

The same runtime supports business research handoffs and bounded code repair through optional adapters. The business example replays archived decisions. The repair example checks a workflow configuration and uses simulated outcomes. [Adapter examples and scope](RUNTIME.md#optional-adapters-and-010-compatibility)

## Project goals

- **Preserve decision accuracy while reducing evaluation work.** On a fixed binary score table, stop as soon as every possible completion of the unread scores gives the same decision. If the budget runs out first, return `budget_exhausted`.
- **Expose regressions.** Report cases that both strategies passed, both failed, only the candidate passed, and only the baseline passed. Two candidates with the same net gain can break very different sets of cases.
- **Check whether improvements transfer.** Select on development cases and confirm the winner against a preregistered, disjoint set. Keep costs, mandatory checks, protected metrics, and evidence provenance visible to reviewers.
- **Make the evaluator reusable.** Hosts define metrics and execute the requested tasks and policy changes. The runtime records decisions and reconciles effects. The evaluator runs offline without a model-service dependency.

## Offline evaluator

For an existing score table or paired experiment, run the evaluator directly after the build above.

```sh
target/release/rsi sweep examples/sweep.json
target/release/rsi review --profiles examples/generic-profiles.json examples/generic.json
```

The sweep returns `"winners":[[1,0,-1]]`. In the example's candidate order, the first pair of thresholds selects **b**, the second selects **a**, and the third admits nobody. The review example reports one corrected routing decision and `insufficient_evidence`: one ticket is useful for checking the integration, but cannot establish a reliable gain. [Sweep input](examples/sweep.json)

Use `cargo install --path . --locked` to install the CLI. Once built, the native executable runs without Cargo or Python. The source-tree shortcut `./rsi` invokes Cargo. The Python 0.2 reference package supplies another executable named `rsi`. Production jobs should pass the absolute path to the compiled executable. The 0.15.0 host tools check that it reports exactly `rsi 0.15.0` before using it.

### Evaluating an existing policy offline

1. **Start in shadow mode.** Use `review-gate` with the host's metric profile and paired logs. It audits every case and exits nonzero on insufficient evidence, rejection or replay-only success. A passing result sends the candidate to a human reviewer. Ensemble predictions are an optional candidate. The four-model history replay produced 5 fixes and 29 regressions and was blocked.
2. **Check the actual scorer before batching.** Freeze candidate priority, task order, context and batch size. Run the preflight against the host adapter on a representative panel. It compares repeated scores under different orders and batch widths, then compares the scalar and batched native decisions with a full-table reference.
3. **Reserve the confirmation set before promotion.** The study registry persists the frozen roster and selection, checks for overlap across studies and records approval to unblind. The first scored confirmation is final. A new strategy needs fresh confirmation units.

The adoption guide includes runnable examples, CI exit codes, a deployment-machine test and instructions for reproducing the archived comparisons. A GitHub Actions template runs the checks on Linux and macOS. [Adoption guide](ADOPTION.md) · [Batch scorer preflight](BATCH_PREFLIGHT.md) · [CI workflow template](examples/github-actions-acceptance.yml)

## New evaluation paths in 0.9.0

| Host workload | Interface | Verified outcome |
| --- | --- | --- |
| Thresholds arrive one at a time for a frozen score table | `rsi sweep-session` | Reusing the table was 25.07× faster than repeated official BranchCert qualification and 88.05× faster than separate Rust CLI calls on 64 public queries. [Streaming protocol and controls](RECURRING_SWEEP.md) |
| A benchmark host supplies hidden scores, time and compute receipts | `rsi heldout FILE` | Computes task-weighted lift or gap closure at fixed budget caps. With 12,288 synthetic receipts and 4,096 caps, the prepared scorer was 3.31× faster than a sorted Rust control and 638.60× faster than repeating a direct scan. [Metrics and timings](HELDOUT_SCORING.md) |
| Hosts supply candidate outcomes for disjoint, observable scopes | `rsi scoped-route FILE` | Chooses a strategy per scope under one shared regression budget. A 128-budget sweep was 7.96× faster inside one Rust process than fitting each budget independently. [Routing contract and timings](SCOPED_ROUTING.md) |

On **1,034** law cases with four aligned model answers, the selected policy kept Gemini 3.1 Pro and made **147 errors**. The weighted vote made **254**. The measured 50× wins concern specific repeated evaluation operations. Answer quality tied the strongest calibration model. The comparison report covers BranchCert, both RSI benchmarks, DGM and CLS-RSI and distinguishes agent scores from evaluator timings. [Comparison and holdout results](RSI_ENGINE_COMPARISON.md)

## Answer quality in 0.7.0

A host with categorical **answers** from multiple models or strategies can now fit a voting policy on labeled calibration cases and deploy it on unlabeled cases. Fitting freezes the member roster, vocabulary and reliability weights. A future case can be sent with all member answers, or the host can request one member at a time and stop when the remaining votes cannot change the weighted result. The CLI rejects calibration IDs on inference and keeps a missing, unrequested member distinct from an explicit abstention.

We compared the vote with the best individual model on 789 business and 844 economics calibration questions from MMLU-Pro. The three-model policy stayed fixed for psychology and philosophy. A follow-up added Gemini 3.1 Pro, refitted on the same calibration questions and evaluated both rosters on history. All error counts below use every question in the indicated subject.

| Held-out subject and roster | Cases | Best on calibration | Single errors | Weighted errors | Fixed / broken | Requests for identical weighted answers |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Psychology, three models (primary) | 798 | Claude 3.5 Sonnet | 123 | 121 | 16 / 14 | 1,699 of 2,394 |
| Philosophy, same three models | 499 | Claude 3.5 Sonnet | 116 | 119 | 15 / 18 | 1,110 of 1,497 |
| History, original three models | 381 | Claude 3.5 Sonnet | 100 | 96 | 14 / 10 | 827 of 1,143 |
| History, expanded four models | 381 | Gemini 3.1 Pro | 55 | 79 | 5 / 29 | 886 of 1,524 |

**No tested policy reached 1/50 of the reference error rate.** The strongest individual model on history reduced errors from 100 to 55 when added to the pool. The four-model vote overrode 29 of its correct answers and fixed five of its errors. All four members missed 44 questions. Even a selector that always picked the correct answer whenever one was available could achieve at most a 1.25× reduction against the 55-error reference. The 50× target allowed one error. [Fourth-model experiment](RSI_ADDITIONAL_EVIDENCE.json)

On psychology all three members missed 76 questions and on philosophy they missed 72, against an allowance of two on either subject. Ordinary plurality and weighted voting produced identical answers in every row of the table. Early stopping preserved those answers with fewer requests than full voting. Each single model used one response per question. The replay counts archived response slots. Token cost and service latency were unavailable.

**Direct comparison with BranchCert.** On psychology, both engines selected the vote and made 121 errors when offered the same candidates. On the four-model history comparison, we retrospectively applied the same admission thresholds. The vote lost 25 correct answers on business and 35 on economics against Gemini 3.1 Pro. Both engines therefore kept Gemini, which made 55 history errors. Screening the vote on development data avoided 24 additional errors. The measured difference between the engines was zero on both comparisons. [Methods, research, and replication](RSI_ANSWER_QUALITY.md) · [Quality and cost report](RSI_ANSWER_QUALITY.json) · [Same-pool gate replay](RSI_ANSWER_GATE_COMPARISON.json)

Run a small routing example after building the native executable:

```sh
target/release/rsi ensemble examples/ensemble-fit.json
python3 examples/ensemble_demo.py target/release/rsi
```

For your own comparison, `rsi error-target -` accepts one scored row per case. Provide a case `id` and two Boolean fields, `reference_correct` and `candidate_correct`. For tasks requiring an answer, score an abstention as incorrect. The report returns fixes, regressions, both-wrong cases and the integer error allowance. If the reference makes zero errors, the multiplicative improvement is undefined. Use `fixed_benchmark` for archived questions. Reserve `fixed_iid_pairs` for a prespecified comparison on an independent, identically distributed sample; it adds a conservative one-sided 95% upper bound on the population error-rate ratio. This optional bound uses simultaneous marginal binomial bounds, with a Hoeffding fallback above one million cases.

```json
{"schema":"perfit-rsi-error-target/v1","design":"fixed_benchmark","target_factor":50,
 "reference":"single","candidate":"vote","cases":[
   {"id":"ticket-42","reference_correct":false,"candidate_correct":true},
   {"id":"ticket-43","reference_correct":false,"candidate_correct":false}]}
```

## Choosing an interface

| What you have | Command | What you get |
| --- | --- | --- |
| Planning a fixed paired test | `rsi power 100 0.65 0.025` | Conditional power at 100 discordant pairs, an assumed fix share of 65% and a one-sided level of 2.5% |
| Continuous improvement | `rsi worker DATABASE TENANT PROJECT PROFILE ADAPTER` | Run the Rust scheduler with a project adapter |
| Repeated local runtime calls | `rsi runtime-session DATABASE` | One authorized JSON request and reply per line, with a reusable SQLite connection |
| Typed inputs without prior scores | `rsi exact-route examples/exact-route.json` | [Local answers and unresolved model requests](INPUT_ROUTING.md#when-to-use-this) |
| Compare multiple policies on shared evidence | `rsi cascade-panel examples/cascade-panel.json` | [Separate per-policy quality and total comparison costs](COST_CONTROL.md#shared-experiments) |
| Repeated cascade plans | `rsi cascade-session` | One independent plan and reply per line |
| Durable tenant and strategy rounds | `rsi runtime DATABASE` | Read one authenticated JSON command from stdin. [Host protocol](RUNTIME.md) |
| Labeled calibration answers, or a fitted policy and new answers | `rsi ensemble FILE` | Fit a categorical voting policy, apply it, or request its next member |
| Paired correctness observations and an error-reduction target | `rsi error-target FILE` | Error ratio, fixes, regressions, and target status |
| Paired case observations for two strategies | `rsi review FILE` | The evaluation verdict plus descriptive results, including the coverage of incomplete inputs |
| A shadow CI job deciding whether to request human review | `rsi review-gate FILE` | A case-level evidence audit, the review verdict and a blocking exit code |
| A caller using the original evaluation contract | `rsi evaluate FILE` | The stable v1 verdict and report |
| Complete binary score tables | `rsi screen FILE` | Every candidate's net change on the required and control tasks and the list that qualifies |
| A frozen table with thresholds arriving over time | `rsi sweep-session` | A reusable index and the first qualifying candidate for each round and query |
| Ordered stages with trustworthy intermediate checker results | `rsi cascade FILE` | Next requests, task outcomes and consumed costs. [Example](examples/cascade.json) |
| An immutable roster of graded numeric attempts and resource budgets | `rsi heldout FILE` | Equal-task-weighted scores and resource-cap sensitivity |
| Development score strings grouped by observable scope | `rsi scoped-route FILE` | A scope-to-strategy map at one or several regression limits |
| A frozen table and several threshold pairs | `rsi sweep FILE` | The first qualifying candidate for every round and threshold pair |
| A host that scores tasks on demand | `rsi search` | A stream of requests for individual cells, ending with a candidate, no qualifier, or budget exhaustion |
| Several rounds sharing frozen tasks and scorer | `rsi search-session` or `rsi search-session-batch` | Cross-round score reuse with single-cell or batched host requests |
| Development observations and a reserved confirmation set | `rsi roster FILE`, then `rsi study FILE` | A roster digest, reproducible selection, and a held-out confirmation status |
| Only aggregate counts of changed outcomes | `rsi interval N IMPROVED REGRESSED` | A descriptive interval for the paired absolute success-rate difference |

File commands also accept `-` for stdin. `evaluate`, `review`, `review-gate` and `study` accept `--profiles FILE`. The descriptive `evaluate`, `review` and `study` commands exit 0 after producing a valid report. `review-gate` exits 0 for `recommend_review`, 1 for a blocked verdict and 2 for invalid input.

### On-demand and archived scores

Both forms of screening use two minimum integer deltas. For each task set, subtract the parent's success count from the candidate's. Both differences must reach their respective thresholds. For archived sweeps, `winners[round][threshold]` gives the zero-based candidate index, or −1. Candidate IDs default to lexicographic order. Supply a complete `priorities` mapping when your host has a different frozen order. Rust callers can reuse a `SweepIndex` across queries.

For live screening, the host gives candidates in priority order, freezes the task order and scoring environment, and answers the engine's requests. In batch mode, a request such as `{"read_batch":{"arm":"v2","split":"required","indices":[8,3]}}` expects a line such as `[true,false]` in the same order. A batch contains only cells that the scalar policy would have to inspect before its earliest possible decision. Set `batch_size` between 1 and 4,096 (default 32). Each score must be independent of the batch and execution order. Start a new context when the scorer, tasks, or environment changes. The report counts new scores as `cells_read` and nonempty batch requests as `host_calls`. [Host protocol, budget semantics, and examples](RSI_EXACT_SEARCH.md)

### Paired evaluations and independent confirmation

An experiment identifies a profile, scope, evidence kind, and two distinct strategy versions. Each pair has a case ID, input snapshot, and separate evidence IDs for the two arms. Supply costs in a common unit. Use JSON `null` for missing observations. The built-in profiles cover handoff decisions and issue repair. A host can register its own Boolean primary metric and directional, nonnegative protected metrics. [Handoff example](examples/bi.json) · [Issue repair example](examples/cto.json)

The CLI commands `review` and `review-gate` accept a separate `--policy FILE`. Admission requires a one-sided paired sign test on a fixed panel in addition to the effect thresholds. `evaluate` preserves the historical v1 effect-only decision for offline replay. Use [the runtime gate](RUNTIME.md#evidence-policy) for releases.

The default paired review requires at least 30 comparable cases, improvement in the primary metric, a 5% relative gain for a positive baseline, and checks on protected metrics, costs, contracts, and violations. Descriptive results can still show measured gains when required evidence is missing. A zero baseline leaves relative gain undefined. A verdict of `test_further` supports another experiment on synthetic or replay evidence. `recommend_review` sends a qualifying shadow or live result for host approval. `insufficient_evidence` and `reject` carry reasons in the report.

For a new two-stage study:

1. Declare the independent sampling unit (for example, one issue), freeze the acceptance contract and budget, and reserve confirmation cases before inspecting their outcomes. Give each case a stable `unit_id`. Use `rsi roster` on the confirmation triples of `case_id`, `snapshot_id`, and `unit_id`.
2. Submit `perfit-rsi-study/v2` with `sampling_design: "fixed_iid_pairs"`, `case_unit`, `study_id`, `budget_id`, `cost_unit`, `acceptance_contract`, `confirmation_cases_sha256`, and the `development` experiments. Candidates share development cases and baseline observations.
3. Save the first result with status `awaiting_confirmation`. Submit its `selection_sha256` and the winner's `confirmation` experiment. Read the top-level `status` and `confirmation_interval`. The host is responsible for genuine independence, stable version identities, and keeping the holdout unseen.

The v2 interval models how often the arms disagree and which arm wins when they disagree. It combines two 97.5% Clopper–Pearson intervals to bound the absolute gain at 95% confidence for a prespecified sample of independent, identically distributed pairs. Above one million pairs, the implementation uses a fixed-sample Hoeffding bound. The original study/v1 confirmation and nested `paired.interval_95` retain their Hoeffding calculation. Repeated interim selection requires a different sampling protocol. [Interval implementation](src/interval.rs) · [Clopper–Pearson](https://doi.org/10.1093/biomet/26.4.404)

## Comparison with other projects

| System | Benchmark or published result | PERFITRSI 0.9.0 result and scope |
| --- | --- | --- |
| BranchCert | We replayed its official qualification function on six public chains. [Official implementation](https://github.com/ZenAlexa/pay-once-certify-every-round) | All 13,104 decisions matched. At 256 known threshold pairs, PERFITRSI took **0.674 ms** against BranchCert's **926.180 ms** (**1,374.58×**). The advantage over a direct Rust scan was **1.07×**. |
| Harness RSIBench | Claude Opus 5 gained **8.33 percentage points**, reaching **44.75%** on 50 held-out tasks after improving its harness. [Paper](https://arxiv.org/abs/2612.41450) | Weighting the published domain gains by task count reproduces **+8.33 points**. PERFITRSI has no submitted harness score. |
| Scale Labs RSI Bench | The published top mean was **29.7** across 45 AI R&D tasks with fixed time and compute limits. [Leaderboard](https://labs.scale.com/leaderboard/rsi-bench) | PERFITRSI reproduces **70.79** normalized points on Scale's worked example. Its official leaderboard score is unmeasured. [Scoring example](HELDOUT_SCORING.md) |
| Darwin Gödel Machine (DGM) | Its generated coding agents improved from **20% to 50%** on SWE-bench. [Authors' results](https://sakana.ai/dgm/) | With candidate outcomes already available, PERFITRSI selected policies for 128 budgets **7.96×** faster than separate fits in the same Rust process on a synthetic archive. A head-to-head SWE-bench solve rate is unmeasured. |
| CLS-RSI | Its scoped skills scored **77.11** across nine benchmarks against **68.35** for its strongest comparator. [Paper](https://arxiv.org/abs/2612.35114) | On a separate 1,034-question law holdout, PERFITRSI's selected policy made **147 errors**, tying the strongest calibration model. Four-model weighted voting made **254**. A paired score on CLS-RSI's nine benchmarks is unmeasured. |

The 50× speed target was reached on specific repeated screening workloads. The 50× error-reduction target remains open. On the law holdout all four models missed 91 questions, and the target allowed at most two errors. [Full comparison, controls and reproduction instructions](RSI_ENGINE_COMPARISON.md)

### Speed, cost, and accuracy on the same data

The comparison uses six public BranchCert chains, eight rounds per chain, and eight candidates per round. Each candidate faces 1,500 required MATH tasks and 1,500 MMLU controls. The 0.9.0 timings below start from the same JSON and include parsing, preparation, and selection on an ARM64 Mac. BranchCert's official qualification function runs once per threshold pair. The NumPy and direct Rust controls also precompute candidate deltas. Across all three workloads, the **13,104 round-by-threshold decisions agreed exactly**. [Current timings and implementation fingerprints](RSI_SWEEP_0_9.json) · [Historical 0.6.0 report](RSI_SWEEP_BENCHMARK.json)

| Threshold pairs | PERFITRSI | BranchCert official function path | Speedup vs. official | Speedup vs. fastest NumPy control | Speedup vs. direct Rust scan |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.538 ms | 10.392 ms | 19.33× | 4.49× | 1.19× |
| 16 | 0.559 ms | 60.814 ms | 108.83× | 4.12× | 1.14× |
| 256 | 0.674 ms | 926.180 ms | 1,374.58× | 3.84× | 1.07× |

For on-demand selection across all 48 rounds, PERFITRSI read **178,439** new scores. BranchCert Σ+H averaged **251,117.25** over eight reading orders. Both reproduced the recorded choices. Batching reduced PERFITRSI's host requests from 178,439 to **12,238** with the same ordered scores and decisions. Median local pipe-replay time fell from 1.892 s to 0.296 s. These runs used archived scores; a model service's latency and billing require separate measurements. [Query counts](RSI_QUERY_COST.json) · [Batch replay](RSI_BATCH_BENCHMARK.json)

| Budget per chain | Outcome | PERFITRSI | BranchCert Σ+H |
| ---: | --- | ---: | ---: |
| 27,000 scores | Completed rounds across six chains | 41 | 26.625 |
| 27,000 scores | Main-task accuracy on the historical holdout | 84.06% | 83.95% |
| 54,000 scores | Main-task accuracy on fresh holdout tasks | 83.80% | 83.80% |
| 54,000 scores | Control-task accuracy on fresh holdout tasks | 86.70% | 86.70% |

The equal-budget replay stops each historical chain at its first unaffordable round. Fresh scores are missing for some versions reached at the smaller budget. At the larger budget, both methods adopted seven candidates and reached the same fresh accuracy. The measured advantage here is evaluation efficiency. [Equal-budget results](RSI_BUDGET_ACCURACY.json) · [Research comparisons and limits on score savings](RSI_RESEARCH_0_6.md)

### An example from a host project

On 11 synthetic BI handoff cases, the baseline made 8 correct decisions. Candidate B also made 8 and missed three fewer required research steps. Candidate C made 9 correct decisions and missed two fewer required research steps. With priority B then C, the threshold pairs `(0,0)`, `(1,0)`, `(2,0)`, and `(1,1)` select B, C, nobody, and C. These 11 cases illustrate how a host's decision changes with its requirements. They provide limited evidence about production performance. [Runnable BI sweep](examples/bi-handoff-sweep.json)

## Using the crate and reproducing results

Rust projects can add this repository as a path dependency and call `runtime::execute`, `runtime::Worker`, `evaluate_detailed`, `evaluate_study`, `SearchSession`, or `SweepIndex`. Use `perfit_rsi::parse` for external JSON to enforce duplicate-key, depth, and Unicode validation. Other languages can send the same JSON over stdin. [Public Rust API](src/lib.rs)

```sh
cargo test --locked
python3 -m unittest discover -s tests -q
python3 scripts/compare_rust.py target/release/rsi
python3 scripts/compare_budget_accuracy.py /tmp/perfit-cache
python3 scripts/benchmark_sweep.py target/release/rsi /tmp/perfit-cache
```

The Python reference and its tests require Python 3.10 or later. The sweep benchmark also requires NumPy. External replay scripts download pinned public inputs on the first run and verify their hashes. Local examples and native self-tests run offline after building. The repository includes [query-cost verification](scripts/verify_search_cli.py), [historical paired-review results](RSI_REVIEW_VALIDATION.json), and the [Rust migration and benchmark comparison](RSI_RUST_COMPARISON.md).

## License

PERFITRSI is available under the [MIT License](LICENSE). External models, benchmark data and third-party dependencies retain their own terms.

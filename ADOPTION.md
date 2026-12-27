# Adopting PERFITRSI in a host project

The Rust engine evaluates a candidate. The host supplies case identities, measurements and an authorized reviewer. Start with the existing single strategy as the baseline and keep the candidate in shadow mode until the comparison supports human review.

## 1. Audit the shadow run

Build once and use the checked absolute path in each job. Python 3.10 or later is required for the host scripts.

```sh
cargo build --release --locked
RSI_BIN="$(python3 scripts/native_rsi.py "$PWD/target/release/rsi")" || exit 2
"$RSI_BIN" review-gate --profiles examples/generic-profiles.json examples/generic.json > shadow-review.json
```

The bundled one-ticket example exits **1**. In a host CI job, substitute your metric profile and paired log, persist the JSON as a restricted job artifact even on failure, and propagate the command's exit status. The audit identifies each case and snapshot, both evidence records, and whether the candidate fixed a mistake, broke a correct decision, agreed on success or failure, or had missing primary evidence. Score a required answer's abstention as incorrect. Use null when the observation itself is missing.

| Exit | Meaning | CI action |
| ---: | --- | --- |
| 0 | `recommend_review` on shadow or live evidence | Make the candidate and case audit available to a reviewer |
| 1 | `insufficient_evidence`, `reject` or `test_further` | Block promotion and retain the report |
| 2 | Invalid input or profile | Fail the job and correct the input |

The default review needs at least 30 comparable cases, absolute improvement and a 5% relative gain for a positive baseline, plus the declared protected metrics and required evidence. Thirty cases is an admission threshold. Statistical precision still depends on the observed disagreements and sampling design. A host with limits on specific kinds of regressions can inspect the affected cases and use the appropriate protected metric in its profile.

We ran the gate on two existing datasets:

| Replay | Cases | Fixed | Regressed | Disposition |
| --- | ---: | ---: | ---: | --- |
| BI handoff A to C, synthetic host revision `4df047e` | 11 | 2 | 1 | `insufficient_evidence`, exit 1 |
| MMLU-Pro history, Gemini 3.1 Pro to the four-member vote | 381 | 5 | 29 | `insufficient_evidence`, exit 1 |

BI lacks enough cases and recorded deployment evidence. The history archive supplies answer correctness but lacks measured deployment costs, contract results and violation counts. On psychology the three-member vote made two fewer errors than the best calibration member (121 versus 123); on philosophy it made three more (119 versus 116). These outcomes support auditing ensembles as candidates. To emit the 381-row history audit, run the following after populating the benchmark cache. The expected exit is 1. [Answer study](RSI_ANSWER_QUALITY.md) · [BI evidence](RSI_REVIEW_VALIDATION.json)

```sh
python3 scripts/audit_history_gate.py "$RSI_BIN" /tmp/perfit-answer-quality > history-audit.json
```

## 2. Check the scorer before enabling batched requests

```sh
python3 scripts/batch_preflight.py "$RSI_BIN" examples/batch-preflight.json
```

On the BI fixture, both scalar and batched screening selected C after reading the same 49 cells. At batch size four, the number of host requests fell from 49 to 19. For a real integration, supply a representative frozen panel and your scorer via `--scorer`. The preflight checks observed scores against different batch widths and orders. Your host still owns the random seed, candidate priority, task order and scoring context for subsequent runs. The ensemble accepts a queried member's explicit abstention. Binary screening requires a Boolean for every requested cell. [Host adapter and scoring contract](BATCH_PREFLIGHT.md)

## 3. Reserve and confirm a study

Use stable, globally scoped case, snapshot and sampling-unit IDs. Reserve the blinded confirmation roster before inspecting its outcomes. Use one durable SQLite registry for related studies, with a reviewed backup and restricted filesystem access. Keep the unblinded outcomes in a separate host-controlled store. A fresh runner needs access to that same registry; an empty per-job database loses the history needed to detect reuse.

The following walkthrough uses a disposable directory and synthetic labels. Its `init` command creates a registry once. For a real enrollment, point `--registry` at the existing durable file.

```sh
WORK="$(mktemp -d)"
python3 examples/registry_inputs.py --binary "$RSI_BIN" "$WORK"
registry() { python3 scripts/study_registry.py --registry "$WORK/studies.sqlite" "$@"; }
registry init
registry prepare --binary "$RSI_BIN" --profiles examples/generic-profiles.json \
  "$WORK/plan.json" "$WORK/roster.json" > "$WORK/selection.json"
registry show routing-example
```

The plan binds `confirmation_cases_sha256`, the profile, budget, contract and development observations. `prepare` records the selected candidate, reserves its roster and returns `awaiting_confirmation` when eligible. Attach `selection.json` to the approval request. A reviewer checks that exact receipt before authorizing unblinding. Run the next commands in the approved host job.

```sh
SELECTION_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["selection_sha256"])' "$WORK/selection.json")"
registry approve routing-example "$SELECTION_SHA"
registry confirm --binary "$RSI_BIN" routing-example "$WORK/confirmation.json" > "$WORK/result.json"
```

This synthetic confirmation returns `test_further` and exits 1. A scored confirmation exits 0 only for `recommend_review`. The database retains adverse results. Retrying the original confirmation file returns the stored result; replacing it with different outcomes fails. An overlapping reserved case, snapshot or sampling unit also blocks enrollment, including a later attempt to move a reserved unit into development. A database transaction serializes concurrent submissions.

The reviewer identity and authority come from the host's approval system. The registry records the selection approved and the time. It can detect overlap among registered identifiers. Renaming a unit, bypassing the registry, restoring a stale copy, or inspecting answers outside the host workflow can invalidate the design. The fixed-sample interval assumes independent, identically distributed pairs and a prespecified analysis. Repeated looks at an unchanged confirmation set do not satisfy that assumption. [Study implementation](src/study.rs) · [Registry](scripts/study_registry.py)

## Reproduce the checks on a target machine

```sh
python3 scripts/check_target.py
python3 scripts/verify_answer_replay.py "$RSI_BIN" /tmp/perfit-answer-quality --fetch
python3 scripts/verify_answer_replay.py "$RSI_BIN" /tmp/perfit-answer-quality
```

`check_target.py` runs locked Cargo tests, the Python suite, the native self-test and the Python-reference comparison. It records the architecture, Rust version, executable digest, lockfile digest and matched-case count. Use `--binary /absolute/path/to/rsi` to exercise the installed executable. The replay downloads missing content-pinned upstream inputs with `--fetch`. Without that flag it requires a populated cache. It checks all three published reports, allowing the explicitly recorded runtime version to advance. Timing claims in the earlier reports remain measurements from their named machines.

| Verified environment for 0.8.0 | Rust | Rust tests | Python tests | Native/reference agreement |
| --- | --- | ---: | ---: | ---: |
| macOS, ARM64 | 1.91.1 | 42/42 | 39/39 | 102/102 |
| Debian Bookworm, Linux ARM64, offline container | 1.89.0 | 42/42 | 39/39 | 102/102 |

Both builds used lockfile SHA-256 `fa6ad9da0795eaa894f0a2e2f89d1c67b9bf4eb38a298171559de289d5574642` and reproduced all three answer-quality reports from the pinned cached inputs. These runs establish functional agreement on those systems. A production installation still needs a run against its own executable and host scorer.

The GitHub Actions template runs acceptance jobs for Ubuntu x86-64 and macOS ARM64, and reproduces the answer reports on Linux. A maintainer with workflow-write permission can enable it by committing the template at `.github/workflows/acceptance.yml`. GitHub rejected direct activation using the publishing credential because it lacked the separate workflow scope. [CI workflow template](examples/github-actions-acceptance.yml) · [Actions history](https://github.com/jamessfbay/PERFITRSI/actions)

At the 0.7.0 baseline (`74e75e2`), GitHub reported a public repository, issues enabled, no open or closed issues returned by search, and no push workflow run. The repository tracks `Cargo.lock`. The project has no declared license or `LICENSE` file. Choosing a license remains a maintainer decision. [Repository metadata](https://api.github.com/repos/jamessfbay/PERFITRSI) · [Issues](https://github.com/jamessfbay/PERFITRSI/issues) · [Dependency lock](Cargo.lock)

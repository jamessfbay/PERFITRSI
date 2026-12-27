# PERFITRSI 0.3.0 Rust migration and RSI comparisons

Verification date: December 27, 2026. Version 0.3.0 evaluated whether host-supplied observations justified reviewing a candidate strategy. The host generated the changes and executed the underlying tasks. Later releases added detailed diagnostics, exact search, batching and threshold sweeps. [Current interface](README.md)

## Migration verification

- The native CLI provided `evaluate`, `study` and `self-test`. The crate exported `parse`, `evaluate`, `evaluate_study` and `confirmation_digest`. Evaluation, fingerprints and two-phase confirmation ran in-process without a Python runtime.
- Eleven Rust tests, including CLI and documentation tests, eighteen embedded self-test scenarios, and the existing 25 Python tests passed. Another 102 fixed-seed Rust/Python differential comparisons matched. For valid requests the harness compared parsed JSON field by field, including gains, intervals, candidate versions and fingerprints. For invalid requests it checked process status and error channels. [Differential script](scripts/compare_rust.py)
- On Apple Silicon macOS, two separate CLIs processed identical synthetic CTO JSON. Each measurement started a fresh process, read stdin and wrote the complete result. After one warmup, the benchmark alternated the executables for seven runs and reported medians. With 30 pairs, Rust took **5.5 ms** and Python **65.9 ms**. With 3,000 pairs the times were **42.0 ms** and **123.7 ms**. Measurements covered startup, parsing, evaluation and serialization for an ARM64 release build and the Python reference. They excluded evidence collection, model execution and the network.

## Related projects

| System | Source of candidate changes | Decision evidence | Relation to PERFITRSI |
| --- | --- | --- | --- |
| PERFITRSI 0.3.0 | Hosts such as BI and CTOLoopRust supply policy versions and results. | A common development baseline, a preregistered confirmation roster, paired changes, fixed-sample intervals and protected metrics. | Provides a common record for review across projects. Estimating real benefits requires trustworthy observations. |
| RSIBench | A fixed-weight agent repeatedly edits its harness from trajectories and inherits selected versions. | Selects on development tasks and evaluates on held-out tasks. Seven models and 100 tasks showed varying held-out gains. | A host could adopt this candidate-generation loop and use PERFITRSI for independent confirmation. [Paper](https://arxiv.org/abs/2612.41450) |
| CLS-RSI | The system forms local skills or code from recent failures and may promote them to its common policy. | Compares fixes and regressions, then checks held-out results against re-evaluation noise before wider use. | Both track regressions. The PERFITRSI host owns skill generation, scope and promotion. [Paper](https://arxiv.org/abs/2612.35114) |
| BranchCert | Receives a batch of candidates and a common parent. | Reads a score table in random order and applies sequential confidence bounds to stop early or return undecided at budget exhaustion. | BranchCert seeks to save evaluations. The 0.3.0 PERFITRSI intervals assumed a preplanned fixed sample. [Paper](https://arxiv.org/abs/2611.41181) |

Across the six published historical chains there were 384 records per BranchCert method. Σ read about 23.17% of the tables on average, and Σ+H, which reuses history, read about 19.38%. Both had zero wrong decisions in those recorded runs. The history file supplies round-level costs and decisions. Per-task paired outcomes came from a separate release described below. Neither file provides all of the cost and contract evidence required for a PERFITRSI review recommendation. [Upstream history](https://github.com/ZenAlexa/pay-once-certify-every-round/blob/main/artifacts/results/sigma-chain-history.json)

## Replay on external data

### BranchCert candidate qualification

Each of the six main experimental chains had eight rounds with eight candidates per round. The common parent and candidates shared 1,500 MATH required tasks and 1,500 MMLU control tasks. Tasks recur across candidate comparisons. Each count below represents one candidate. [Pinned score tables](https://github.com/ZenAlexa/pay-once-certify-every-round/tree/fb1c9c1897dcd2ec8a951029291c674380f4cbc2/artifacts/results/sigma-chain)

| Counts on complete score tables | Passed both PERFITRSI score gates | Failed at least one |
| --- | ---: | ---: |
| Passed BranchCert's score rule | 4 | 5 |
| Failed BranchCert's score rule | 0 | 375 |

BranchCert required at least 30 net additional required successes while allowing at most 30 net control losses. Each margin corresponds to two absolute percentage points. The replay recomputed the counts from the bit strings and checked the authors' `qualifying` list. PERFITRSI required at least 5% relative primary gain and allowed at most 2% relative decline on control success rates. The primary gate explained all five disagreements. The closest candidate increased from 1,226 to 1,287, about 4.98% relative. Seven candidates were actually adopted in these recorded rounds and two passed both PERFITRSI gates. A different adoption policy would require observing the future candidates generated on its own trajectory.

The Rust CLI received all 384 candidate/parent comparisons with actual MATH task identifiers and source positions. MMLU supplied a separate aggregate control comparison because its tasks have no one-to-one correspondence with the MATH tasks. The public score tables lacked per-arm cost, contract and policy violation observations, so all three fields were null. All 384 formal verdicts were `insufficient_evidence`, including the four candidates that passed the score gates.

### Independent BranchCert confirmation results

Each prespecified chain compared its final and initial prompts on 500 fresh MATH tasks. This historical replay applied the version 0.3.0 `study` fixed-sample Hoeffding lower bound to the paired counts. The table illustrates one statistical condition of the review protocol. [Upstream holdout and sampling protocol](https://github.com/ZenAlexa/pay-once-certify-every-round/blob/fb1c9c1897dcd2ec8a951029291c674380f4cbc2/artifacts/results/sigma-chain-fresh-heldout-20260925.json)

| Chain | Initial → final correct | Fixed / broken | Absolute gain (percentage points) | Relative gain | 95% lower bound (points) |
| --- | --- | --- | ---: | ---: | ---: |
| s01 | 383 → 397 | 42 / 28 | +2.8 | +3.66% | −9.35 |
| s02 | 389 → 389 | 0 / 0 | 0.0 | 0.00% | −12.15 |
| s03 | 395 → 411 | 40 / 24 | +3.2 | +4.05% | −8.95 |
| s04 | 397 → 425 | 44 / 16 | +5.6 | +7.05% | −6.55 |
| s05 | 410 → 429 | 38 / 19 | +3.8 | +4.63% | −8.35 |
| s06 | 394 → 463 | 78 / 9 | +13.8 | +17.51% | +1.65 |

Five of six chains improved and two reached 5% relative gain. Only s06 had a positive lower bound under the 0.3.0 interval. At 500 independent paired observations per chain, the conservative interval had a half-width of about 12.15 points. Tasks overlap across chains, which precludes treating the six chains as 3,000 independent tasks.

### Published RSIBench and CLS-RSI scores

RSIBench published final held-out scores and absolute gains for seven models. Subtracting the published gain from the final score gives an approximate baseline. Dividing the gain by this baseline illustrates sensitivity to a 5% relative gain gate. Some tasks use continuous rewards and the totals aggregate across tasks. Reported values are rounded. These aggregates cannot reconstruct paired binary records. [Official data](https://rsigym.org/study-data.js) · [Paper, Table 2](https://arxiv.org/html/2612.41450v1#S3.T2)

| Model | Held-out absolute gain (points) | Implied relative gain | Domains with positive gain (of 4) |
| --- | ---: | ---: | ---: |
| Claude Opus 5 | 8.33 | 22.9% | 4 |
| Kimi K3 | 7.05 | 33.2% | 3 |
| GLM-5.3 | 3.44 | 11.0% | 2 |
| DeepSeek V4 Pro | 2.67 | 8.4% | 1 |
| Claude Opus 4.8 | 2.44 | 7.4% | 1 |
| GPT-5.6-Sol | 1.78 | 5.7% | 3 |
| GPT-5.5 | 0.55 | 1.9% | 2 |

Across nine benchmarks, the initial harness, RRSI and CLS-RSI scored 62.39, 68.35 and 77.11 respectively. CLS-RSI gained 14.72 points over the initial harness (about 23.6%) and 8.76 over RRSI (about 12.8%). On SWE-bench Verified, the initial harness scored 80.00, CLS-RSI 85.00 and SkillOpt 86.67. The nine-benchmark mean combines native metrics from different tasks. Reconstructing a paired review would also require individual outcomes, uncertainty and costs for both arms. [Paper, Table 1](https://arxiv.org/html/2612.35114v2#S4.T1)

To repeat the public replay, supply a suitable native executable. For example, after a release build, run `python3 scripts/compare_public_rsi.py target/release/rsi /tmp/perfit-public-cache`. The original report used a macOS ARM64 0.3.0 binary. The script reads public score files and works offline when the cache is complete. It recomputes BranchCert and RSIBench results. The CLS-RSI figures come from Table 1 of the paper. [Fingerprints, per-candidate disagreements and holdout statistics](RSI_PUBLIC_RESULTS.json)

## External tasks and local host studies

On December 27, 2026, the BI replay measured handoff choices on manually constructed holdout scenarios. The CTOLoopRust tests exercised candidate selection, replanning and delivery. The local hosts did not solve the external holdout tasks in this comparison.

| Capability | External task and result | Local host task and result |
| --- | --- | --- |
| Research and business decisions | OfficeQA Pro requires deriving answers from tables, figures or text in historical US Treasury bulletins. CLS-RSI improved from 27.91 to 62.26, a gain of 34.35 points. [Dataset](https://huggingface.co/datasets/databricks/officeqa) · [Results](https://arxiv.org/html/2612.35114v2#S4.T1) | BI selects the next action from public research, customer validation, waiting, approval or a decision. In 11 scenarios, correct actions increased from 8/11 for A to 9/11 for C. OfficeQA scores final answers, while BI scores next actions. [BI holdout score fixture](examples/bi-handoff-sweep.json) |
| Code changes and acceptance | RSIBench DeepSWE has eight training and eight holdout tasks in disjoint repositories. Holdout examples include formatting table DDL in sqlfmt and coalescing duplicate LangChain requests. Opus 5 improved from 66.67 to 79.17 (+12.50), averaging three runs per task. [Tasks, protocol and results](https://arxiv.org/html/2612.41450v1) | CTO handled a scripted issue in a temporary Git repository. Four flow tests passed, covering score competition, blind selection, replanning after failure and local delivery through a simulated PR merge. The filesystem and Git operations were real. Scripts supplied model and GitHub responses. |
| Paired improvements and regressions | BranchCert compared final and initial prompts on 500 new MATH tasks per chain. In s04, 44 tasks were fixed and 16 broken, a net gain of 28 (+5.6 points). The equal-weight mean gain over six chains was +4.87 points. [Upstream records](https://github.com/ZenAlexa/pay-once-certify-every-round/blob/fb1c9c1897dcd2ec8a951029291c674380f4cbc2/artifacts/results/sigma-chain-fresh-heldout-20260925.json) | BI strategy C fixed two scenarios and broke one relative to A. One additional success represents 9.09 points in this cohort. The four CTO flow assertions did not provide paired observations on independent issues. |

In the BI host at revision `4df047e`, the replay included eight development scenarios and eleven holdout scenarios. A/B/C solved 8/8/9 holdout cases. Their unnecessary/missed research counts were 0/3, 3/0 and 1/1. C correctly switched two cases to further public research, concerning hotel linen delivery coverage and printer-free returns service tiers. It incorrectly requested research to determine whether a restaurateur's previous deposit had been refunded, which required verification with the parties. C's 8/8 development score was excluded from the holdout. Submitting these 11 pairs with unobserved arm costs, contract results and violation counts left null yielded `insufficient_evidence`. The main BI host at revision `57ed042` also passed thirteen RSI rule tests. [Archived BI validation](RSI_REVIEW_VALIDATION.json)

At CTOLoopRust revision `f55728a`, the competition scenario generated three implementations and chose the scripted score of three. A persistent-failure test performed three checks and one replan, stopped at `needs_input`, and made zero independent verification calls. The delivery test asserted three scripted calls and thirty simulated tokens. These records establish workflow behavior. No paired issue-level repair archive was found in the reviewed Rust checkout. A separate legacy Python host state database had zero runs and contributed no Rust observations.

The original host checks ran the BI replay module `python -m app.handoff_replay`, the BI unit suite `python -m unittest discover -s tests -p test_rsi.py`, and the CTO flow suite `cargo test --locked --offline --test flows -- full_loop_local_git_and_pr_event competing_scores blind_choice repair_and_replan` in the corresponding host projects with their dependencies installed. The archived score fixture and replay results are available within this repository.

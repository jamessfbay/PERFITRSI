# Can an answer policy cut the error rate fiftyfold?

On **798 held-out MMLU-Pro psychology questions**, the PERFITRSI vote made **121 errors**, compared with **123** for the calibration-selected individual model and **121** for ordinary plurality. On **499 philosophy questions**, the same vote made **119 errors** against the single model's **116**. Giving all policies a fourth model on **381 history questions** widened the gap to **79** errors for the vote and **55** for the best model on calibration. BranchCert and PERFITRSI selected the same policy when given identical candidates in the psychology comparison. [Answer results](RSI_ANSWER_QUALITY.json) · [Expanded roster](RSI_ADDITIONAL_EVIDENCE.json) · [Gate comparison](RSI_ANSWER_GATE_COMPARISON.json)

## Study design

**Question.** Can a reliability-weighted vote reduce errors relative to a single model chosen on calibration data? A second comparison holds the available model answers fixed and changes only the voting rule.

**Data.** The replay uses five-shot predictions from the official MMLU-Pro archive for Claude 3.5 Sonnet (2024-10-22), Gemini 1.5 Pro 002, and GPT-4o (2024-08-06). Business and economics supply the calibration labels. Psychology supplies the held-out questions. The subject split tests whether weights learned in two domains transfer to a third. It also limits the interpretation of any gain to this model roster and evaluation cohort. The model snapshots and the benchmark are public, so training-data exposure cannot be excluded. [Pinned MMLU-Pro repository](https://github.com/TIGER-AI-Lab/MMLU-Pro/tree/f418b116db00b065c2aea046518d8fcf74d39872)

| Policy | Information used for a test question | Interpretation |
| --- | --- | --- |
| Calibration-selected single member | One answer from the member with the most correct calibration predictions | Lower-cost reference, fixed before scoring psychology |
| Plurality | The three members' answers, with equal vote weights | Same-response-budget control |
| Reliability-weighted voting | The same three answers, with member weights fixed on calibration data | Candidate policy |
| Hindsight oracle | The three answers and the reference label | Lower bound on errors for rules restricted to selecting an observed answer |

For a member with `c` correct calibration answers, `a` valid answers and `K` labels in the declared vocabulary, the vote multiplier is `max(1, (K-1)(c+1)/(a-c+K-1))`. Multiplying the supporting members' factors per answer is equivalent to adding their log weights. The engine compares exact rational products, gives ties to the calibration-selected member's answer when eligible, then uses the declared choice order. Null predictions contribute no vote. If all multipliers are neutral, weighted voting falls back to plurality. A question with no submitted answer yields an abstention. [Rust implementation](src/ensemble.rs)

The weights estimate each member's historical reliability. A weighted vote can help when the more reliable member disagrees with two weaker members. It can also override two correct votes whenever the stronger member is wrong. The member-error dependencies and subject distribution affect both outcomes. Each weight is fixed for every question in the held-out domain.

**Scoring and cost.** Each question contributes one outcome to each policy. An unusable final answer counts as an error on the same denominator. A fix changes a baseline error into a correct candidate answer. A regression changes a correct baseline answer into a candidate error. The error reduction factor is the baseline error count divided by the candidate error count. For positive baseline error count `B`, the observed 50× target requires at most `floor(B/50)` candidate errors. The number of questions where all members missed the answer gives a lower bound on errors achievable by choosing among their submitted answers.

Archived replay consumes no new model calls. Deploying a three-member policy can require three generated responses for each question, while a fixed single member requires one. The equal-response-budget comparison with plurality isolates the effect of weighting. Comparing with three fresh samples from the single best member would require a separate response archive or a new run. API cost, token usage and service latency require their own measurements.

## Held-out results

Training used **1,633** business and economics questions. Claude was correct on 1,367 of them, Gemini on 1,325 and GPT-4o on 1,321, so Claude was selected before the psychology labels were scored. All **798** psychology questions with published records were kept. There were **2,393** available model rows across **2,394** intended response slots. [Pinned inputs, coverage and scores](RSI_ANSWER_QUALITY.json)

| Held-out policy | Response slots per question | Correct / 798 | Errors | Error rate |
| --- | ---: | ---: | ---: | ---: |
| Claude, calibration-selected single | 1 | 675 | 123 | 15.41% |
| Gemini, individual reference | 1 | 661 | 137 | 17.17% |
| GPT-4o, individual reference | 1 | 660 | 138 | 17.29% |
| Plurality | 3 | 677 | 121 | 15.16% |
| Reliability-weighted voting | 3 | 677 | 121 | 15.16% |
| Reliability-weighted voting with early stopping | 2.13 average | 677 | 121 | 15.16% |
| Hindsight oracle over the same answers | 3 plus reference labels | 722 | 76 | 9.52% |

Both votes fixed **16** single-member mistakes and broke **14** correct answers. The net gain of two answers is **0.25 percentage points** of accuracy. Relative to the single member, the measured error reduction factor is **123/121 = 1.017×**. Weighted voting and plurality chose identical answers on all 798 questions. The small net difference against Claude provides limited evidence about a different model pool, subject or future workload.

**Cost of early stopping.** The `ensemble-next` dispatcher stops when the remaining members have insufficient voting weight to change the winner or the roster is exhausted. It reproduced every full weighted answer using **1,699 of 2,394** response slots, a **29.03%** reduction. It used two slots on 695 questions and three slots on 103. This still uses 2.13 times as many slots as the single-member baseline. Calibration used 4,895 published response rows across 4,899 slots. The percentages describe archived responses requested by the policy. Deployed latency and billed cost depend on provider prices, token counts and concurrency. [Response and dispatch counts](RSI_ANSWER_QUALITY.json)

**50× target.** At most **2** errors qualify on these 798 questions. On **76** questions all submitted answers missed the key. Even a perfect selector among the three members' answers could therefore lower the baseline error count by at most **123/76 = 1.62×**. To reach the target, a system would need correct answers on at least **74** of those 76 jointly missed questions, as well as reliable selection on questions that already have a correct member. This distinguishes an insufficient answer pool from imperfect vote weights.

## Secondary transfer to philosophy

We selected philosophy after seeing the primary psychology result and before scoring philosophy. We reused the fitted policy, model roster and scoring rules. In this subject, the weighted vote fixed **15** of Claude's mistakes and introduced **18** new errors. Its error rate rose from **23.25% to 23.85%**, an error reduction factor of **116/119 = 0.975×**. Weighted voting and plurality agreed on all 499 answers. Early stopping preserved every answer with **1,110 of 1,497** response slots. All three members missed **72** questions, against a 50× limit of **2** errors. The change in direction across subjects limits any claim that voting improves answer quality in a new domain. [Secondary transfer results](RSI_ANSWER_QUALITY.json)

## Adding a fourth model on history

After the psychology and philosophy studies, we chose history and added the archive labeled Gemini 3.1 Pro five-shot. We fixed the expanded roster and voting rule before scoring history. Each policy used the same business and economics calibration set. All four members had valid archived answers on all **381** history questions. The replay relies on the publisher's model and shot-count identification and uses the archive's prediction field. [Pinned archive](https://github.com/TIGER-AI-Lab/MMLU-Pro/blob/f418b116db00b065c2aea046518d8fcf74d39872/eval_results/model_outputs_gemini-3.1-pro_5-shots.zip)

| History roster | Calibration-selected single | Single errors | Plurality errors | Weighted errors | Questions with no correct candidate |
| --- | --- | ---: | ---: | ---: | ---: |
| Original three | Claude 3.5 Sonnet | 100 | 96 | 96 | 74 |
| Same three plus Gemini 3.1 Pro | Gemini 3.1 Pro | **55** | 79 | 79 | 44 |

The new member correctly answered **30 of the 74** questions that every original member missed. The four-member vote selected the newly available correct answer on **one** of those 30 questions. Across all 381 cases, it fixed **5** errors by Gemini 3.1 Pro and broke **29** of its correct answers. The result was **20.73%** error against **14.44%** for the new single-model baseline, a reduction factor of **55/79 = 0.696×**. Both voting rules chose the same answers. Under the 50× target, only **one** error was allowed. Even perfect selection among the expanded roster's answers would leave **44** errors. Early stopping obtained all four-member weighted predictions in **886 of 1,524** response slots. [History evidence and paired counts](RSI_ADDITIONAL_EVIDENCE.json)

## Direct comparison with BranchCert

We ran the official BranchCert full-table qualification function and the PERFITRSI Rust `screen` command on the same development scores. Claude was the parent for the psychology comparison. To qualify, a candidate had to increase business accuracy by at least two percentage points and keep the drop on economics within two points. For the ensemble's development scores, each subject was predicted using weights fit only on the other subject. Both gates received the same candidate order and the same rule for retaining the parent when no candidate qualified. [Reproduction script](scripts/compare_answer_gates.py)

| Subject | Candidate pool available to each gate | BranchCert selection | PERFITRSI selection | BranchCert errors | PERFITRSI errors |
| --- | --- | --- | --- | ---: | ---: |
| Psychology (798) | Three individual models | Claude | Claude | 123 | 123 |
| Psychology (798) | Same individuals plus the weighted vote | Weighted vote | Weighted vote | 121 | 121 |
| History (381) | Four individual models | Gemini 3.1 Pro | Gemini 3.1 Pro | 55 | 55 |
| History (381) | Same four individuals plus the weighted vote | Gemini 3.1 Pro | Gemini 3.1 Pro | 55 | 55 |

The weighted vote earned 16 more correct answers than Claude on 789 development business questions and five fewer on 844 economics questions. This qualified it for both gates. Adding the candidate explains the two-error improvement on psychology. Changing gates produced **zero difference** on each candidate pool. This comparison covers the published qualification rule with supplied candidates. End-to-end candidate generation and sequential scoring require separate experiments. [Gate outputs and pinned source revision](RSI_ANSWER_GATE_COMPARISON.json)

For history, we retrospectively applied the same admission rule after the holdout result was known. The replay used only business and economics scores to choose the policy. Gemini 3.1 Pro was the strongest individual on calibration. Against that parent, the four-member vote lost **25** correct answers on business and **35** on economics. Both gates kept Gemini. That decision avoided **24** history errors relative to deploying the vote and matched the strongest single model at one response per question. [Four-member gate results](RSI_ANSWER_GATE_COMPARISON.json)

## Reproduction

```sh
cargo build --release --locked
python3 scripts/benchmark_answer_quality.py target/release/rsi /tmp/perfit-answer-quality
python3 scripts/benchmark_additional_evidence.py target/release/rsi /tmp/perfit-answer-quality
python3 scripts/compare_answer_gates.py target/release/rsi /tmp/perfit-answer-quality
```

The answer benchmark verifies the pinned archives, aligns question identities across models and checks that reference labels and option order agree. It fits the Rust policy once and submits the held-out inputs without labels. It then checks every Rust prediction against an independent voting implementation and scores the predictions. The emitted JSON includes paired counts, the oracle error floor, response coverage and the native error-target result. Raw third-party response archives stay in the local cache. [Benchmark script](scripts/benchmark_answer_quality.py)

## Research behind the comparisons

| Primary source | Evidence relevant to this study |
| --- | --- |
| [Liu, December 21, 2026](https://arxiv.org/abs/2612.35785v1) | Prompting one model to use different problem-solving strategies reduced error correlation for some models in the author's experiments. This offers a way to test whether answer coverage can grow within a fixed response budget. |
| [Zhu et al., December 2026](https://arxiv.org/abs/2612.13402v1) | On financial numerical QA, incorrect draws often agreed on the same answer. Their evaluation separated the cost of extra calls from the cost of residual errors and showed sensitivity to how ties were scored. This motivates reporting the full-denominator error count and the single-member control. |
| [Kim, revised November 2026](https://arxiv.org/abs/2607.20768v2) | On the author's MMLU-Pro panel, only 9.95% of three-model subsets won against their strongest member. This motivates a strong constituent baseline and paired fixes and regressions. The author's model pool, evaluation cohort and strongest-member selection differ from this replay. |
| [Xiong et al., revised November 2026](https://arxiv.org/html/2611.14780v2) | RE-PRESENT sends disputed questions through a two-option comparison and a reordered full option list. Both produce new model responses. Running it on the present task would require budgeted access to the models. |
| [Li and Li, October 2026](https://arxiv.org/abs/2610.01014v1) | A fixed-budget plurality vote can stop early when all remaining vote combinations yield the same winner. PERFITRSI checks the remaining weighted votes to preserve the full policy's answer. Whether that answer is correct is measured separately. |
| [Ai et al., ICML 2026](https://proceedings.mlr.press/v306/ai26d.html) | Their Optimal Weight and Inverse Surprising Popularity procedures use information beyond ordinary votes to model heterogeneity and disagreement. PERFITRSI's calibrated vote can run from answer identities and labeled calibration cases alone. |

The published studies use different data, models or response budgets. Their headline numbers describe their own experiments. A direct test of answer diversity would freeze the model, response budget and untouched test subject, then compare repeated samples from one prompt with the same number of distinct prompts. Reporting both the number of questions with no correct candidate and the final error count would distinguish gains in answer coverage from gains in selecting the correct answer.

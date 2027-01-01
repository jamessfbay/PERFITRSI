# BI research handoff replay

This replay uses BI's `app.handoff_replay` at `4df047e` with the original development and holdout fixtures, the PERFITRSI adapter `scripts/validate_review.py:bi_experiment` at `826492f`, and the local native engine `rsi 0.9.0`. The synthetic holdout was previously disclosed. This replay provides neither a fresh blind evaluation nor production evidence.

| Policy | Correct on development set | Correct on holdout | Unnecessary research on holdout | Missed research on holdout |
| --- | ---: | ---: | ---: | ---: |
| A — Current BI recommendation | 6/8 | 8/11 | 0 | 3 |
| B — Favor research whenever a question remains open | 6/8 | 8/11 | 3 | 0 |
| C — Apply B but stop if the question is unchanged and there are no new sources | 8/8 | 9/11 | 1 | 1 |

A and C both got 7 cases right and 1 wrong. C corrected 2 errors and introduced 1 regression. In the catering-deposit case, the new question about a private refund still required customer evidence. The observed accuracy difference was +9.1 percentage points, with a paired 95% interval from −56.3 to +64.3 percentage points.

Keep A and reserve C for further experiments. Both arms lack cost, contract check and violation records. Treat these as missing values, never as zeros. The data cannot establish credit savings or a higher customer validation rate.

## Audit and reproduction

- [Three-arm BI replay, actions by case and split fingerprints](replay.json)
- [Paired A/C input for the native engine](paired.json)
- [Native engine report](review-gate.json)

To reproduce the first JSON file, run `python -m app.handoff_replay` in BI's `services/api` using the project's Python environment. To rerun the final gate, run the command below from the PERFITRSI root. Exit code 1, `status=blocked` and `review.verdict=insufficient_evidence` are expected for this replay.

```sh
./target/release/rsi review-gate experiments/bi-handoff-4df047e/paired.json
```

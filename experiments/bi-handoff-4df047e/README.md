# BI 研究交接：现有案例复跑

来源：BI `4df047e` 的 `app.handoff_replay` 与原始开发/留出 fixtures；适配器为 PERFITRSI `826492f` 的 `scripts/validate_review.py:bi_experiment`；本地原生引擎 `rsi 0.9.0`。这是公开过的合成留出集复现，不是新的盲评或生产运行。

| 策略 | 开发集正确 | 留出集正确 | 留出集多做研究 | 留出集漏做研究 |
| --- | ---: | ---: | ---: | ---: |
| A：BI 现行建议 | 6/8 | 8/11 | 0 | 3 |
| B：有开放问题便倾向研究 | 6/8 | 8/11 | 3 | 0 |
| C：在 B 上加“同一问题且无新来源”停止规则 | 8/8 | 9/11 | 1 | 1 |

A → C：7 个都对，1 个都错，2 个修正，1 个退化。退化是 catering-deposit：私人退款问题虽然新，仍需要客户证据。描述性正确率差 +9.1 个百分点，配对 95% 区间 −56.3 至 +64.3 个百分点。

结论：保留 A，C 只值得进一步实验。成本、契约检查和违规记录两臂都缺失，不能填零；这些数据不能证明节省了 credits 或提高客户验证率。

## 审计与复现

- [BI 三臂回放、逐案动作与拆分指纹](replay.json)
- [输入原生引擎的 A/C 配对数据](paired.json)
- [原生引擎报告](review-gate.json)

在 BI 的 `services/api` 下用项目 Python 环境执行 `python -m app.handoff_replay` 可复现第一份 JSON。在 PERFITRSI 根目录执行下列命令可复跑最终门禁。退出码 1、`status=blocked`、`review.verdict=insufficient_evidence` 是本次预期结果，不是程序出错：

```sh
./target/release/rsi review-gate experiments/bi-handoff-4df047e/paired.json
```

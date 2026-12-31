# Offline learning-algorithm gate

Use Python 3.10+ with PERFITRSI on the import path. The module uses only the
standard library and has no persistent state, network calls or rollout actions.
One call compares two frozen learners on **one** held-out panel.

```python
from tools.meta_gate import evaluate

# Synthetic example: two fixes apiece in six of ten groups, no losses.
parent = [0] * 100
candidate = [int(i < 60 and i % 10 < 2) for i in range(100)]
groups = [f"source-{i // 10}" for i in range(100)]
report = evaluate(parent, candidate, groups)
assert report["decision"] == "replicate"
assert report["p_value"] == 1 / 64
assert report["production_authorized"] is False
```

## Freeze before scoring

The caller must record the parent, candidate, training data, seeds, budgets,
scorer, group definition, panel manifests, gate revision and stopping rule
before revealing outcomes. Use the same tasks in the same order for both
arms. Verify unique IDs, complete coverage and a common scoring protocol.
Keep related tasks together in one independent group (e.g. one repository).
Do not split groups to increase support, drop failures, or tune on the panel.

Reserve at most **three** scored comparisons in the family, including
replications. Each uses a fresh panel with no shared tasks or dependence
groups across panels or with training and selection. Count every look,
including holds. Do not pool rounds, restart the budget after a hold, or
screen several candidates against the same outcomes. NOX must track these
constraints: the three lists contain no task IDs, provenance or round history.
Hold upstream if any condition cannot be verified.

## Fixed decision rule

Inputs are nonempty equal-length lists. Hits must be integer 0 or 1, not
booleans or floats. Group IDs are case-sensitive nonempty strings without
leading or trailing whitespace. Invalid input returns `hold` with
`["invalid_input"]`, zero counts and both p-values set to 1 as sentinels.

For valid input, all rules must pass; `blockers` lists every failure:

| Requirement | Blocker |
| --- | --- |
| At least 100 paired tasks | `insufficient_cases` |
| At least 10 groups | `insufficient_groups` |
| At least 5 tasks in every group | `insufficient_group_support` |
| At least 10 changed task outcomes | `insufficient_discordant_pairs` |
| More wins (0 to 1) than losses (1 to 0) | `no_net_gain` |
| No previously solved task lost, even in an improving group | `losses` |
| Worst group hit-rate change at least zero | `worst_group_regression` |
| Bonferroni-adjusted p-value at most 0.05 | `not_significant` |

The support floors are policy safeguards, not power guarantees. For each
group, subtract losses from wins. Divide by its task count for the hit-rate
change; `worst_group_delta` is the minimum of these changes. The worst-group
veto is reported separately even though zero task losses implies it passes.

For inference, count positive and negative group totals as W and L, excluding
net ties. Each group gets one vote regardless of size. Under the null that
independent non-tied group signs favor the candidate with probability at most
1/2, the one-sided exact sign test uses
`p_value = P[Binomial(W + L, 1/2) >= W]` (1 if all tied).
`adjusted_p_value = min(1, 3 * p_value)`; decisions use exact fractions
before reporting floats. Five unanimous winning groups fail (3/32); six
pass significance (3/64) if the other safeguards also pass. This tests
direction across groups, not mean task accuracy or future absence of harm.

`hold` keeps the parent. `replicate` only requests independent confirmation
of the same frozen comparison if budget remains. Even a final pass cannot
promote a learner. `production_authorized` is always false.

Test from PERFITRSI:
`python3 -B -m unittest discover -s tests -p test_meta_gate.py -v`.

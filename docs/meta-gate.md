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

## Three-generation evidence audit

For a new Form D study use the [bound journal interface](replication-preflight.md#bound-journal-for-a-future-custodian).
It requires separate commitments to inventory and prior exposure throughout
the campaign. The general journal described here cannot supply that status.

`tools/replication.py` consumes a registered plan and a journal. Run
`python3 -B -m unittest discover -s tests -p test_replication.py` for a
synthetic schema example. It calls the unchanged paired gate. It cannot
authorize execution, promote a learner, or establish L5.

Before any outcomes are seen, lock the starting solver, learner identity,
objective, evaluator, gate file, cost meter, per-seed budget, at least three
seeds, training data and six independent panels. Each generation compares
a different frozen parent and challenger, with one primary panel and one
independent replication. Register all three comparisons up front. The same
comparison cannot restart after a hold. Every seed must pass on each panel.
Each comparison uses two of its three allowed looks. A second bound applies
the exact sign test across all six panels at 0.05/6. All seeds see the same
cases and cannot increase sample size. For each panel position, the net gains
per case per unit of candidate cost must rise over all three generations.
Search, fitting, evaluation and retry costs are included.

The three identifiers per row are case, dependence group and source digest.
Panel open and close times refer to independent evaluation service access,
not the source disclosure dates. For every freeze, declare the read graph
in topological order including all summaries. Roots are the prior learner,
training sources, training manifest, objective and common start model. The
last node must bind the child to the parent and training manifest. Audit
rejects undeclared upstream nodes and links to reserved sources.

`register` creates a local journal exclusively. `record` takes the independently
retained current head, locks the journal and appends before judging a score.
Retain the new head after each call, including failures. Filesystem locking
cannot prevent a rollback of both journal and head, fabrication of a read
log or separate journals. External custody must authenticate the receipts,
reviewers, metering, provenance and the single authorized history. This
module verifies structural consistency only.

Each trial must carry the canonical content digest computed by
`trial_receipt(event, role, trial)`. It covers the score envelope (including
panel, reviewer, family and previous head), arm configuration, seed, hits and
all cost fields. Older opaque IDs cannot satisfy this rule. Anyone can compute
a digest. The independent reviewer still has to authenticate the evidence.
The audit reports exact net gain per case per cost unit by seed and panel
position. Version 2 requires strict growth for every paired seed as well as
the aggregate. A tie or decline blocks succession. The gate digest binds both
the campaign implementation and the paired gate. Retain the old revision
for historical journals. Register future studies before accessing their panels.

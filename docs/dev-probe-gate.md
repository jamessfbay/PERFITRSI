# FinQA paired gate (DEV only)

Run `python3 tools/dev_probe_gate.py` (Python 3.11+, standard library) from
PERFITRSI. Send one JSON object on stdin and read one JSON object on stdout.
The gate evaluates already scored evidence. It never calls NOX, changes state,
persists a decision, or authorizes production.

```json
{
  "state": {
    "active": {"available_total":"adaptive","none":"adaptive","single":"adaptive","pair":"adaptive","dense_context":"adaptive","dense":"adaptive"},
    "ancestors": [], "trial": null, "denied": []
  },
  "trial": null,
  "rows": [{"scope":"single","arms":[0,0,0]}]
}
```

- Use the pre-advance NOX state. Ancestors are policies; denied entries are
  lowercase SHA-256 hex keys of sorted, compact JSON policies. Optional
  `blocked_actions` contains scope/action pairs.
- The top-level trial is null or `{"phase":"shadow","scope":"single","policy":...}`
  with a full policy like `active`. Phase is `shadow` or `canary`. Actions are
  `adaptive`, `keep`, `lead`, `total`, `lexical`, or `adjacent`.
- Each row has a policy scope and three integer bits in **active, challenger,
  parent** order. Optional judge `hits` maps all six actions to integer bits.

Exit 0 returns `result`, `comparison` (active vs challenger), `parent_check`
(parent vs active), `uncertainty`, `dev_only: true`, and `production_authorized: false`.
Both comparisons contain `cases`, `baseline_hits`, `candidate_hits`, `fixed`, and `lost`.
Under `uncertainty`, each comparison has `discordant`, `hit_rate_delta`
((fixed - lost) / cases, null for no cases), and `sign_p_two_sided` (exact paired
sign test, 1 for no changes). This describes a fixed panel of independent pairs;
it does not adjust for repeated looks or affect the verdict.

Decision order: `rolled_back` on any loss to an existing parent, `collecting`
without a trial, `rejected_regression` on any challenger loss, `insufficient`
below 100 cases or without the trial scope, then `no_gain` without fixes.
Otherwise shadow returns `canary_scheduled` and canary returns `promoted_dev`.
A denied canary at that last step or malformed input returns `{"error":"..."}`
and exits 2.

Test: `python3 -B -m unittest discover -s tests -p test_dev_probe_gate.py -v`.

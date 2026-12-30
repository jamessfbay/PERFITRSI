# Development transfer gate

Run `python3 tools/transfer_gate.py` with Python 3.11+ (standard library only).
The gate reads one scored FinQA or SWE retrieval panel from stdin, writes one
JSON object to stdout and changes no state. It never authorizes production.

```json
{
  "rows": [
    {"id":"q1","group":"g1","hits":{"baseline":0,"lexical":0,"structure":0,"hybrid":1,"coverage":0}}
  ],
  "active":"lexical",
  "candidate":"hybrid",
  "parent":null,
  "phase":"shadow"
}
```

All fields are required. IDs and groups are opaque nonempty strings; IDs must
be unique within the panel. Each hit is an integer 0 or 1. Arm names are the
five hit keys above. Only candidate and parent may be null. Phase is
`shadow` or `canary`. Invalid input returns `{"error":"..."}` and exit 2.

On success (exit 0), `comparison` measures active vs candidate and
`parent_check` measures parent vs active. Null arms default to active for
these counts. Each reports `cases`, `baseline_hits` (left), `candidate_hits`
(right), `fixed` (0 to 1) and `lost` (1 to 0). Under `uncertainty`, each
comparison name maps to `sign_p_two_sided` (exact paired sign test excluding
ties, 1 with no changes) and `winning_groups` (number of distinct groups
with at least one fix). Neither statistic affects the decision.

The first matching rule sets `result`:

1. Any active loss against a parent: `rolled_back`.
2. Null candidate: `collecting`.
3. Any candidate loss against active: `rejected_regression`.
4. Fewer than 100 cases or two distinct groups: `insufficient` (as above).
5. Zero fixes: `no_gain`.
6. Shadow: `canary_scheduled`. Canary: `promoted_dev`.

Test: `python3 -B -m unittest discover -s tests -p test_transfer_gate.py -v`.

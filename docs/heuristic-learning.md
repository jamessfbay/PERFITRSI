# Learning a shadow routing policy

The optional Python 3.10+ adapter learns an ordered list of categorical rules. It
does not call a model, select new tools, edit permissions or activate releases.
The Rust runtime and host remain responsible for independent evaluation, approval,
rollout and rollback of any real strategy. Use the adapter only on replayable,
fully observed outcomes. A bandit log with a reward for just the chosen action
is insufficient. Never impute the rewards of missing actions.

## Run a stream

From this checkout:

```sh
PYTHONPATH=src python3 -m perfit_rsi.stream ./shadow.sqlite < batch.json
```

Example first batch:

```json
{
  "config": {
    "domain": "routing", "revision": "feature-and-scorer-v1",
    "actions": ["default","fast"], "baseline": "default",
    "window": 3, "support": 2
  },
  "batch_id": "week-1", "parent": null,
  "rows": [
    {"id":"job-1","block":"site-A","features":{"format":"html"},
     "scores":{"default":0,"fast":1},"costs":{"default":5,"fast":4}},
    {"id":"job-2","block":"site-B","features":{"format":"pdf"},
     "scores":{"default":1,"fast":1},"costs":{"default":7,"fast":7}}
  ]
}
```

Use one private SQLite file per stream. Pass the previous receipt's digest as
parent, not its policy digest. Replay the exact request after a lost response.
Conflicting IDs, stale parents, contract changes and reusing a block or sample ID
are rejected transactionally. Only the last window of batches contributes training
examples; the file retains earlier observations and consumed keys. Use opaque IDs
and derived, non-sensitive features. Protect the file and its backups. Hashes are
consistency checks, not signatures. Supply batches in settlement order; this
adapter cannot establish data provenance or detect future leakage in features.

1. Collect the first batch. Scores are better when higher; costs when lower.
   Use nonnegative fixed-point integers up to 1 billion and at most 32 actions.
2. From prior batches enumerate default, one-feature and two-feature rules. Rank
   by total gain, savings, simplicity, then coverage. Limit supported feature
   values to 256 and attempts to five. A rule can cover only examples unassigned
   by earlier rules. Any per-case score loss or cost overrun vetoes the change.
3. Validate each addition against its parent on the incoming batch. A challenger
   must also improve on the current shadow champion with at least support changed
   observations. It then waits for the next disjoint batch. The minimum is a
   guard against tiny changes, not a statistical confidence test.
4. Confirm on fresh outcomes or discard. Continually compare the champion
   with the immutable baseline. A loss or cost overrun returns the *shadow*
   policy to baseline before any further search. "hold" keeps the incumbent.
   A duplicate request returns its historical receipt, not the current state.

For one-shot research, use `PYTHONPATH=src python3 -m perfit_rsi.learning`
with a JSON object on stdin containing domain, actions, baseline, support,
train and validation (two arrays of the same observation schema). This does
not implement the stream's independent confirmation step. Use
`learning.route(policy, features, allowed)` for a suggestion in a trusted
offline evaluator only. Unknown action sets fail closed. Use the existing
study/registry path with an independently frozen roster before considering release.

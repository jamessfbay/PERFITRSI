# Full Git path gate (development only)

Run `python3 tools/path_gate.py` from PERFITRSI (Python 3.11+, standard library).
Send one JSON object on stdin. The gate uses precomputed full-path hits only.
It does not inspect repositories, execute repairs, or start a canary.

```json
{
  "rows": [
    {"id":"case/1","group":"owner/repo","hits":{"explicit":0,"frequency":0,"lexical":0,"structure":1,"hybrid":0},"scorable":true}
  ],
  "candidate":"structure"
}
```

Use exactly these fields. Choose `structure` or `hybrid`. IDs and repository
groups are nonblank strings. IDs must be unique across the panel. Hits are
integer bits, and `scorable` is boolean. Unscorable rows still count toward
cases and distinct repos, but all five arms score zero on those rows.

Exit 0 writes one JSON object with `decision`, `blockers`, `candidate`, `cases`,
`repos`, `unscorable`, `comparisons`, `dev_only: true` and `production_authorized: false`.
Each comparison (explicit, frequency, lexical) reports `cases`, `baseline_hits`,
`candidate_hits`, `fixed` (0 to 1), `lost` (1 to 0), `net` (fixed minus lost)
and `winning_groups` (repos with positive net against that baseline).

`eligible_for_canary` requires at least 100 cases and 10 repos, plus positive
net, zero losses and at least two winning groups **against each baseline**.
Otherwise the decision is `hold` with all failed checks in `blockers`.
Invalid input, including duplicate JSON keys, returns `{"error":"..."}` and exit 2.

Test: `python3 -B -m unittest discover -s tests -p test_path_gate.py -v`.

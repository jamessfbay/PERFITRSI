# Which metrics can support a 10–50× improvement?

Research snapshot, December 27, 2026. In the six-chain replay, PERFITRSI 0.5.0 requested 178,439 binary scores and BranchCert Σ+H requested 251,117.25 on average, a ratio of 1.41×. Screening complete tables from the same in-memory JSON took 0.5937 ms in PERFITRSI, 10.6241 ms through the official BranchCert function and 2.0122 ms in the optimized Python comparison. Those timing ratios were 17.90× and 3.39×. [Query records](RSI_QUERY_COST.json) · [Version 0.5.0 timings](RSI_SCREEN_BENCHMARK.json)

## Recent research

| Study | Published finding | Implication for this project |
| --- | --- | --- |
| BranchCert, revised December 18, 2026 | Sequential confidence bounds control errors as tasks from a fixed set are read in random order. Earlier paid scores improve predictions in subsequent rounds. Σ+H read about 19.4% of the tables on the six main chains. | Freeze the versions, task order and scorer. Start each chain with an empty cache and count both new scores and host requests. [Paper](https://arxiv.org/abs/2611.41181v2) |
| Titrate, December 24, 2026 | The evaluator sets a score tolerance and calibrates a stopping rule with historical agent records. At a tolerance of four percentage points, reported coverage ranged from 91% to 97% on random splits across six benchmarks. | An approximate score estimator would need out-of-sample coverage, false-acceptance and missed-acceptance measurements. The current interface promises an exact decision on a fixed table. [Paper](https://arxiv.org/abs/2612.40453v1) |
| EquiCert, revised December 24, 2026 | When a maintainer retains outputs, equal canonical answers can share a deterministic regrade. The authors reported 88.9%–92.4% fewer judge calls on PlatinumBench. | A host that can demonstrate per-task answer equality could benchmark regrading savings. The public BranchCert tables contain success bits. Correct answers from different versions can still differ. [Paper](https://arxiv.org/abs/2612.33486v2) |
| RSIBench, December 24, 2026 | Seven models revised their harnesses with model weights frozen, across 100 tasks. The final Opus 5 harness improved its overall held-out score by 8.33 percentage points. | A frozen table measures screening throughput. Measuring a host's task-solving gains requires evaluating the initial and final policies on independent tasks. [Paper](https://arxiv.org/abs/2612.41450v1) |

## A reproducible lower bound on first reads

Under the 0.5.0 binary score interface, every unread cell could independently take either value. The algorithm learns values by requesting cells. Each chain starts with an empty cache and previously read cells may be reused for the same frozen version. The host requires the first qualifying candidate in the recorded order, c0 through c7. Every one of the 48 decisions must hold for all completions of the table. An error allowance, approximate scores, abstention or evidence of identical answers across versions changes these assumptions.

Consider a group with n tasks and a minimum of T successes. Even with the parent total and T supplied for free, a certificate of failure requires at least max(0, n − T + 1) observed failures. With fewer, the unread cells could all be successes and the candidate could still pass. Both groups must pass, so for each failed candidate use the cheaper of the genuinely failing groups. This gives the algorithm the most favorable possible order for discovering those failures.

Count failed candidates up to the first qualifier, or all failures when no one qualifies. Exclude versions that ever appear as parents or appear more than once as candidates across the six chains. The remaining counts can be summed because they refer to distinct versions. Charge zero for reading the parent and for proving that the winner qualifies. The reproduction script checks the upstream file fingerprints and the published adoption path. [Pinned data](https://github.com/ZenAlexa/pay-once-certify-every-round/tree/fb1c9c1897dcd2ec8a951029291c674380f4cbc2/artifacts/results/sigma-chain) · [Lower-bound script](scripts/exact_read_lower_bound.py)

| Chain | Candidates included | Minimum new scores |
| --- | ---: | ---: |
| s01 | 57 | 17,100 |
| s02 | 64 | 19,060 |
| s03 | 62 | 14,446 |
| s04 | 59 | 12,429 |
| s05 | 55 | 11,954 |
| s06 | 59 | 7,046 |
| **Total** | **356** | **82,035** |

A tenfold reduction relative to the published Σ+H mean would allow at most 25,111.725 reads. The **optimistic ceiling on this data is 251,117.25 / 82,035 ≈ 3.06×** for exact first-qualifier retrieval. Even if any qualifier is acceptable, the 41 rounds with no qualifying candidate require at least 74,062 reads, an upper limit of 3.39×. Attainability of either ceiling is an open question.

```sh
python3 scripts/exact_read_lower_bound.py /tmp/perfit-screen-cache
```

## Two testable optimizations

Version 0.5.0 waited for an individual host response after each score request. Suppose the current candidate needs at least a more successes to pass or b more failures to be ruled out. The next min(a,b) positions in the fixed read order must be examined. Send this prefix as a batch, respecting the remaining budget and known cells. Compare selected candidates, paid cells and early termination with the serial implementation on the same host. Host round trips can be counted directly. Actual model costs depend on the host's batching and billing.

For archived scores, compute group success counts and baseline differences once and reuse them for multiple integer thresholds. Measure cold-start preparation and later queries separately. Give each comparison implementation the same opportunity to cache and preprocess, and report single-query or small-batch cases that see little benefit.

A 10–50× benchmark claim needs the metric, platform, absolute measurements for both methods, output equivalence and one-time costs. Host requests, CPU time for stored scores, new model scores and independent held-out accuracy each measure a different outcome.

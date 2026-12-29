# Model cost at fixed quality

## Decision

For a separate test without historical scores, see the [input-only routing experiment](INPUT_ROUTING.md). It uses typed operations and reports local model token usage. The estimates below cover OpenPhysics with historical grades.

Keep the new policy opt-in for recurring tasks with an independent checker and frozen results from an earlier model. In an exploratory [50-task replay](COST_REPLAY.json) the conditional policy cost **$2,396.45**, 50.66% below the $4,857.30 GPT-6.3 Astra reference. Three scores increased, 47 tied and no milestone declined. The policy used existing GPT-6.2 Astra results as task requirements. It was selected after inspecting this panel, including the failures. There is no independent confirmation on new tasks or a paid deployment.

| Policy on the same 50 tasks | Attempts | Mean points | L3+ | L4 | Tasks losing score or level | Estimated USD | Savings vs direct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct GPT-6.3 Astra | 50 | 54.5127 | 41 | 21 | 0 | 4,857.30 | — |
| Stop only at L4 with 100 points | 136 | 54.6077 | 41 | 21 | 0 | 6,483.05 | −33.47% |
| GPT-6.2 Astra floors | 95 | 53.9958 | 41 | 20 | 1 | 2,538.94 | 47.73% |
| GPT-6.2 Astra floors and conditional escalation | 89 | 54.6077 | 41 | 21 | 0 | 2,396.45 | 50.66% |
| Switch the floors to GPT-6.2 Sol | 83 | 52.8117 | 39 | 19 | 9 | 1,568.51 | 67.71% |
| Hindsight only, GPT-6.3 Astra floors without conditional escalation | 96 | 54.6077 | 41 | 21 | 0 | 2,661.86 | 45.20% |

The final row uses the very results being predicted. It is a diagnostic for that specific chain and cannot serve as a prospective estimate. The other cascades use the same three archived systems in order, DeepSeek V4.1 Flash (1214), the site's Opus 5.6 configuration including its fallback runs, and GPT-6.3 Astra. All consumed attempts, including invalid attempts, count toward cost. Scores come from independent checker records. The successful route used 50, 27 and 12 attempts respectively. Longer sequential runs can increase latency.

**How it works.** Freeze a score and level for each task before asking for new observations. Stop once both thresholds hold. When the first valid result misses the required level by exactly one and the effective score floor is below full scale, skip the middle stage and go directly to the final model. This rule was motivated by the loss on `physics-algebra-tensor-rank`. The intermediate result beat the older reference there but fell short of the new one. The strategy avoids eight middle attempts and adds two final attempts on this panel. It uses no task-name exceptions. A previous score cannot guarantee the current reference score.

**Sensitivity.** Half the reference cost is $2,428.65. Additional fees above $32.20 erase the margin. Holding the selected policy fixed and omitting one task at a time gave savings of 49.29–53.08%. Thirteen of the 50 subsets fell below target. This is a sensitivity check, without refitting or an independent test split. The Sol substitution failed on nine tasks despite meeting all 50 historical thresholds. The [machine-readable report](COST_REPLAY.json) lists losses and the selected route's per-task attempts, costs and deltas.

**Scope of spending.** The estimate assumes prior grades already exist. Buying those GPT-6.2 Astra runs at snapshot prices adds $4,245.98 for a first-pass total of $6,642.43. Measuring a new reference arm also incurs cost. The replay used archived records and made no paid calls. Costs exclude checking, infrastructure, orchestration and policy search. They are list-price estimates under the [OpenPhysics protocol](OPENPHYSICS.md). The public panel lacks repeated draws for these stages. Shared fallback observations make comparisons correlated.

## Why the distinction matters

* [RouterWorld](https://arxiv.org/abs/2610.26511) studies the difference between full observation and partial feedback. Here, each incremental request can see only prior observations available along its path. The replay script also checks the selected evidence against a separate full-matrix replay.
* [Compositional conformal risk control](https://arxiv.org/abs/2611.11114) separates policy selection and certification. Our gate checks observed paired losses and total spend. It supplies no conformal guarantee. Freeze the rule, grade source, execution manifest and budget, then evaluate on an untouched population with a separate confirmation run. Retain normal release review.
* Without prior grades, one conservative shortcut is to stop only at the maximum level and score. Even free access to all 21 eligible alternatives would find that maximum on just 12 tasks, avoiding at most 9.59% of reference spending under this particular stop rule. The reference already had 99.16% cached input tokens by volume. Neither observation bounds other strategies.
* [OpenAI's Astra pricing](https://developers.openai.com/api/docs/models/gpt-6.3-astra) lists half-price Batch processing for eligible requests. The [Batch guide](https://developers.openai.com/api/docs/guides/batch) specifies a 24-hour window. We applied no hypothetical discount to these interactive six-hour runs.

## Host integration

```sh
cargo build --release --locked
target/release/rsi cascade-panel examples/cascade-panel.json
python3 scripts/benchmark_cost.py "$PWD/target/release/rsi" --fetch --check
```

Omit `--fetch` after downloading the pinned data. The [example](examples/cascade-panel.json) uses a placeholder digest. To run just one policy, pass its `routing` object and stages to [`rsi cascade`](OPENPHYSICS.md#host-contract) without a panel. Both modes support these fields.

* `routing.floors` must cover every task exactly once. Specify `level` from 0 to 4 and `score_ppm` from 0 to 1,000,000. Each component can only tighten its corresponding global minimum. The policy digest binds the complete map. Missing grades require a separate predeclared route.
* `routing.direct_on_near_miss` defaults to false. Enable only with floors and without `preserve_both` or `refine_from_level`. A skipped stage incurs no charge and is forbidden in a plan's observed path. Exhaustion can still return `reached: false`. Require a complete response and verify the intended acceptance thresholds before using any result.

### Shared experiments

Use `cascade-panel` for 2–32 policies on one frozen population. Set `sampling` to `shared_draw` only when each task and stage corresponds to the exact same independent computation in every policy. Bind tenant, project, snapshot, model revisions, inputs, tool state, checker, seed and pricing in the host's `execution_sha256`. Use different stage names for distinct computations and separate panels for independent draws, mutable histories or private scopes. A single observation provides one sample even if many policies consume it.

1. Persist `panel_sha256` and use only top-level `next` for dispatch. Reject a changed binding. Enforce host authorization and budget. Deduplicate by `request_id`, including retries after a lost reply.
2. Append `{"request_id":"…","observation":{…}}` to `results` for each verified receipt. The observation uses the usual [cascade fields](OPENPHYSICS.md#host-contract). Resubmit the document. The planner checks request identity and evidence uniqueness. The host remains responsible for signature checks and truthful costs.
3. Wait for `complete`. Each `comparisons` entry compares the candidate's full standalone expense against the named reference. `observed_half_cost_without_loss` requires a positive reference cost, valid final results, no lower score or level on any task and cost at most half. This descriptive flag cannot grant production approval. Incomplete panels have no comparisons.
4. Track shared evaluation spend separately. `cost_micros` counts each physical attempt once. `separate_cost_micros` sums each policy's prefix costs. `shared_saves_half` compares only those two numbers.

The [six preexisting policies](ROUTING_REPLAY.json) would consume 542 attempts at $25,468.31 if each prefix were billed separately. Sharing identical draws required 249 attempts at $7,320.94, a **71.25% reduction in comparison cost**. All 300 selected outcomes matched standalone replay, including policies that lost quality. A host that already deduplicates these observations would see no additional savings.

[OpenRSI Foundation snapshot](https://github.com/OpenRSI-Foundation/openrsi-physics/tree/6427ba6bc9e1565af57e9a21c46ebc1f227004b3/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changes include filtering, conditional routing, regrouping and cost comparisons. This attribution covers the derived records. No models were trained.

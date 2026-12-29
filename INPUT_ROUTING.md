# Model usage without historical grades

A host with a precise task contract can bypass inference for some inputs. `rsi exact-route` checks the declared grammar, computes the result locally when possible and returns a list of model requests for everything else. It never reads a prior score. Free-form questions still need the host's regular model.

## Results

On the selected external mix the route saved **78.21% of model tokens**, with zero correct-to-wrong changes. The six-subject balanced sensitivity panel saved **64.17%**. All 100 newly generated cases were resolved locally. This result is specific to the supported contracts, chosen task mix and measured local reference. It establishes no 50% saving on free-form work, on the OpenPhysics panel or against a frontier model.

| Cohort | Direct correct | Routed correct | Fixes | Overrides | Calls, direct → routed | Tokens, direct → routed | Token savings |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BBH, 80% structured | 91/300 | 275/300 | 184 | 0 | 300 → 60 | 182,967 → 39,868 | 78.21% |
| BBH, 30 per subject | 65/180 | 155/180 | 90 | 0 | 180 → 60 | 111,267 → 39,868 | 64.17% |
| Fresh structured cases | 19/100 | 100/100 | 81 | 0 | 100 → 0 | 62,421 → 0 | 100% |

The 180 balanced cases overlap the 300 external cases. The experiment made 400 local reference calls in total and reused the same response for every fallback. The routed costs are attributable model usage for that fixed draw. There was no paid cloud run. Local parser CPU, infrastructure and the cost of collecting reference evidence are excluded from the candidate token count.

| External subject | Direct correct | Routed correct | Calls avoided |
| --- | ---: | ---: | ---: |
| Boolean expressions | 40/60 | 60/60 | 60 |
| Arithmetic | 3/60 | 60/60 | 60 |
| Bracket completion | 1/60 | 60/60 | 60 |
| Word sorting | 12/60 | 60/60 | 60 |
| Causal judgement | 14/30 | 14/30 | 0 |
| Sports understanding | 21/30 | 21/30 | 0 |

All 340 exact outputs matched their task targets. The remaining 60 questions were deferred and account for all 25 routed errors. This is a weak single-pass local baseline under strict string scoring. Fifteen BBH and twelve fresh reference answers reached the 160-token limit. They stayed in the denominator. There was no extra reasoning retry. Future runs with different models, budgets, task mixes or independent fallback draws can differ.

**Cost sensitivity.** On BBH the reference used 178,334 prompt and 4,633 completion tokens. The routed policy retained 39,746 and 122 respectively. This reduces each component by more than half at the observed counts. Any fixed positive linear token prices therefore also yield over 50% savings. This statement excludes nonlinear pricing, cache discounts, fixed overhead and tool charges. At five times the price for completion tokens, the reduction is 79.97%. The model's chat template contributes substantial repeated prompt text. Making the first 512 prompt tokens of every request free at equal token rates leaves savings of 68.85% on the primary panel and 52.12% on the balanced subset. These are price scenarios. No invoice was measured.

**Integrity.** The router received only contract-tagged inputs and opaque identifiers. Inference started after the local plan was fixed. The raw prediction file was hashed before scoring, with SHA-256 `40cb0d851332acc1464d1f13de5b45365b1e692343ba965ff3ffdd6acce77388`. The replay script verified that the frozen plan was unchanged and all 400 records were present. The [test plan](BLIND_PROTOCOL.md) defines the pass conditions. This report makes no claim of zero population risk.

## When to use this

Use this path when the host knows what the operation means before execution. For example, a billing application may send a checked integer expression for an invoice subtotal, then ask its model to compose the customer reply. Keep policy, currency rounding, time-sensitive facts and authorization in the host. The router has no natural-language classifier. A misdeclared operation can produce the wrong answer.

| Host contract | Local computation | Examples that defer |
| --- | --- | --- |
| `integer/v1` | Signed 128-bit integer expressions with parentheses, unary minus, multiplication, addition, subtraction and optional final `=` | Division, decimals, overflow, trailing text |
| `boolean/v1` | `True`, `False`, parentheses, `not`, `and`, `or` and optional final `is`, in that precedence order | Unknown symbols or incomplete expressions |
| `brackets/v1` | Missing closing sequence for a well-nested prefix using `()[]{}<>`. Closed inputs need an empty suffix | Mismatched closers, non-bracket text |
| `ascii-sort/v1` | Sort whitespace-separated lowercase ASCII tokens, allowing apostrophes, hyphens and ampersands, by raw byte order. Preserve duplicates | Locale-sensitive collation, capitals, digits |
| Other contracts | Use the existing fallback | All requests |

Local evaluation requires a nonempty trimmed ASCII payload up to 4,096 bytes. The expression parser defers beyond depth 64. Inputs are parsed as data. There is no code execution or remote call in the router.

```sh
cargo build --release --locked
target/release/rsi exact-route examples/exact-route.json
```

1. Bind the tenant, project and run to `session_id`. Replace the [example](examples/exact-route.json) manifest placeholder with the lowercase SHA-256 of your execution configuration, including trusted contract mapping, model revision, prompt, checker and decoding settings. Pass 1 to 10,000 uniquely named tasks. Only `input` and `contract` are accepted per task.
2. Persist `plan_sha256` and the matching input roster. Consume `answered` as local computations. Send only `next` to the existing fallback adapter using the original prompt. Reconcile unknown outcomes and deduplicate retries by `request_id`. The same request must keep the same inputs and configuration. A change in binding produces a new identity.
3. The host remains responsible for authorizing calls and validating receipts. The planner does not dispatch jobs or confer release approval. Do not present a shared fallback result as two independent observations.

For a paired deployment review, add the following fields to the existing gate policy. This is a separate production control. The blind experiment used its own frozen protocol.

```json
{
  "min_cost_reduction_bps": 5000,
  "measurement": {"max_case_loss_ppm": 0}
}
```

Supply consistent `cost` units including every probe and fallback. The candidate's total must be at most half the positive reference total. Missing costs block review. The comparison uses exact totals before display rounding. The optional minimum ranges from 1 to 10,000 basis points. The check preserves existing quality, statistical and evidence requirements. A quality tie alone cannot promote a cost-saving policy.

## Audit without running a model

```sh
python3 scripts/audit_blind.py "$PWD/target/release/rsi" --fetch
python3 scripts/audit_blind.py "$PWD/target/release/rsi" --prompt 1 --completion 5
python3 scripts/audit_blind.py "$PWD/target/release/rsi" --free-prefix 512
```

The first command checks the six public file digests, regenerates the fresh tasks, recomputes the Rust plan and local grades, verifies shared fallback outcomes, and checks every panel total. The two additional commands illustrate a different token price ratio and a hypothetical free prompt prefix. Supply nonnegative integer weights in common units. These calculations do not verify a provider bill or independently reproduce reference answers. The [report](BLIND_RESULTS.json) publishes per-case correctness (`a` for direct and `b` for routed), local coverage, token counts and hashes. It omits prompts, model answers and credentials.

## Repeat the inference experiment

The [protocol and router](https://github.com/jamessfbay/PERFITRSI/commit/32db4dc535c8ed2aa395ced8d922f0f8e7634be4) were committed locally before drawing seed `1931ba24c316ae6fb476255641639dcb`. Only the two excluded format examples per subject were inspected with their labels before the test. The label-bearing files and generated keys are under experimenter control. This provides procedural separation of selection and scoring. It does not establish that a model never saw public questions during pretraining.

The run used [Ministral 3 3B Instruct 2512 Q4_K_M](https://huggingface.co/mistralai/Ministral-3-3B-Instruct-2512-GGUF/tree/eb599d408350ea2bb60452cb86be7c7b2fc28227) and llama-server build 10964. Use the pinned GGUF as `MODEL`, a fresh cache directory and a private local server. Verify the server is running exactly that file. The script checks the local file digest and trusts the server mapping.

```sh
umask 077
mkdir -p target/blind
openssl rand -hex 24 > target/blind/local.key
llama-server -m "$MODEL" --host 127.0.0.1 --port 18546 \
  --api-key-file target/blind/local.key --no-webui -np 1 -c 4096 --cache-ram 0
```

In another terminal, use the same `MODEL` path. To sample a new cohort, obtain a new seed with `python3 scripts/benchmark_blind.py "$BIN" seed`. Changing the seed can resample public questions. Use disjoint source sets for independent confirmation.

```sh
BIN="$PWD/target/release/rsi"
SEED=1931ba24c316ae6fb476255641639dcb
python3 scripts/benchmark_blind.py "$BIN" collect --fetch --seed "$SEED" --model "$MODEL"
# Record the prediction_sha256 printed by collect before scoring.
python3 scripts/benchmark_blind.py "$BIN" score --seed "$SEED" --sha256 "$PREDICTION_SHA256"
```

Collection resumes a matching local file. Use a clean directory for a new inference run. The same greedy configuration can produce different completions on another backend or hardware. Source attribution and task details are in [BIG-Bench Hard](https://github.com/suzgunmirac/BIG-Bench-Hard/tree/9ee07bd481feebf959a6b59d61ea57bdcf30964d) and the [frozen test plan](BLIND_PROTOCOL.md).

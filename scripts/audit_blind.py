"""Recompute an input-only report without a model. Never dispatch or approve a release."""
import argparse
import json
from pathlib import Path

from benchmark_blind import (
    FILES, MODEL, ROOT, SOURCE, check, dataset, route, summary, verified_native,
)


def price(rows, prompt_weight, completion_weight, free_prefix=0):
    """Integer weights use a common unit. A hypothetical free prefix is per call."""
    check(all(type(n) is int and n >= 0 for n in (prompt_weight, completion_weight, free_prefix))
          and prompt_weight + completion_weight > 0, "invalid weights or prefix")
    total = routed = 0
    for item in rows:
        cost = (max(0, item["prompt"] - free_prefix) * prompt_weight
                + item["completion"] * completion_weight)
        total += cost
        if not item["local"]:
            routed += cost
    return dict(total_units=total, routed_units=routed,
                saved_pct=round(100 * (1 - routed / total), 4) if total else None,
                price_test_met=total > 0 and 2 * routed <= total)


def verify(binary, report, root, fetch, weights):
    check(report["source"] == SOURCE and report["model"] == MODEL, "source or model changed")
    seed = report["seed"]
    inputs = dataset(root, seed, fetch=fetch)
    plan, local = route(binary, inputs, seed)
    check(plan == report["plan_sha256"], "different routing plan")
    records = report["records"]
    check(records.keys() == inputs.keys(), "incomplete cohort")
    labels = dataset(root, seed, labels=True)
    for key, row in records.items():
        check(all(type(row[field]) is bool for field in ["a", "b", "local"]), "invalid outcome")
        check(type(row["prompt"]) is int and row["prompt"] > 0
              and type(row["completion"]) is int and 0 <= row["completion"] <= 160, "invalid usage")
        check(row["local"] == (key in local), "different local coverage")
        if key in local:
            def norm(answer):
                split = answer.lower().split()
                return "".join(split) if "/dyck_languages/" in key else " ".join(split)
            check(row["b"] == (norm(local[key]) == norm(labels[key])), "wrong local grade")
        else:
            check(row["a"] == row["b"], "fallback must share one observation")

    panels = {name: [r for k, r in records.items() if k.startswith(name + "/")]
              for name in ["bbh", "fresh"] + sorted({k.rsplit("/", 1)[0] for k in inputs})}
    panels["balanced"] = []
    for subject in FILES:
        keys = [k for k in inputs if k.startswith(f"bbh/{subject}/")][:30]
        panels["balanced"].extend(records[k] for k in keys)
    check({name: summary(rows) for name, rows in panels.items()} == report["groups"],
          "inconsistent panel totals")
    result = {}
    for name in ["bbh", "balanced", "fresh"]:
        cases = panels[name]
        block = report["groups"][name]
        result[name] = {
            "local_errors": sum(row["local"] and not row["b"] for row in cases),
            "observed_overrides": block["overrides"],
            "half_at_any_positive_token_rates": all(
                2 * block[field][1] <= block[field][0] for field in ["prompt", "completion"]
            ),
            "repriced": price(cases, *weights),
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--root", type=Path, default=ROOT/"target/blind")
    parser.add_argument("--report", type=Path, default=ROOT/"BLIND_RESULTS.json")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--prompt", type=int, default=1)
    parser.add_argument("--completion", type=int, default=1)
    parser.add_argument("--free-prefix", type=int, default=0)
    args = parser.parse_args()
    values = verify(verified_native(args.binary), json.loads(args.report.read_text()),
                    args.root, args.fetch, (args.prompt, args.completion, args.free_prefix))
    print(json.dumps(values, indent=2))

"""Replay cost controls against pinned records. No network unless --fetch is used."""
import argparse
import json
from pathlib import Path
import subprocess

from benchmark_routing import compare
from replay_openphysics import (
    BASE, HASHES, REV, ROOT, SOURCE, fixed, leaderboard, level, load, verified_native,
)


def invoke(binary, op, doc):
    return json.loads(subprocess.check_output(
        [binary, op, "-"], input=json.dumps(doc), text=True))


def measure(binary, cache, fetch):
    site, tasks, runs = (load(k, cache, fetch) for k in ("site", "tasks", "runs"))
    ids, groups, board, _ = leaderboard(site, tasks, runs)
    prior = compare(binary, cache, False)
    paths = prior["routes"]
    lite = {t["id"]: "lite" if t["lite"] else "other" for t in tasks if t["set"] == "full"}
    options = {
        "challenge_all": {"preserve_both": True},
        "refine_L4": {"preserve_both": True, "refine_from_level": 4},
        "lite_first": {"segments": lite, "paths": {"lite": ["ds14", BASE], "other": [BASE]}},
    }
    policies = {name: dict(stages=p["stages"], target_level=p["target"],
                           min_score_ppm=p["floor"] * 10000, routing=options.get(name, {}))
                for name, p in paths.items()}

    def row(task, stage):
        cell = groups[stage, task]
        if len(cell) != 1 or cell[0]["budget_h"] != 6:
            raise ValueError("expected one complete observation")
        return cell[0]

    def floor(task, model):
        item = row(task, model)
        return dict(level=level(item), score_ppm=fixed(item["points"], 10000))

    def observation(task, stage):
        item = row(task, stage)
        return dict(task=task, stage=stage, evidence_id=item["id"],
                    cost_micros=fixed(item["cost"], 1000000), **floor(task, stage))

    def simulate(specs):
        doc = dict(schema="perfit-rsi-cascade-panel/v1", session_id=REV, tasks=ids,
                   policies=specs, results=[], execution_sha256=HASHES["runs"],
                   reference="direct", sampling="shared_draw")
        seen = set()
        for _ in range(65):
            state = invoke(binary, "cascade-panel", doc)
            if state["complete"]:
                break
            for req in state["next"]:
                key = req["task"], req["stage"]
                if key in seen:
                    raise ValueError("duplicate dispatch")
                seen.add(key)
                doc["results"].append(dict(request_id=req["request_id"], observation=observation(*key)))
        if not state["complete"] or len(seen) != state["calls"]:
            raise ValueError("incomplete or inconsistent panel")
        for name, spec in specs.items():
            # Independent full-matrix replay must select identical evidence for every task.
            matrix = [observation(k, s) for s in spec["stages"] for k in ids]
            solo = invoke(binary, "cascade", dict(schema="perfit-rsi-cascade/v1", mode="replay",
                          session_id=REV, tasks=ids, results=matrix, **spec))
            for field in ("policy_sha256", "outcomes", "calls", "cost_micros", "complete"):
                if solo[field] != state["policies"][name][field]:
                    raise ValueError(f"inconsistent result for {name}/{field}")
            if name in paths and paths[name]["policy_sha256"] != solo["policy_sha256"]:
                raise ValueError("original policy changed")
        return state

    shared = simulate(policies)
    routes = dict(direct=policies["direct"])
    chain = ["ds14", "opus56", BASE]
    routes["ceiling"] = dict(stages=chain, target_level=4, min_score_ppm=1000000)
    for name, model in [("prior_62", "astra"), ("hindsight_63", BASE)]:
        routes[name] = dict(stages=chain, target_level=0, min_score_ppm=0,
                            routing=dict(floors={k: floor(k, model) for k in ids}))
    routes["prior_62_direct"] = dict(routes["prior_62"], routing=dict(
        routes["prior_62"]["routing"], direct_on_near_miss=True))
    routes["transfer_sol62"] = dict(stages=chain, target_level=0, min_score_ppm=0,
                                     routing=dict(direct_on_near_miss=True,
                                                  floors={k: floor(k, "sol62") for k in ids}))
    trials = simulate(routes)
    direct = trials["policies"]["direct"]["cost_micros"]
    audit = {}
    for name, result in trials["policies"].items():
        cost = result["cost_micros"]
        audit[name] = dict(calls=result["calls"], stages=result["calls_by_stage"],
                           cost_usd=cost/1e6, saving_pct=round(100*(direct-cost)/direct, 4),
                           points=round(result["mean_score_ppm"]/10000, 6), floors_met=result["reached"],
                           gained=sum(v["score_ppm"] > floor(v["task"], BASE)["score_ppm"]
                                      for v in result["outcomes"]),
                           by_level={str(i):sum(v["level"] >= i for v in result["outcomes"]) for i in (3, 4)},
                           **trials["comparisons"].get(name, {}))
    # Reconstruct each selected prefix independently and account for every probe.
    chosen = trials["policies"]["prior_62_direct"]
    cases = []
    for outcome in chosen["outcomes"]:
        k = outcome["task"]
        first, old = floor(k, "ds14"), floor(k, "astra")
        path = [chain[0], BASE] if (first["level"] >= 0 and first["level"] + 1 == old["level"]
                                    and old["score_ppm"] < 1000000) else chain
        attempts = []
        for stage in path:
            attempts.append(stage)
            if all(floor(k, stage)[field] >= value for field, value in old.items()):
                break
        if attempts[-1] != outcome["stage"]:
            raise ValueError("unexpected selected stage")
        cases.append(dict(task=k, attempts=attempts,
                          cost_micros=sum(observation(k, m)["cost_micros"] for m in attempts),
                          reference_micros=observation(k, BASE)["cost_micros"],
                          score_delta_ppm=outcome["score_ppm"]-floor(k, BASE)["score_ppm"],
                          level_delta=outcome["level"]-floor(k, BASE)["level"]))
    paid = chosen["cost_micros"]
    if sum(x["cost_micros"] for x in cases) != paid or sum(len(x["attempts"]) for x in cases) != chosen["calls"]:
        raise ValueError("attempt accounting mismatch")
    drop_one = [100*(1-(paid-x["cost_micros"])/(direct-x["reference_micros"])) for x in cases]
    setup = sum(observation(k, "astra")["cost_micros"] for k in ids)
    sensitivity = dict(omit_one_min_pct=round(min(drop_one), 4), omit_one_max_pct=round(max(drop_one), 4),
                       omit_one_below_half=sum(v < 50 for v in drop_one),
                       headroom_usd=(direct/2-paid)/1e6, prior_usd=setup/1e6, all_in_usd=(paid+setup)/1e6)
    eligible = [m["model"] for m in board if m["model"] != BASE and all(
        len(groups[m["model"], k]) == 1 and groups[m["model"], k][0]["budget_h"] == 6 for k in ids)]
    skip = [k for k in ids if any(floor(k, m) == dict(level=4, score_ppm=1000000) for m in eligible)]
    free = sum(observation(k, BASE)["cost_micros"] for k in skip)
    tokens = [row(k, BASE)["tokens"] for k in ids]
    return dict(source=SOURCE, revision=REV, attribution=prior["attribution"],
                role="Exploratory list-price calculations on correlated archived observations. No new paid calls.",
                cached_input_pct=round(100*sum(t["cached"] for t in tokens)/sum(t["input"] for t in tokens), 4),
                direct_half_usd=direct/2e6,
                ceiling_bound=dict(alternatives=len(eligible), skippable_tasks=len(skip),
                                   max_savings_with_free_probes_pct=round(100*free/direct, 4)),
                single_policy=audit, sensitivity=sensitivity, prior_62_direct_cases=cases,
                shared_panel=dict(policy_count=len(policies), matched_outcomes=len(ids)*len(policies),
                                  panel_sha256=shared["panel_sha256"],
                                  separate_calls=shared["separate_calls"], shared_calls=shared["calls"],
                                  separate_usd=shared["separate_cost_micros"]/1e6,
                                  shared_usd=shared["cost_micros"]/1e6,
                                  savings_pct=round(100*(1-shared["cost_micros"]/shared["separate_cost_micros"]), 4),
                                  shared_saves_half=shared["shared_saves_half"],
                                  comparisons=shared["comparisons"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--cache", type=Path, default=ROOT / "target/openphysics")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = measure(verified_native(args.binary), args.cache, args.fetch)
    if args.check:
        if result != json.loads((ROOT / "COST_REPLAY.json").read_text()):
            raise ValueError("cost replay changed")
        print("Verified standalone floors, all shared outcomes and attributed costs.")
    else:
        print(json.dumps(result, indent=2))

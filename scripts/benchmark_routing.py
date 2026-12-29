"""Descriptive routing comparisons using the same pinned public OpenPhysics records."""
import argparse
import json
from pathlib import Path

from replay_openphysics import ROOT, REV, SOURCE, BASE, leaderboard, level, load, replay, verified_native


def compare(binary, cache, fetch):
    site, tasks, runs = (load(k, cache, fetch) for k in ("site", "tasks", "runs"))
    ids, groups, board, _ = leaderboard(site, tasks, runs)
    segments = {t["id"]: "lite" if t["lite"] else "other" for t in tasks if t["set"] == "full"}
    quality = [BASE, "opus56"]
    cheap = ["ds14", "deepseek", "luna", "minimax", "carbon", BASE]
    policies = [
        ("direct", [BASE], 4, 100, {}),
        ("challenge_all", quality, 4, 100, {"preserve_both": True}),
        ("refine_L4", quality, 4, 100, {"preserve_both": True, "refine_from_level": 4}),
        ("lite_first", ["ds14", BASE], 4, 0,
         {"segments": segments, "paths": {"lite": ["ds14", BASE], "other": [BASE]}}),
        ("economy_L3", cheap, 3, 0, {}),
        ("economy_L2", cheap, 2, 0, {}),
    ]
    routes = {name: replay(binary, ids, groups, stages, target, floor, config)
              for name, stages, target, floor, config in policies}
    for name in ("refine_L4", "challenge_all"):
        if routes[name]["lost_points"] or routes[name]["lost_L4"] or routes[name]["lost_L3"]:
            raise ValueError("unexpected protected loss")
    # A hindsight bound only. This looks at all results and cannot be used as a planner.
    models = [m["model"] for m in board if all(
        len(groups[m["model"], k]) == 1 and groups[m["model"], k][0]["budget_h"] == 6 for k in ids)]
    oracle = 0
    for k in ids:
        direct = groups[BASE, k][0]
        oracle += min(row["cost"] for model in models for row in groups[model, k]
                      if row["points"] >= direct["points"] and level(row) >= level(direct))
    return dict(revision=REV, source=SOURCE,
                attribution="OpenRSI Foundation, CC BY 4.0, https://creativecommons.org/licenses/by/4.0/",
                role="exploratory reuse of published outcomes, policy choices made after inspection",
                task_count=len(ids), routes=routes,
                hindsight_only=dict(eligible_models=len(models), minimum_cost_usd=float(oracle)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--cache", type=Path, default=ROOT / "target/openphysics")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = compare(verified_native(args.binary), args.cache, args.fetch)
    if args.check:
        if result != json.loads((ROOT / "ROUTING_REPLAY.json").read_text()):
            raise ValueError("routing replay changed")
        print("Verified all routing policies and incremental requests.")
    else:
        print(json.dumps(result, indent=2))

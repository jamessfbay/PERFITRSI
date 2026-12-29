"""Audit public checker metadata and replay fixed policies. Never run benchmark submissions."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean
import subprocess
from urllib.request import urlopen

from native_rsi import verified_native

ROOT = Path(__file__).resolve().parents[1]
REV = "6427ba6bc9e1565af57e9a21c46ebc1f227004b3"
SOURCE = "https://github.com/OpenRSI-Foundation/openrsi-physics"
HASHES = {
    "runs": "6be73a9edd1727bd6787b5e31547b3e50311468e4eb230d3236bca2749f56ba9",
    "site": "4ac4dae8328553169952848ec3dff28ba83f985ab5c3d60b1d7e011865a0dfe2",
    "tasks": "ae0480b69d4c988d14df474a7af13a9decb8087c30090888e93c78438c8c81de",
}
BASE = "astra63"
POLICY = ["ds14", "carbon", BASE]


def load(name, cache, fetch):
    path = cache / REV / (name + ".json")
    if path.is_file():
        raw = path.read_bytes()
    elif fetch:
        url = f"https://raw.githubusercontent.com/OpenRSI-Foundation/openrsi-physics/{REV}/data/{path.name}"
        with urlopen(url, timeout=60) as response:
            raw = response.read(8_000_001)
    else:
        raise ValueError(f"no local snapshot at {path}, use --fetch once")
    if sha256(raw).hexdigest() != HASHES[name]:
        raise ValueError(f"snapshot hash mismatch for {name}")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return json.loads(raw, parse_float=Decimal)


def level(row):
    return {"invalid": -1, "L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4}[row["milestone"]]


def fixed(value, scale):
    scaled = value * scale
    if scaled != int(scaled):
        raise ValueError("snapshot precision exceeds input scale")
    return int(scaled)


def leaderboard(site, tasks, records):
    full = {t["id"]: t for t in tasks if t["set"] == "full"}
    lite = {k for k, t in full.items() if t["lite"]}
    groups = defaultdict(list)
    counts = Counter()
    for key, row in records.items():
        if key != row["id"]:
            raise ValueError("run identity mismatch")
        if (row["status"] != "finished" or row["task"] not in full or row.get("pilot")
                or str(row.get("annotation")).startswith("VOID") or key in site["voided"]):
            continue
        if row["score_hidden"] or not 0 <= row["points"] <= 100 or (level(row) < 0 and row["points"]):
            raise ValueError(f"unusable checker score for {key}")
        groups[row["model"], row["task"]].append(row)
        counts["included"] += 1
        counts["invalid"] += level(row) == -1
        counts["outside_6h"] += row["budget_h"] != 6
        counts["L3"] += level(row) == 3
        counts["L3_below_50"] += level(row) == 3 and row["points"] < 50
    board = []
    for model in site["models"]:
        k = model["key"]
        scores, maxima = {}, []
        for task, entry in full.items():
            cell = groups[k, task]
            if not cell or sorted(r["id"] for r in cell) != sorted(entry["models"][k]["runs"]):
                raise ValueError(f"missing or unexpected runs for {k}/{task}")
            pts = [Decimal(r["points"]) for r in cell]
            scores[task] = mean(pts)
            maxima.append(max(pts))
        overall, subset = mean(scores.values()), mean(scores[t] for t in sorted(lite))
        if any(abs(a - b) > Decimal(".00505") for a, b in
               [(overall, model["mean_full"]), (subset, model["mean_lite"])]):
            raise ValueError(f"published means disagree for {k}")
        board.append(dict(model=k, name=model["name"], runs=sum(len(groups[k, t]) for t in full),
                          full=round(float(overall), 6), lite=round(float(subset), 6),
                          best_run_bias=round(float(mean(maxima) - overall), 6)))
    if (len(full), len(lite), len(board), counts["included"]) != (50, 20, 27, 1550):
        raise ValueError("unexpected snapshot dimensions")
    counts["excluded"] = len(records) - counts["included"]
    board.sort(key=lambda m: -m["full"])
    counts["lite_rank_reversals"] = sum(a["lite"] < b["lite"] for i, a in enumerate(board) for b in board[i+1:])
    return sorted(full), groups, board, dict(counts)


def replay(binary, tasks, groups, stages, target, floor, routing=None):
    entries = []
    for task in tasks:
        for stage in stages:
            rows = groups[stage, task]
            if len(rows) != 1 or rows[0]["budget_h"] != 6:
                raise ValueError("routing requires exactly one six-hour run per stage and task")
            row = rows[0]
            entries.append(dict(task=task, stage=stage, evidence_id=row["id"], level=level(row),
                                score_ppm=fixed(row["points"], 10000), cost_micros=fixed(row["cost"], 1000000)))
    doc = dict(schema="perfit-rsi-cascade/v1", mode="replay", session_id=REV, stages=stages, tasks=tasks,
               target_level=target, min_score_ppm=floor * 10000, results=entries)

    if routing is not None:
        doc["routing"] = routing

    def run(plan):
        return json.loads(subprocess.check_output([binary, "cascade", "-"], input=json.dumps(plan), text=True))

    report = run(doc)
    # Independently expose only the requested observations, one wave at a time.
    lookup = {(r["task"], r["stage"]): r for r in entries}
    submitted = []
    plan = dict(doc, mode="plan", results=submitted)
    for _ in stages:
        state = run(plan)
        if state["complete"]:
            break
        for req in state["next"]:
            submitted.append(lookup[req["task"], req["stage"]])
    observed = run(plan)
    for key in ("complete", "calls", "cost_micros", "calls_by_stage", "outcomes", "policy_sha256"):
        if observed[key] != report[key]:
            raise ValueError(f"incremental plan and archived replay disagree on {key}")
    if not report["complete"] or len(report["outcomes"]) != len(tasks):
        raise ValueError("incomplete replay")
    losses, gains, lost_l4, lost_l3, repro = [], [], [], [], 0
    for result in report["outcomes"]:
        task = result["task"]
        baseline = groups[BASE, task][0]
        chosen = groups[result["stage"], task][0]
        if chosen["points"] < baseline["points"]:
            losses.append(task)
        if chosen["points"] > baseline["points"]:
            gains.append(task)
        if level(chosen) < 4 <= level(baseline):
            lost_l4.append(task)
        if level(chosen) < 3 <= level(baseline):
            lost_l3.append(task)
        repro += bool(result["reached"] and chosen["repro"])
    if routing is not None:
        return dict(
            stages=stages, target=target, floor=floor, policy_sha256=report["policy_sha256"],
            calls=report["calls"], by_stage=report["calls_by_stage"], cost_usd=report["cost_micros"]/1e6,
            mean_points=round(report["mean_score_ppm"]/10000, 6),
            l3=sum(r["level"] >= 3 for r in report["outcomes"]),
            l4=sum(r["level"] >= 4 for r in report["outcomes"]),
            gained_points=gains, lost_points=losses, lost_L3=lost_l3, lost_L4=lost_l4)
    return dict(stages=stages, policy_sha256=report["policy_sha256"], target=target, points_floor=floor, reached=report["reached"],
                reached_marked_reproduction=repro, calls=report["calls"], by_stage=report["calls_by_stage"],
                cost_usd=report["cost_micros"] / 1e6, mean_points=round(report["mean_score_ppm"] / 10000, 6),
                points_lost_vs_direct=losses, points_gained_vs_direct=gains,
                lost_L3_vs_direct=lost_l3, lost_L4_vs_direct=lost_l4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--cache", type=Path, default=ROOT / "target/openphysics")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--check", action="store_true", help="require agreement with the committed summary")
    args = parser.parse_args()
    binary = verified_native(args.binary)
    site, tasks, runs = (load(k, args.cache, args.fetch) for k in ("site", "tasks", "runs"))
    ids, groups, board, counts = leaderboard(site, tasks, runs)
    routes = [replay(binary, ids, groups, stages, goal, floor)
              for goal, floor in [(2, 0), (3, 0), (3, 50), (4, 0)]
              for stages in ([BASE], [POLICY[0], BASE], POLICY)]
    summary = dict(source=SOURCE, revision=REV, sha256=HASHES, generated=site["generated"],
                   attribution="OpenRSI Foundation, CC BY 4.0, https://creativecommons.org/licenses/by/4.0/",
                   role="descriptive public replay, no model training or new official runs",
                   audit=counts, models=board, routes=routes)
    if args.check:
        if json.loads((ROOT / "OPENPHYSICS_REPLAY.json").read_text()) != summary:
            raise ValueError("replay differs from the archived results")
        print(json.dumps(counts))
    else:
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

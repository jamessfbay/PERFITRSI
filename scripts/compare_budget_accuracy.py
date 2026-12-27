"""Replay equal per-chain screening budgets, measuring the last adopted policy's accuracy."""
import argparse
import json
from pathlib import Path
from statistics import mean

from compare_public_rsi import BASE, FRESH, REV, source
from compare_query_cost import GROUPS, HISTORY, HISTORY_SHA, require, search

ROOT = Path(__file__).resolve().parents[1]
BUDGETS = (27_000, 54_000)
METHODS = ("perfitrsi", "sigma_h_read_history")


def chain_paths(doc, fresh, records):
    chain = doc["chain"]
    rounds = doc["rounds"]
    require([r["round"] for r in rounds] == list(range(1, 9)), "unexpected round order")
    sizes = {g: len(doc["task_ids"][g]) for g in GROUPS}
    require(all(len(doc["task_ids"]["heldout_" + g]) == 300 for g in GROUPS), "heldout size changed")
    parent = rounds[0]["parent_hash"]
    require(fresh["initial_prompt_hash"] == parent, "fresh initial version mismatch")
    states = [(parent, doc["summary"]["initial_heldout"])]
    receipts, perfit = {}, []
    for r in rounds:
        require((r["parent_hash"], r["heldout"]["parent"]) == states[-1], "broken parent path")
        chosen, cells = search(r, sizes, True, receipts, use_chain_history=True)
        require(chosen == min(r["qualifying"], default=None) == r["accepted"], "selection mismatch")
        if chosen is not None:
            parent = r["candidate_hashes"][chosen]
        require(parent == r["next_parent_hash"], "adopted version mismatch")
        states.append((parent, r["heldout"]["next_parent"]))
        perfit.append(cells)
    require(states[-1] == (fresh["final_prompt_hash"], doc["summary"]["final_heldout"]),
            "fresh final version or archived accuracy mismatch")
    archive = {}
    for key, version in (("parent_successes", fresh["initial_prompt_hash"]),
                         ("candidate_successes", fresh["final_prompt_hash"])):
        panel = fresh["final_against_noop"]
        require(all(panel[g]["paired_tasks"] == 500 for g in GROUPS), "fresh size changed")
        acc = {g: panel[g][key] / 500 for g in GROUPS}
        require(archive.setdefault(version, acc) == acc, "same fresh version has inconsistent scores")
    paths = [(METHODS[0], None, perfit)]
    for seed in range(8):
        rows = sorted((r for r in records if r["chain"] == chain and r["seed"] == seed),
                      key=lambda r: r["round"])
        require([r["round"] for r in rows] == list(range(1, 9)), "seed missing or duplicate")
        for external, r in zip(rows, rounds):
            require(external["decided"] and not external["wrong"]
                    and external["accepted"] == r["accepted"], "external path diverges")
        paths.append((METHODS[1], seed, [r["cells"] for r in rows]))
    return paths, states, archive


def endpoint(chain, rounds, states, archive, costs, seed, budget):
    n = spent = 0
    for cost in costs:
        require(type(cost) is int and cost >= 0, "invalid query cost")
        if spent + cost > budget:
            break
        spent += cost
        n += 1
    version, acc = states[n]
    return {"chain": chain, "order_seed": seed, "finished_rounds": n,
            "adoptions": sum(r["accepted"] is not None for r in rounds[:n]),
            "paid_cells_for_finished_rounds": spent, "stop_version": version,
            "historical_300": acc, "fresh_500": archive.get(version)}


def summarize(stops):
    per_chain = {}
    for stop in stops:
        per_chain.setdefault(stop["chain"], []).append(stop)
    require(len(per_chain) == 6 and len({len(s) for s in per_chain.values()}) == 1,
            "unbalanced comparison")
    means = {field: sum(mean(s[field] for s in rows) for rows in per_chain.values())
             for field in ("finished_rounds", "adoptions")}
    for name in ("historical_300", "fresh_500"):
        complete = sum(s[name] is not None for s in stops)
        means[name] = {"observed_stop_versions": complete, "stop_count": len(stops),
                       "macro_accuracy": ({g: mean(s[name][g] for s in stops) for g in GROUPS}
                                          if complete == len(stops) else None)}
    return means


def evaluate(cache):
    cache.mkdir(parents=True, exist_ok=True)
    pinned = json.loads((ROOT / "RSI_PUBLIC_RESULTS.json").read_text())
    require(pinned["branchcert_commit"] == REV, "revision mismatch")
    hashes = {}

    def load(name, relative, digest):
        raw = source(cache, name, BASE + relative, hashes)
        require(hashes[name] == digest, "checksum mismatch: " + name)
        return json.loads(raw)

    published = load(HISTORY, HISTORY, HISTORY_SHA)
    fresh_doc = load(FRESH, FRESH, pinned["source_sha256"][FRESH])
    fresh = {r["chain"]: r for r in fresh_doc["chains"]}
    require(len(fresh) == len(fresh_doc["chains"]) == 6 and set(fresh) == set(published["chains"]),
            "unexpected public cohort")
    records = [r for r in published["records"] if r["method"] == METHODS[1]]
    require(len(records) == 6 * 8 * 8, "unexpected external record count")
    results = {budget: {method: [] for method in METHODS} for budget in BUDGETS}
    for name in sorted(fresh):
        filename = name + ".json"
        doc = load(filename, "sigma-chain/" + filename, pinned["source_sha256"][filename])
        require(doc["chain"] == name, "unexpected chain name")
        paths, states, archive = chain_paths(doc, fresh[name], records)
        for method, seed, costs in paths:
            for budget in BUDGETS:
                results[budget][method].append(endpoint(
                    name, doc["rounds"], states, archive, costs, seed, budget))
    output = []
    for budget, methods in results.items():
        summaries = {name: summarize(stops) for name, stops in methods.items()}
        output.append({"cells_per_chain": budget, "summary": summaries, "stops": methods})
    return {"schema": "perfit-budget-accuracy/v1", "branchcert_revision": REV,
            "protocol": "Six fixed historical chains. Each run starts from an empty read cache and stops permanently on its first unaffordable round. Only completed rounds can adopt a new version. Budgets charge screening cells; archived generation and held-out evaluation are outside the budget.",
            "aggregation": "Sum completed rounds and adoptions across six chains, averaging the eight published orders within each Sigma+H chain. Accuracies equally weight chains and each method's orders. An entire fresh aggregate is null when any stopping version lacks fresh scores.",
            "budgets": output, "input_sha256": hashes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="directory for immutable public source artifacts")
    print(json.dumps(evaluate(parser.parse_args().cache), indent=2, allow_nan=False))

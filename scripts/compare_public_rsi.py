"""Compare published scores with PERFITRSI 1.1 gates; never infer missing observations."""
import argparse
import hashlib
import json
import math
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from urllib.request import urlopen

REV = "fb1c9c1897dcd2ec8a951029291c674380f4cbc2"
BASE = f"https://raw.githubusercontent.com/ZenAlexa/pay-once-certify-every-round/{REV}/artifacts/results/"
FRESH = "sigma-chain-fresh-heldout-20260925.json"


def source(cache, name, url, hashes):
    path = cache / name
    if not path.exists():
        data = urlopen(url, timeout=60).read()
        path.write_bytes(data)
    data = path.read_bytes()
    hashes[name] = hashlib.sha256(data).hexdigest()
    return data.decode()


def gate(parent, candidate):
    return candidate > parent and 100 * (candidate - parent) >= 5 * parent


def replay(binary, manifest, chain, row, label):
    table = row["table"]
    pairs = []
    for index, task in enumerate(chain["task_ids"]["required"]):
        pair = {"case_id": task, "snapshot_id": f"{REV}/{task}"}
        for arm, key, version in (("baseline", "parent", row["parent_hash"]),
                                  ("candidate", label, row["candidate_hashes"][label])):
            pair[arm] = {"strategy_version": version, "solved": table[key]["required"][index] == "1",
                         "cost": None, "policy_violations": None, "contract_passed": None,
                         "evidence_id": f"{chain['chain']}/{row['round']}/{key}/required/{index}"}
        pairs.append(pair)
    doc = {"schema": "perfit-rsi/v1", "profile": "math-replay/v1", "scope": chain["chain"],
           "evidence_kind": "replay", "baseline_version": row["parent_hash"],
           "candidate_version": row["candidate_hashes"][label], "pairs": pairs}
    proc = subprocess.run([binary, "evaluate", "-", "--profiles", manifest], input=json.dumps(doc),
                          capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)
    assert result["sample_size"] == len(pairs) and len(result["missing"]) == 6 * len(pairs)
    return result["verdict"]


def compare(binary, cache):
    hashes, counts, verdicts = {}, Counter(), Counter()
    fresh = json.loads(source(cache, FRESH, BASE + FRESH, hashes))
    heldout, qualifiers = [], []
    with tempfile.TemporaryDirectory() as temp:
        manifest = Path(temp) / "profiles.json"
        manifest.write_text(json.dumps({"schema": "perfit-rsi-profiles/v1", "profiles": {
            "math-replay/v1": {"primary": "solved", "protected": {}}}}))
        for entry in fresh["chains"]:
            name = entry["chain"] + ".json"
            chain = json.loads(source(cache, name, BASE + "sigma-chain/" + name, hashes))
            for row in chain["rounds"]:
                t = row["table"]
                for label, version in row["candidate_hashes"].items():
                    assert version and row["candidate_parsed"][label]
                    for group in ("required", "control"):
                        for key in ("parent", label):
                            bits = t[key][group]
                            assert len(bits) == len(chain["task_ids"][group]) and set(bits) <= {"0", "1"}
                    p, c = (t[k]["required"] for k in ("parent", label))
                    b, a = p.count("1"), c.count("1")
                    u, v = (t[k]["control"].count("1") for k in ("parent", label))
                    qualified = (a - b >= row["requirements"]["required"]
                                 and v - u >= row["requirements"]["control"])
                    assert qualified == (label in row["qualifying"])
                    passes = gate(b, a) and 100 * (u - v) <= 2 * u
                    counts[f"branch_{qualified}_perfit_scores_{passes}"] += 1
                    verdicts[replay(binary, manifest, chain, row, label)] += 1
                    if qualified or passes:
                        qualifiers.append({"chain": chain["chain"], "round": row["round"], "candidate": label,
                            "adopted": label == row["accepted"], "baseline": b, "candidate_successes": a,
                            "fixed": sum(x < y for x, y in zip(p, c)), "broken": sum(x > y for x, y in zip(p, c)),
                            "control_baseline": u, "control_candidate": v, "perfit_score_gates": passes})
            values = entry["final_against_noop"]["required"]
            b, a, n = (values[k] for k in ("parent_successes", "candidate_successes", "paired_tasks"))
            assert a-b == values["candidate_wins"]-values["candidate_losses"]
            heldout.append({"chain": chain["chain"], **values, "relative_gain_pct": 100*(a-b)/b,
                            "primary_pass": gate(b, a),
                            "fixed_n_lower_pp": 100*((a-b)/n-math.sqrt(2*math.log(40)/n))})
    site = source(cache, "study-data.js", "https://rsigym.org/study-data.js", hashes)
    # The models array contains JSON records with JS trailing commas. Treat it as data only.
    records = json.JSONDecoder().raw_decode(re.sub(r",\s*\]", "]", "[" + site.split("  models: [", 1)[1]))[0]
    models = []
    for m in records:
        baseline = m["final"]-m["lift"]
        models.append({"model": m["name"], "final": m["final"], "lift_pp": m["lift"],
                       "relative_pct_approx": 100*m["lift"]/baseline,
                       "positive_domains": sum(d["lift"] > 0 for d in m["domains"])})
    return {"branchcert_commit": REV, "candidate_counts": dict(counts), "rust_verdicts": dict(verdicts),
            "qualifiers": qualifiers, "fresh_confirmation": heldout, "rsibench": models,
            "source_sha256": hashes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("cache", type=Path, help="directory for published JSON files and study-data.js")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    print(json.dumps(compare(args.binary.resolve(), args.cache), indent=2))

"""Differential acceptance against the frozen Python implementation using the native CLI."""
import argparse
import copy
import json
import random
import subprocess
import sys
from pathlib import Path
from native_rsi import verified_native

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from perfit_rsi import evaluate, evaluate_study
from perfit_rsi.selftest import ROUTING_MANIFEST, scenario, scenarios
from perfit_rsi.study import confirmation_digest


def compare(binary, action, doc, custom=False):
    oracle = evaluate if action == "evaluate" else evaluate_study
    try:
        expected = oracle(doc, profiles=ROUTING_MANIFEST if custom else None)
    except ValueError:
        expected = None
    args = [binary, action, "-"]
    if custom:
        args += ["--profiles", ROOT / "examples/generic-profiles.json"]
    proc = subprocess.run(args, input=json.dumps(doc), capture_output=True, text=True)
    if expected is None:
        if proc.returncode != 2 or proc.stdout or not json.loads(proc.stderr).get("error"):
            raise AssertionError(f"invalid {action} accepted: {proc.stdout} {proc.stderr}")
        return
    if proc.returncode:
        raise AssertionError(f"{action}: {proc.stderr}")
    actual = json.loads(proc.stdout)
    # Normalize Python tuples to the JSON arrays seen by external clients.
    expected = json.loads(json.dumps(expected))
    for key, value in expected.items():
        if actual.get(key) != value:
            raise AssertionError(f"{action} {doc.get('scope', '')} {key}: {actual.get(key)!r} != {value!r}")
    if actual.keys() != expected.keys():
        raise AssertionError("result field names differ")


def cases():
    for case in scenarios():
        yield "evaluate", case.document, case.custom_profile
    rng = random.Random(20261227)
    for index in range(80):
        n = rng.choice([1, 29, 30, 31, 100])
        host = rng.choice(["bi", "cto", "generic"])
        before, after = rng.randrange(n + 1), rng.randrange(n + 1)
        doc = scenario("mixed", host, before, after, "", n=n).document
        doc["scope"] = f"\u7ec4\u5408/🚀/{index}"
        for pair in doc["pairs"]:
            for arm in ("baseline", "candidate"):
                pair[arm]["cost"] = rng.choice([0, 1, 0.15, 1e-9, 1e16])
        yield "evaluate", doc, host == "generic"
    first = scenario("dev", "cto", 0, 30, "").document
    alt = copy.deepcopy(first)
    alt["candidate_version"] = "other"
    for row in alt["pairs"]:
        row["candidate"]["strategy_version"] = "other"
        row["candidate"]["evidence_id"] += "-other"
    alt["pairs"][0]["candidate"]["accepted"] = False
    held = copy.deepcopy(first)
    for row in held["pairs"]:
        for key in ("case_id", "snapshot_id"):
            row[key] += "-\u7559\u51fa"
        for arm in ("baseline", "candidate"):
            row[arm]["evidence_id"] += "-held"
    study = {"schema": "perfit-rsi-study/v1", "study_id": "parity", "cost_unit": "calls",
             "acceptance_contract": "parity/v1", "budget_id": "fixed",
             "development": [first, alt], "confirmation_cases_sha256": confirmation_digest(held["pairs"])}
    yield "study", study, False
    study["selection_sha256"] = evaluate_study(study)["selection_sha256"]
    study["confirmation"] = held
    yield "study", study, False
    held["pairs"][0]["candidate"]["accepted"] = False
    yield "study", study, False
    held["pairs"][0]["case_id"] = "unregistered"
    yield "study", study, False
    invalid = copy.deepcopy(first)
    invalid["pairs"].append(invalid["pairs"][0])
    yield "evaluate", invalid, False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    # Keep supporting explicit checkout-relative paths used by existing callers.
    try:
        binary = verified_native(parser.parse_args().binary.resolve())
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    count = 0
    for action, document, custom in cases():
        compare(binary, action, document, custom)
        count += 1
    print(json.dumps({"matched": count, "oracle": "Python 0.2.0", "binary": str(binary)}))

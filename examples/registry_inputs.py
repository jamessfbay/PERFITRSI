"""Generate synthetic inputs for the two-stage routing example in the integration guide."""
import argparse
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_rsi import verified_native
from study_registry import invoke


def tickets(template, split, size):
    experiment = copy.deepcopy(template)
    fixture = experiment["pairs"].pop()
    queues = ("billing", "general", "technical")
    for i in range(size):
        pair = copy.deepcopy(fixture)
        case_id = f"example/{split}/ticket-{i}"
        pair.update(case_id=case_id, snapshot_id=f"{case_id}/intake-1", unit_id=case_id)
        queue = queues[i % len(queues)]
        routes = {"baseline": "general", "candidate": queue}
        for arm, route in routes.items():
            pair[arm].update(evidence_id=f"{case_id}/{arm}", correct_route=route == queue,
                             transfer_count=int(route != queue), coverage=1)
        experiment["pairs"].append(pair)
    return experiment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    binary = verified_native(args.binary)
    template = json.loads((ROOT / "examples" / "generic.json").read_text(encoding="utf-8"))
    held = tickets(template, "reserved", 36)
    roster = [{key: row[key] for key in ("case_id", "snapshot_id", "unit_id")} for row in held["pairs"]]
    frozen = invoke(binary, "roster", json.dumps(roster))
    plan = {"schema": "perfit-rsi-study/v2", "study_id": "routing-example", "case_unit": "ticket",
            "sampling_design": "fixed_iid_pairs", "budget_id": "routing-fixed", "cost_unit": "calls",
            "acceptance_contract": "support-routing/v1", "confirmation_cases_sha256": frozen["confirmation_cases_sha256"],
            "development": [tickets(template, "development", 30)]}
    args.directory.mkdir(parents=True, exist_ok=True)
    files = {"plan.json": plan, "roster.json": roster, "confirmation.json": held}
    # A repeat after interruption can complete the same fixture without replacing user data.
    for name, document in files.items():
        path = args.directory / name
        encoded = json.dumps(document, indent=2) + "\n"
        try:
            with path.open("x", encoding="utf-8") as out:
                out.write(encoded)
        except FileExistsError:
            if path.read_text(encoding="utf-8") != encoded:
                parser.exit(2, f"existing file differs from the example: {path}\n")
    print(json.dumps({"directory": str(args.directory), "study_id": plan["study_id"],
                      "evidence_kind": template["evidence_kind"], "files": list(files)}))


if __name__ == "__main__":
    main()

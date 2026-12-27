"""Run two routing strategies against synthetic labeled tickets, then confirm the winner."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from perfit_rsi import evaluate_study
from perfit_rsi.study import confirmation_digest


def experiment(split, tickets, version):
    pairs = []
    for index, queue in enumerate(tickets):
        ticket = f"{split}-{index}"
        pair = {"case_id": ticket, "snapshot_id": f"snapshot-{ticket}"}
        for arm, policy in (("baseline", "default"), ("candidate", version)):
            route = "general"
            if queue == "billing" and policy in ("billing-only", "specialist"):
                route = "billing"
            if queue == "technical" and policy == "specialist":
                route = "technical"
            pair[arm] = {
                "strategy_version": policy, "evidence_id": f"{ticket}-{policy}",
                "correct_route": route == queue, "transfer_count": int(route != queue),
                "coverage": 1, "cost": 1, "contract_passed": True, "policy_violations": 0,
            }
        pairs.append(pair)
    return {"schema": "perfit-rsi/v1", "profile": "support-routing/v1", "scope": "support-demo",
            "baseline_version": "default", "candidate_version": version,
            "evidence_kind": "synthetic", "pairs": pairs}


if __name__ == "__main__":
    profiles = json.loads((ROOT / "examples/generic-profiles.json").read_text())
    training = ["billing", "general", "technical"] * 10
    holdout = ["general", "billing", "technical", "general"] * 10
    roster = [{"case_id": f"held-{i}", "snapshot_id": f"snapshot-held-{i}"} for i in range(len(holdout))]
    doc = {"schema": "perfit-rsi-study/v1", "study_id": "routing-demo", "budget_id": "one-route",
           "cost_unit": "calls", "acceptance_contract": "labeled-queue-v1",
           "confirmation_cases_sha256": confirmation_digest(roster),
           "development": [experiment("dev", training, v) for v in ("billing-only", "specialist")]}
    selection = evaluate_study(doc, profiles=profiles)
    winner = selection["selected_version"]
    doc["selection_sha256"] = selection["selection_sha256"]
    doc["confirmation"] = experiment("held", holdout, winner)
    confirmation = evaluate_study(doc, profiles=profiles)
    print(json.dumps({"selected": winner, "status": confirmation["status"],
                      "holdout_pairs": confirmation["confirmation"]["sample_size"],
                      "holdout_absolute_gain": confirmation["confirmation"]["paired"]["absolute_gain"]}))

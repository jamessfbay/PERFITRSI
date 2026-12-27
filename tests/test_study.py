import copy
import unittest

from test_engine import cohort
from perfit_rsi.study import confirmation_digest, evaluate_study


def experiment(split, version="v2", successes=30, mode="synthetic"):
    doc = cohort(mode=mode)
    doc["candidate_version"] = version
    for index, pair in enumerate(doc["pairs"]):
        for key in ("case_id", "snapshot_id"):
            pair[key] = split + pair[key]
        for arm in ("baseline", "candidate"):
            pair[arm]["evidence_id"] = split + pair[arm]["evidence_id"]
        pair["candidate"]["strategy_version"] = version
        pair["candidate"]["evidence_id"] += version
        pair["candidate"]["accepted"] = index < successes
    return doc


def study():
    return {"schema": "perfit-rsi-study/v1", "study_id": "repair-1", "budget_id": "standard",
            "cost_unit": "tokens", "acceptance_contract": "repair-v1",
            "confirmation_cases_sha256": confirmation_digest(experiment("held")["pairs"]),
            "development": [experiment("dev", "v2"), experiment("dev", "v3", 24)]}


class StudyTests(unittest.TestCase):
    def test_selection_and_independent_confirmation(self):
        doc = study()
        result = evaluate_study(doc)
        self.assertEqual((result["status"], result["selected_version"]), ("awaiting_confirmation", "v2"))
        doc["development"].reverse()
        doc["selection_sha256"] = result["selection_sha256"]
        doc["confirmation"] = experiment("held", mode="shadow")
        self.assertEqual(evaluate_study(doc)["status"], "recommend_review")
        doc["confirmation"]["evidence_kind"] = "replay"
        self.assertEqual(evaluate_study(doc)["status"], "test_further")
        doc["confirmation"] = experiment("held", successes=1, mode="shadow")
        self.assertEqual(evaluate_study(doc)["status"], "insufficient_evidence")

    def test_veto_and_no_winner(self):
        doc = study()
        doc["selection_sha256"] = evaluate_study(doc)["selection_sha256"]
        doc["confirmation"] = experiment("held", mode="observed")
        doc["confirmation"]["pairs"][0]["candidate"]["policy_violations"] = 1
        self.assertEqual(evaluate_study(doc)["status"], "reject")
        doc.pop("confirmation")
        for challenger in doc["development"]:
            challenger["pairs"][0]["candidate"]["contract_passed"] = False
        self.assertEqual(evaluate_study(doc)["status"], "no_eligible_candidate")

    def test_invalid_confirmation(self):
        original = study()
        original["selection_sha256"] = evaluate_study(original)["selection_sha256"]
        original["confirmation"] = experiment("held")
        for field in ("case_id", "snapshot_id", "receipt", "changed_budget", "wrong_winner", "new_case"):
            with self.subTest(field=field):
                doc = copy.deepcopy(original)
                row = doc["confirmation"]["pairs"][0]
                old = doc["development"][1]["pairs"][0]
                if field in {"case_id", "snapshot_id"}:
                    row[field] = old[field]
                elif field == "receipt":
                    row["candidate"]["evidence_id"] = old["candidate"]["evidence_id"]
                elif field == "changed_budget":
                    doc["budget_id"] = "changed"
                elif field == "new_case":
                    row["case_id"] = "unregistered"
                else:
                    doc["confirmation"]["candidate_version"] = "v3"
                with self.assertRaises(ValueError):
                    evaluate_study(doc)

    def test_mismatched_development(self):
        for key in ("scope", "cost", "evidence_id"):
            with self.subTest(key=key):
                doc = study()
                a, b = doc["development"]
                if key == "scope":
                    b[key] = "different"
                elif key == "cost":
                    b["pairs"][0]["baseline"][key] = 2
                else:
                    b["pairs"][0]["candidate"][key] = a["pairs"][0]["candidate"][key]
                with self.assertRaises(ValueError):
                    evaluate_study(doc)

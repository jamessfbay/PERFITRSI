"""Select a challenger on development cases and confirm it on a fresh cohort."""
from __future__ import annotations

import hashlib
import json
import re

from .experiment import identifier, obj


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _baseline(document):
    return {p["case_id"]: (p["snapshot_id"], p["baseline"]) for p in document["pairs"]}


def _receipts(document, arms):
    return {p[arm]["evidence_id"] for p in document["pairs"] for arm in arms}


def confirmation_digest(cases):
    """Fingerprint the planned confirmation case/snapshot roster without needing outcomes."""
    return _digest(sorted([identifier(case, "case_id"), identifier(case, "snapshot_id")] for case in cases))


def evaluate_study(document: dict, *, profiles=None) -> dict:
    """Evaluate frozen host observations. A review recommendation confers no authority."""
    from . import evaluate

    obj(document, "study")
    if document.get("schema") != "perfit-rsi-study/v1":
        raise ValueError("unsupported study schema")
    protocol = {k: identifier(document, k) for k in ("study_id", "budget_id", "cost_unit", "acceptance_contract")}
    roster_hash = identifier(document, "confirmation_cases_sha256")
    if not re.fullmatch(r"[0-9a-f]{64}", roster_hash):
        raise ValueError("confirmation_cases_sha256: expected a lowercase SHA256 digest")
    protocol["confirmation_cases_sha256"] = roster_hash
    development = document.get("development")
    if not isinstance(development, list) or not development:
        raise ValueError("development: expected at least one candidate experiment")

    reports = {}
    candidate_receipts = set()
    ranking = []
    for experiment in development:
        result = evaluate(experiment, profiles=profiles)
        version = experiment["candidate_version"]
        if version in reports:
            raise ValueError("duplicate candidate version")
        if reports:
            if any(experiment[k] != first[k] for k in ("profile", "scope", "baseline_version", "evidence_kind")):
                raise ValueError("development experiments must share profile, scope, baseline and evidence kind")
            if _baseline(experiment) != baseline:
                raise ValueError("development experiments must share cases, snapshots and baseline observations")
        else:
            first = experiment
            baseline = _baseline(first)
        receipts = _receipts(experiment, ("candidate",))
        if candidate_receipts & receipts:
            raise ValueError("candidate evidence reused across strategies")
        candidate_receipts.update(receipts)
        reports[version] = result
        if result["verdict"] in {"test_further", "recommend_review"}:
            paired = result["paired"]
            # All candidates share a baseline and denominator. Final tie-break is stable.
            ranking.append((paired["regressed"] - paired["improved"], paired["regressed"],
                            result["metrics"]["candidate"]["compute_cost"], version))

    winner = min(ranking)[-1] if ranking else None
    selection_id = _digest({"protocol": protocol, "inputs": {v: r["input_sha256"] for v, r in reports.items()},
                            "profile": result["profile_sha256"], "rules": result["rule_version"],
                            "selection_rule": "net-fixes/regressions/cost/version-v1"})
    output = {"schema": "perfit-rsi-study-result/v1", **protocol, "selection_sha256": selection_id,
              "selected_version": winner, "development": reports, "confirmation": None}
    confirmation = document.get("confirmation")
    if confirmation is None:
        return {**output, "status": "awaiting_confirmation" if winner else "no_eligible_candidate"}
    if not winner:
        raise ValueError("confirmation supplied without an eligible candidate")
    if document.get("selection_sha256") != selection_id:
        raise ValueError("confirmation requires selection_sha256 from the development result")
    obj(confirmation, "confirmation")
    if confirmation.get("candidate_version") != winner or any(
        confirmation.get(k) != first[k] for k in ("profile", "scope", "baseline_version")
    ):
        raise ValueError("confirmation does not match the selected comparison")
    confirmed = evaluate(confirmation, profiles=profiles)
    fresh = _baseline(confirmation)
    if (baseline.keys() & fresh.keys() or
        {v[0] for v in baseline.values()} & {v[0] for v in fresh.values()} or
        (_receipts(first, ("baseline",)) | candidate_receipts) & _receipts(confirmation, ("baseline", "candidate"))):
        raise ValueError("confirmation reuses development cases, snapshots or evidence")
    if confirmation_digest(confirmation["pairs"]) != roster_hash:
        raise ValueError("confirmation cases differ from the frozen roster")
    status = confirmed["verdict"]
    if status == "recommend_review" and confirmed["paired"]["interval_95"]["lower"] <= 0:
        status = "insufficient_evidence"
        output["reason"] = "The paired 95% interval on the confirmation cohort includes zero."
    return {**output, "status": status, "confirmation": confirmed}

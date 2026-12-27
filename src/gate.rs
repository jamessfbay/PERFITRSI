//! CI admission to human review, with the evidence behind each primary outcome.

use crate::evaluate_detailed;
use serde_json::{json, Value};

/// Recompute the review from the experiment and its host profile. The Boolean is
/// true only for a candidate eligible for human review. The report includes
/// every submitted case, even when a missing observation blocks the decision.
pub fn review_gate(doc: &Value, manifest: Option<&Value>) -> Result<(bool, Value), String> {
    let review = evaluate_detailed(doc, manifest)?;
    let primary = review["score_diagnostics"]["primary_metric"]
        .as_str()
        .ok_or("review is missing its primary metric")?;
    let pairs = doc["pairs"].as_array().ok_or("pairs: expected array")?;
    let mut case_audit = Vec::with_capacity(pairs.len());
    for pair in pairs {
        let baseline = &pair["baseline"];
        let candidate = &pair["candidate"];
        let before = baseline[primary].as_bool();
        let after = candidate[primary].as_bool();
        let outcome = match (before, after) {
            (Some(false), Some(true)) => "fix",
            (Some(true), Some(false)) => "regression",
            (Some(true), Some(true)) => "both_passed",
            (Some(false), Some(false)) => "both_failed",
            _ => "unscored",
        };
        case_audit.push(json!({
            "case_id": pair["case_id"],
            "snapshot_id": pair["snapshot_id"],
            "baseline_evidence_id": baseline["evidence_id"],
            "candidate_evidence_id": candidate["evidence_id"],
            "baseline_primary": before,
            "candidate_primary": after,
            "outcome": outcome
        }));
    }
    let ready = review["verdict"] == "recommend_review";
    let report = json!({
        "schema": "perfit-rsi-review-gate/v1",
        "status": if ready { "ready_for_human_review" } else { "blocked" },
        "case_audit": case_audit,
        "review": review
    });
    Ok((ready, report))
}

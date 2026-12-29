//! CI admission to human review, with the evidence behind each primary outcome.

use crate::engine::{evaluate_cohort, GatePolicy};
use serde_json::{json, Value};

/// Recompute the review from the experiment and its host profile. The Boolean is
/// true only for a candidate eligible for human review. The report includes
/// every submitted case, even when a missing observation blocks the decision.
pub fn review_gate(doc: &Value, manifest: Option<&Value>) -> Result<(bool, Value), String> {
    review_gate_with_policy(doc, manifest, &GatePolicy::default(), None)
}

/// A standalone review uses one fixed panel. The runtime allocates a decreasing
/// share of the scope's error budget to each new shadow attempt.
pub fn review_gate_with_policy(
    doc: &Value,
    manifest: Option<&Value>,
    policy: &GatePolicy,
    attempt: Option<u64>,
) -> Result<(bool, Value), String> {
    policy.validate()?;
    if attempt == Some(0) {
        return Err("attempt must start at one".into());
    }
    let mut review = evaluate_cohort(doc, manifest, true, policy)?;
    let d = &review["score_diagnostics"];
    let wins = d["counts"]["improved"].as_u64().unwrap() as usize;
    let losses = d["counts"]["regressed"].as_u64().unwrap() as usize;
    let missing = d["total_pairs"].as_u64().unwrap() - d["comparable_pairs"].as_u64().unwrap();
    let net = wins as i64 - losses as i64;
    let alpha =
        policy.alpha_bps as f64 / 10_000. / attempt.map_or(1., |i| i as f64 * (i as f64 + 1.));
    let graded = policy.measurement.as_ref().filter(|m| m.repeats > 0);
    let p = if graded.is_some() {
        crate::measurement::bound(
            d["absolute_gain"].as_f64().unwrap_or_default(),
            d["comparable_pairs"].as_u64().unwrap(),
        )
    } else {
        crate::interval::upper_tail(wins, wins + losses, 0.5)
    };
    let significant = p + 1e-18 <= alpha;
    review["admission"] = json!({"method":"one_sided_paired_sign_fixed_n/v1","policy":policy,
        "shadow_attempt":attempt,"alpha":alpha,"p_value":p,"significant":significant,
        "missing_primary_net_bounds":[net-missing as i64,net+missing as i64]});
    if graded.is_some() {
        review["admission"]
            .as_object_mut()
            .unwrap()
            .remove("missing_primary_net_bounds");
        review["admission"]["method"] = json!("one_sided_paired_hoeffding_fixed_n/v1");
    }
    if review["verdict"] == "recommend_review" && !significant {
        review["verdict"] = json!("insufficient_evidence");
        review["decision"]["passed"] = json!(false);
        let reason =
            json!("Insufficient paired evidence at the allocated one-sided significance level.");
        for path in ["/reasons", "/decision/reasons"] {
            review
                .pointer_mut(path)
                .unwrap()
                .as_array_mut()
                .unwrap()
                .push(reason.clone());
        }
    }
    let primary = review["score_diagnostics"]["primary_metric"]
        .as_str()
        .ok_or("review is missing its primary metric")?;
    let pairs = doc["pairs"].as_array().ok_or("pairs: expected array")?;
    let mut case_audit = Vec::with_capacity(pairs.len());
    for pair in pairs {
        let baseline = &pair["baseline"];
        let candidate = &pair["candidate"];
        if let Some(m) = graded {
            let a = m.score(baseline, primary)?.map(|(v, _)| v);
            let b = m.score(candidate, primary)?.map(|(v, _)| v);
            let outcome = match (&a, &b) {
                (Some(a), Some(b)) if b > a => "fix",
                (Some(a), Some(b)) if b < a => "regression",
                (Some(_), Some(_)) => "tied",
                _ => "unscored",
            };
            case_audit.push(json!({"case_id":pair["case_id"],"snapshot_id":pair["snapshot_id"],"baseline_evidence_id":baseline["evidence_id"],
                 "candidate_evidence_id":candidate["evidence_id"],"baseline_primary":a.as_ref().map(crate::engine::finite).transpose()?,
                 "candidate_primary":b.as_ref().map(crate::engine::finite).transpose()?,"outcome":outcome}));
            continue;
        }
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

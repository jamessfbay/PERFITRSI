use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn shadow_pairs() -> Value {
    let mut doc: Value = serde_json::from_str(include_str!("../examples/generic.json")).unwrap();
    let template = doc["pairs"][0].clone();
    let rows: Vec<_> = (0..30)
        .map(|i| {
            let mut pair = template.clone();
            pair["case_id"] = json!(format!("ticket-{i}"));
            pair["snapshot_id"] = json!(format!("intake-{i}"));
            pair["baseline"]["evidence_id"] = json!(format!("before-{i}"));
            pair["candidate"]["evidence_id"] = json!(format!("after-{i}"));
            // Cases 20..23 are fixes, 23 is a regression and 24..30 are shared errors.
            pair["baseline"]["correct_route"] = json!(i < 20 || i == 23);
            pair["candidate"]["correct_route"] = json!(i < 23);
            pair
        })
        .collect();
    doc["evidence_kind"] = json!("shadow");
    doc["pairs"] = json!(rows);
    doc
}

fn cli(action: &str, doc: &Value) -> Output {
    let profiles = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/examples/generic-profiles.json"
    );
    let mut child = Command::new(env!("CARGO_BIN_EXE_rsi"))
        .args([action, "--profiles", profiles, "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&serde_json::to_vec(doc).unwrap())
        .unwrap();
    child.wait_with_output().unwrap()
}

fn gate(doc: &Value, expected_code: i32) -> Value {
    let out = cli("review-gate", doc);
    assert_eq!(
        out.status.code(),
        Some(expected_code),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

#[test]
fn admits_shadow_to_human_review_with_case_level_fixes_and_overrides() {
    let mut doc = shadow_pairs();
    for i in 14..20 {
        doc["pairs"][i]["baseline"]["correct_route"] = json!(false);
    }
    let report = gate(&doc, 0);
    assert_eq!(report["status"], "ready_for_human_review");
    assert_eq!(report["review"]["verdict"], "recommend_review");
    assert_eq!(
        report["review"]["score_diagnostics"]["counts"]["improved"],
        9
    );
    assert_eq!(
        report["review"]["score_diagnostics"]["counts"]["regressed"],
        1
    );
    let audit = report["case_audit"].as_array().unwrap();
    assert_eq!(audit.len(), 30);
    assert_eq!(audit[0]["outcome"], "both_passed");
    assert_eq!(audit[20]["outcome"], "fix");
    assert_eq!(audit[24]["outcome"], "both_failed");
    assert_eq!(
        audit[23],
        json!({
            "case_id":"ticket-23", "snapshot_id":"intake-23",
            "baseline_evidence_id":"before-23", "candidate_evidence_id":"after-23",
            "baseline_primary":true, "candidate_primary":false, "outcome":"regression"
        })
    );
}

#[test]
fn blocks_offline_results_small_samples_missing_observations_and_hard_vetoes() {
    let mut doc = shadow_pairs();
    doc["evidence_kind"] = json!("replay");
    let replay = gate(&doc, 1);
    assert_eq!(replay["status"], "blocked");
    assert_eq!(replay["review"]["verdict"], "test_further");
    doc["evidence_kind"] = json!("shadow");
    doc["pairs"].as_array_mut().unwrap().pop();
    assert_eq!(gate(&doc, 1)["review"]["verdict"], "insufficient_evidence");
    let mut doc = shadow_pairs();
    doc["pairs"][0]["candidate"]["correct_route"] = Value::Null;
    let incomplete = gate(&doc, 1);
    assert_eq!(incomplete["review"]["verdict"], "insufficient_evidence");
    assert_eq!(incomplete["case_audit"][0]["outcome"], "unscored");
    assert!(incomplete["case_audit"][0]["candidate_primary"].is_null());
    assert_eq!(incomplete["case_audit"][23]["outcome"], "regression");
    doc["pairs"][0]["candidate"]["correct_route"] = json!(true);
    doc["pairs"][0]["candidate"]["cost"] = Value::Null;
    assert_eq!(gate(&doc, 1)["review"]["verdict"], "insufficient_evidence");
    doc["pairs"][0]["candidate"]["contract_passed"] = json!(false);
    assert_eq!(gate(&doc, 1)["review"]["verdict"], "reject");
    assert!(cli("review", &doc).status.success());
}

#[test]
fn refuses_to_trust_an_already_computed_or_invented_verdict() {
    let out = cli("review-gate", &json!({"verdict":"recommend_review"}));
    assert_eq!(out.status.code(), Some(2));
    assert!(out.stdout.is_empty());
    let error: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert!(error["error"].is_string());
}

#[test]
fn blocks_weak_evidence_even_when_the_relative_gain_passes() {
    let doc = shadow_pairs();
    let report = gate(&doc, 1);
    assert_eq!(report["review"]["admission"]["p_value"], 0.3125);
    assert_eq!(report["review"]["verdict"], "insufficient_evidence");
}

#[test]
fn power_and_configured_sample_thresholds() {
    let p = perfit_rsi::sign_power(5, 0.8, 0.05).unwrap();
    assert_eq!(p["required_fixes"], 5);
    assert!((p["power"].as_f64().unwrap() - 0.8f64.powi(5)).abs() < 1e-12);
    assert_eq!(perfit_rsi::sign_power(1, 0.8, 0.05).unwrap()["power"], 0.);
    let doc = shadow_pairs();
    let profile = perfit_rsi::parse(include_str!("../examples/generic-profiles.json")).unwrap();
    let policy = perfit_rsi::GatePolicy {
        min_pairs: 60,
        ..Default::default()
    };
    let (_, report) =
        perfit_rsi::review_gate_with_policy(&doc, Some(&profile), &policy, None).unwrap();
    assert!(report["review"]["reasons"][0]
        .as_str()
        .unwrap()
        .contains("60 comparable"));
    let raw = cli("review", &doc);
    let review: Value = serde_json::from_slice(&raw.stdout).unwrap();
    assert_eq!(review["verdict"], "insufficient_evidence");
}

#[test]
fn parser_limits_and_differential_roundtrip() {
    assert!(perfit_rsi::parse(&"1".repeat(257)).is_err());
    assert!(perfit_rsi::parse(&" ".repeat(perfit_rsi::MAX_INPUT + 1)).is_err());
    for i in 0..2048 {
        let value =
            json!({"unicode":["🫐",i,format!("field-{i}"),null,i%2==0],"nested":{"n":i-1024}});
        let encoded = serde_json::to_string(&value).unwrap();
        assert_eq!(
            perfit_rsi::parse(&encoded).unwrap(),
            serde_json::from_str::<Value>(&encoded).unwrap()
        );
    }
}

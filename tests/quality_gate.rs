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

#[test]
fn continuous_gate_blocks_rare_slices_tails_drift_and_pseudoreplication() {
    use perfit_rsi::{review_gate_with_policy, GatePolicy, Measurement};
    let mut doc = shadow_pairs();
    let manifest = perfit_rsi::parse(include_str!("../examples/generic-profiles.json")).unwrap();
    let policy = GatePolicy {
        measurement: Some(Measurement {
            repeats: 1,
            groups: vec!["large".into(), "small".into()],
            min_group_pairs: 3,
            latency_metric: Some("latency".into()),
            judge_version: Some("v3".into()),
            ..Default::default()
        }),
        ..Default::default()
    };
    let assess = |d: &Value| review_gate_with_policy(d, Some(&manifest), &policy, None);
    for (i, p) in doc["pairs"].as_array_mut().unwrap().iter_mut().enumerate() {
        p["group"] = json!(if i < 3 { "small" } else { "large" });
        for arm in ["baseline", "candidate"] {
            p[arm]["judge_version"] = json!("v3");
            p[arm]["latency"] = json!(10);
            p[arm]["correct_route"] = json!(if arm == "candidate" { 0.9 } else { 0.1 });
        }
    }
    let (ready, good) = assess(&doc).unwrap();
    assert!(ready);
    assert_eq!(good["review"]["slices"]["groups"]["small"]["pairs"], 3);
    let mut tail = doc.clone();
    tail["pairs"][0]["candidate"]["latency"] = json!(1000);
    let (_, report) = assess(&tail).unwrap();
    assert_eq!(report["review"]["verdict"], "reject");
    assert_eq!(report["review"]["slices"]["latency"]["p99"]["breach"], true);
    assert_eq!(
        report["review"]["slices"]["latency"]["p95"]["breach"],
        false
    );
    let mut harmed = doc.clone();
    for i in 0..3 {
        harmed["pairs"][i]["candidate"]["correct_route"] = json!(0.);
    }
    let (_, report) = assess(&harmed).unwrap();
    assert_eq!(report["review"]["verdict"], "reject");
    assert_eq!(
        report["review"]["slices"]["groups"]["small"]["breach"],
        true
    );
    let mut missing = doc.clone();
    missing["pairs"][0]["group"] = json!("large");
    assert_eq!(
        assess(&missing).unwrap().1["review"]["verdict"],
        "insufficient_evidence"
    );
    let mut invalid = doc.clone();
    invalid["pairs"][0]["baseline"]["judge_version"] = json!("drift");
    assert!(assess(&invalid).is_err());
    invalid = doc.clone();
    invalid["pairs"][0]["baseline"]["correct_route"] = json!(1.01);
    assert!(assess(&invalid).is_err());
    let mut repeated = policy.clone();
    repeated.measurement.as_mut().unwrap().repeats = 20;
    doc["pairs"].as_array_mut().unwrap().truncate(4);
    for p in doc["pairs"].as_array_mut().unwrap() {
        for arm in ["baseline", "candidate"] {
            p[arm]["correct_route"] = json!(vec![p[arm]["correct_route"].clone(); 20]);
        }
    }
    let (_, report) = review_gate_with_policy(&doc, Some(&manifest), &repeated, None).unwrap();
    assert_eq!(report["review"]["score_diagnostics"]["comparable_pairs"], 4);
    assert_eq!(report["review"]["verdict"], "insufficient_evidence");
}

#[test]
fn milestone_floor_is_independent_of_the_primary_score() {
    use perfit_rsi::{review_gate_with_policy, GatePolicy, Measurement};
    let mut doc = shadow_pairs();
    let manifest = perfit_rsi::parse(include_str!("../examples/generic-profiles.json")).unwrap();
    let assess = |d: &Value, level| {
        let policy = GatePolicy {
            measurement: Some(Measurement {
                preserve_level: Some(level),
                ..Default::default()
            }),
            ..Default::default()
        };
        review_gate_with_policy(d, Some(&manifest), &policy, None)
    };
    for pair in doc["pairs"].as_array_mut().unwrap() {
        pair["baseline"]["correct_route"] = json!(false);
        pair["candidate"]["correct_route"] = json!(true);
        pair["baseline"]["milestone"] = json!(4);
        pair["candidate"]["milestone"] = json!(4);
    }
    doc["pairs"][0]["candidate"]["milestone"] = json!(3);
    assert!(assess(&doc, 3).unwrap().0);
    let (ready, report) = assess(&doc, 4).unwrap();
    assert!(!ready);
    assert_eq!(report["review"]["verdict"], "reject");
    assert_eq!(
        report["review"]["slices"]["milestone"]["lost_cases"],
        json!(["ticket-0"])
    );
    assert!(assess(&doc, 5).is_err());
    doc["pairs"][0]["candidate"]["milestone"] = Value::Null;
    assert_eq!(
        assess(&doc, 4).unwrap().1["review"]["verdict"],
        "insufficient_evidence"
    );
    doc["pairs"][0]["candidate"]["milestone"] = json!(-1);
    assert_eq!(assess(&doc, 0).unwrap().1["review"]["verdict"], "reject");
    doc["pairs"][0]["candidate"]["milestone"] = json!(5);
    assert!(assess(&doc, 4).is_err());
}

#[test]
fn repeated_case_loss_guard_uses_exact_means_and_inclusive_boundary() {
    use perfit_rsi::{review_gate_with_policy, GatePolicy, Measurement};
    let mut doc = shadow_pairs();
    let manifest = perfit_rsi::parse(include_str!("../examples/generic-profiles.json")).unwrap();
    let check = |doc: &Value, limit| {
        let policy = GatePolicy {
            measurement: Some(Measurement {
                repeats: 2,
                judge_version: Some("v1".into()),
                preserve_level: Some(4),
                max_case_loss_ppm: Some(limit),
                ..Default::default()
            }),
            ..Default::default()
        };
        review_gate_with_policy(doc, Some(&manifest), &policy, None)
    };
    for pair in doc["pairs"].as_array_mut().unwrap() {
        for arm in ["baseline", "candidate"] {
            pair[arm]["milestone"] = json!(4);
            pair[arm]["judge_version"] = json!("v1");
            pair[arm]["correct_route"] = if arm == "baseline" {
                json!([0, 0])
            } else {
                json!([1, 1])
            };
        }
    }
    doc["pairs"][0]["baseline"]["correct_route"] = json!([1, 1]);
    doc["pairs"][0]["candidate"]["correct_route"] = json!([0.98, 1]);
    assert!(check(&doc, 10_000).unwrap().0);
    let (admit, report) = check(&doc, 9_999).unwrap();
    assert!(!admit);
    assert_eq!(report["review"]["verdict"], "reject");
    assert_eq!(
        report["review"]["slices"]["case_loss"]["lost_cases"],
        json!(["ticket-0"])
    );
    assert!(check(&doc, 1_000_001).is_err());
}

#[test]
fn half_cost_is_exact_and_never_waives_quality_or_fresh_evidence() {
    use perfit_rsi::{review_gate_with_policy, GatePolicy, Measurement};
    let mut doc = shadow_pairs();
    let manifest = perfit_rsi::parse(include_str!("../examples/generic-profiles.json")).unwrap();
    let assess = |doc: &Value, required| {
        let policy = GatePolicy {
            min_cost_reduction_bps: Some(required),
            measurement: Some(Measurement {
                max_case_loss_ppm: Some(0),
                ..Default::default()
            }),
            ..Default::default()
        };
        review_gate_with_policy(doc, Some(&manifest), &policy, None)
    };
    for pair in doc["pairs"].as_array_mut().unwrap() {
        pair["baseline"]["correct_route"] = json!(false);
        pair["candidate"]["correct_route"] = json!(true);
        pair["baseline"]["cost"] = json!(2);
        pair["candidate"]["cost"] = json!(1);
    }
    let (ready, report) = assess(&doc, 5000).unwrap();
    assert!(ready);
    assert_eq!(report["review"]["decision"]["cost_target"]["met"], true);
    assert!(!assess(&doc, 5001).unwrap().0);
    assert!(assess(&doc, 10_001).is_err());
    assert!(assess(&doc, 0).is_err());
    doc["pairs"][0]["candidate"]["cost"] = json!(1.000001);
    let (ready, report) = assess(&doc, 5000).unwrap();
    assert!(!ready);
    assert_eq!(report["review"]["decision"]["cost_target"]["met"], false);
    doc["pairs"][0]["candidate"]["cost"] = Value::Null;
    assert_eq!(
        assess(&doc, 5000).unwrap().1["review"]["verdict"],
        "insufficient_evidence"
    );
    doc["pairs"][0]["candidate"]["cost"] = json!(0);
    doc["pairs"][0]["candidate"]["correct_route"] = json!(false);
    doc["pairs"][0]["baseline"]["correct_route"] = json!(true);
    assert_eq!(assess(&doc, 5000).unwrap().1["review"]["verdict"], "reject");
    for pair in doc["pairs"].as_array_mut().unwrap() {
        pair["baseline"]["correct_route"] = json!(false);
        pair["candidate"]["correct_route"] = json!(true);
        pair["baseline"]["cost"] = json!(0);
        pair["candidate"]["cost"] = json!(0);
    }
    assert!(!assess(&doc, 5000).unwrap().0);
}

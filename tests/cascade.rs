use perfit_rsi::{cascade_document, parse};
use serde_json::{json, Value};

fn fixture() -> Value {
    parse(include_str!("../examples/cascade.json")).unwrap()
}

fn specialist(task: &str) -> Value {
    json!({"task":task,"stage":"specialist","level":4,"score_ppm":800000,"cost_micros":1000,
        "evidence_id":format!("{task}-2")})
}

#[test]
fn requests_only_unresolved_cases_and_preserves_identity_on_restart() {
    let mut doc = fixture();
    let partial = cascade_document(&doc).unwrap();
    assert_eq!(partial["complete"], false);
    assert!(partial["mean_score_ppm"].is_null() && partial["reached"].is_null());
    assert_eq!(partial["next"].as_array().unwrap().len(), 1);
    assert_eq!(partial["next"][0]["task"], "beta");
    assert_eq!(partial["next"][0]["stage"], "specialist");
    doc["results"].as_array_mut().unwrap().reverse();
    assert_eq!(cascade_document(&doc).unwrap(), partial);
    doc["tasks"].as_array_mut().unwrap().reverse();
    assert_eq!(cascade_document(&doc).unwrap()["next"], partial["next"]);
    doc["session_id"] = json!("another-run");
    assert_ne!(cascade_document(&doc).unwrap()["next"], partial["next"]);
    doc["results"]
        .as_array_mut()
        .unwrap()
        .push(specialist("beta"));
    let complete = cascade_document(&doc).unwrap();
    assert_eq!(complete["complete"], true);
    assert_eq!(complete["reached"], 2);
    assert_eq!(complete["cost_micros"], 1200);
    assert_eq!(complete["mean_score_ppm"], 650000.);
}

#[test]
fn hidden_future_success_never_changes_a_stop_or_fills_a_gap() {
    let mut doc = fixture();
    doc["results"]
        .as_array_mut()
        .unwrap()
        .push(specialist("alpha"));
    assert!(cascade_document(&doc).is_err());
    doc["mode"] = json!("replay");
    let r = cascade_document(&doc).unwrap();
    assert_eq!(r["outcomes"][0]["stage"], "economy");
    assert_eq!(r["unused_results"], 1);
    assert_eq!(r["cost_micros"], 200);
    doc["results"].as_array_mut().unwrap().remove(0);
    let gap = cascade_document(&doc).unwrap();
    assert_eq!(gap["next"][0]["stage"], "economy");
    assert_eq!(gap["calls"], 1);
    assert!(gap["mean_score_ppm"].is_null());
    doc["mode"] = json!("plan");
    assert!(cascade_document(&doc).is_err());
}

#[test]
fn invalid_is_a_charged_failure_and_exhaustion_is_not_success() {
    let mut doc = fixture();
    let mut last = specialist("beta");
    last["level"] = json!(-1);
    last["score_ppm"] = json!(0);
    doc["results"].as_array_mut().unwrap().push(last);
    let r = cascade_document(&doc).unwrap();
    assert_eq!(r["calls"], 3);
    assert_eq!(r["cost_micros"], 1200);
    assert_eq!(r["reached"], 1);
    assert_eq!(r["outcomes"][1]["level"], 3);
    assert_eq!(r["outcomes"][1]["stage"], "economy");
    doc["results"][2]["score_ppm"] = json!(1);
    assert!(cascade_document(&doc).is_err());
}

#[test]
fn rejects_reused_ids_ambiguous_results_and_overflow() {
    for (pointer, value) in [
        ("/results/1/evidence_id", json!("a-1")),
        ("/results/1/task", json!("alpha")),
        ("/results/0/stage", json!("unknown")),
        ("/stages/1", json!("economy")),
        ("/results/1/cost_micros", json!(u64::MAX)),
        ("/results/0/level", json!(5)),
        ("/min_score_ppm", json!(1_000_001)),
        ("/target_level", json!(5)),
        ("/session_id", json!(" ")),
    ] {
        let mut doc = fixture();
        *doc.pointer_mut(pointer).unwrap() = value;
        assert!(cascade_document(&doc).is_err(), "{pointer}");
    }
}

#[test]
fn segment_routes_are_frozen_and_skip_unrequested_stages() {
    let mut doc = fixture();
    doc["routing"] = json!({"segments":{"alpha":"standard","beta":"priority"},
        "paths":{"standard":["economy","specialist"],"priority":["specialist"]}});
    doc["results"].as_array_mut().unwrap().pop();
    let p = cascade_document(&doc).unwrap();
    assert_eq!(p["next"][0]["stage"], "specialist");
    doc["routing"]["paths"]["priority"] = json!(["economy", "specialist"]);
    let q = cascade_document(&doc).unwrap();
    assert_eq!(q["next"][0]["stage"], "economy");
    assert_ne!(p["policy_sha256"], q["policy_sha256"]);
    doc["routing"]["segments"]["beta"] = json!("missing");
    assert!(cascade_document(&doc).is_err());
}

#[test]
fn refinement_does_not_trade_score_for_level_or_level_for_score() {
    let mut doc = fixture();
    doc["routing"] = json!({"preserve_both":true,"refine_from_level":3});
    doc["target_level"] = json!(4);
    doc["results"][1]["level"] = json!(2);
    let mut alt = specialist("alpha");
    alt["score_ppm"] = json!(400000);
    doc["results"].as_array_mut().unwrap().push(alt);
    let r = cascade_document(&doc).unwrap();
    assert_eq!(r["calls"], 3);
    assert_eq!(r["complete"], true);
    assert_eq!(r["outcomes"][0]["stage"], "economy");
    doc["results"][2]["score_ppm"] = json!(900000);
    doc["results"][2]["level"] = json!(2);
    assert_eq!(
        cascade_document(&doc).unwrap()["outcomes"][0]["stage"],
        "economy"
    );
    doc["results"][2]["level"] = json!(4);
    assert_eq!(
        cascade_document(&doc).unwrap()["outcomes"][0]["stage"],
        "specialist"
    );
    doc["routing"]["preserve_both"] = json!(false);
    assert!(cascade_document(&doc).is_err());
}

#[test]
fn frozen_floors_and_near_miss_jump_are_checked_before_dispatch() {
    let mut doc = fixture();
    doc["stages"] = json!(["economy", "middle", "specialist"]);
    doc["routing"] = json!({"floors":{"alpha":{"level":4,"score_ppm":600000},
        "beta":{"level":4,"score_ppm":1000000}},"direct_on_near_miss":true});
    let report = cascade_document(&doc).unwrap();
    assert_eq!(report["next"][0]["stage"], "specialist");
    assert_eq!(report["next"][1]["stage"], "middle");
    let mut bad = doc.clone();
    let mut extra = specialist("alpha");
    extra["stage"] = json!("middle");
    bad["results"].as_array_mut().unwrap().push(extra);
    assert!(cascade_document(&bad).is_err());
    bad["mode"] = json!("replay");
    let replay = cascade_document(&bad).unwrap();
    assert_eq!(replay["unused_results"], 1);
    assert_eq!(replay["next"], report["next"]);
    doc["results"]
        .as_array_mut()
        .unwrap()
        .push(specialist("alpha"));
    let solved = cascade_document(&doc).unwrap();
    assert_eq!(solved["outcomes"][0]["reached"], true);
    assert_eq!(solved["cost_micros"], 1200);
    doc["routing"]["floors"]["alpha"]["score_ppm"] = json!(900000);
    let missed = cascade_document(&doc).unwrap();
    assert_ne!(missed["policy_sha256"], report["policy_sha256"]);
    assert_eq!(missed["outcomes"][0]["reached"], false);
    doc["routing"]["floors"]["alpha"]["score_ppm"] = json!(1000001);
    assert!(cascade_document(&doc).is_err());
    doc["routing"]["floors"]
        .as_object_mut()
        .unwrap()
        .remove("alpha");
    assert!(cascade_document(&doc).is_err());
    doc["routing"] = json!({"direct_on_near_miss":true});
    assert!(cascade_document(&doc).is_err());
}

#[test]
fn task_floors_can_only_tighten_global_minimums() {
    let mut doc = fixture();
    let base = cascade_document(&doc).unwrap();
    let low = json!({"level":0,"score_ppm":0});
    doc["routing"] = json!({"floors":{"alpha":low,"beta":low}});
    let constrained = cascade_document(&doc).unwrap();
    assert_eq!(base["outcomes"], constrained["outcomes"]);
    assert_eq!(constrained["next"][0]["task"], "beta");
    assert_ne!(base["policy_sha256"], constrained["policy_sha256"]);
}

fn panel() -> Value {
    parse(include_str!("../examples/cascade-panel.json")).unwrap()
}

fn wave(doc: &mut Value) {
    let state = perfit_rsi::cascade_panel(doc).unwrap();
    for req in state["next"].as_array().unwrap() {
        let task = req["task"].as_str().unwrap();
        let stage = req["stage"].as_str().unwrap();
        let mut obs = specialist(task);
        if stage == "economy" {
            obs["stage"] = json!(stage);
            obs["cost_micros"] = json!(500);
            obs["evidence_id"] = json!(format!("{task}-1"));
        }
        doc["results"].as_array_mut().unwrap().push(json!({
            "request_id":req["request_id"],"observation":obs
        }));
    }
}

#[test]
fn single_policy_half_cost_requires_complete_valid_lossless_comparisons() {
    use perfit_rsi::cascade_panel;
    let mut doc = panel();
    let pending = cascade_panel(&doc).unwrap();
    assert!(pending["shared_saves_half"].is_null());
    assert_eq!(pending["comparisons"], json!({}));
    wave(&mut doc);
    let qualifies = |d: &Value| {
        cascade_panel(d).unwrap()["comparisons"]["candidate"]["observed_half_cost_without_loss"]
            == true
    };
    assert!(qualifies(&doc));
    assert_eq!(cascade_panel(&doc).unwrap()["shared_saves_half"], false);
    for (field, value) in [("score_ppm", 799999), ("level", 3), ("cost_micros", 501)] {
        let mut changed = doc.clone();
        changed["results"][0]["observation"][field] = json!(value);
        assert!(!qualifies(&changed));
    }
    for receipt in doc["results"].as_array_mut().unwrap() {
        if receipt["observation"]["stage"] == "specialist" {
            receipt["observation"]["level"] = json!(-1);
            receipt["observation"]["score_ppm"] = json!(0);
        }
    }
    assert!(!qualifies(&doc));
}

#[test]
fn shared_draw_uses_one_request_and_counts_paid_work_once() {
    use perfit_rsi::cascade_panel;
    let mut doc = panel();
    wave(&mut doc);
    doc["results"][2]["observation"]["level"] = json!(3);
    let done = cascade_panel(&doc).unwrap();
    assert_eq!(done["calls"], 4);
    assert_eq!(done["separate_calls"], 5);
    assert_eq!(done["cost_micros"], 3000);
    assert_eq!(done["separate_cost_micros"], 4000);
    assert_eq!(
        done["policies"]["candidate"]["outcomes"][1]["stage"],
        "specialist"
    );
    assert_eq!(
        done["comparisons"]["candidate"]["observed_half_cost_without_loss"],
        false
    );
    doc["results"].as_array_mut().unwrap().reverse();
    assert_eq!(done, cascade_panel(&doc).unwrap());
    doc["results"].as_array_mut().unwrap().remove(0);
    let partial = cascade_panel(&doc).unwrap();
    assert_eq!(partial["next"].as_array().unwrap().len(), 1);
    assert_eq!(partial["next"][0]["stage"], "specialist");
    wave(&mut doc);
    assert_eq!(done, cascade_panel(&doc).unwrap());
}

#[test]
fn panel_rejects_mixed_bindings_duplicate_draws_and_unrequested_results() {
    use perfit_rsi::cascade_panel;
    let mut doc = panel();
    wave(&mut doc);
    for (field, value) in [
        ("/execution_sha256", json!("b".repeat(64))),
        ("/session_id", json!("another")),
        ("/sampling", json!("independent")),
        ("/results/1/observation/evidence_id", json!("alpha-1")),
        ("/policies/candidate/routing/floors/beta/level", json!(2)),
        ("/results/1/request_id", json!("unknown")),
    ] {
        let mut bad = doc.clone();
        *bad.pointer_mut(field).unwrap() = value;
        assert!(cascade_panel(&bad).is_err(), "{field}");
    }
    let mut duplicate = doc.clone();
    duplicate["results"]
        .as_array_mut()
        .unwrap()
        .push(doc["results"][0].clone());
    assert!(cascade_panel(&duplicate).is_err());
    doc["results"][0]["observation"]["score_ppm"] = json!(0);
    let req = cascade_panel(&doc).unwrap()["next"][0].clone();
    assert_eq!(req["stage"], "middle");
    doc["results"].as_array_mut().unwrap().push(json!({
        "request_id":req["request_id"],
        "observation":{"task":"alpha","stage":"middle","level":4,"score_ppm":800000,
                       "evidence_id":"alpha-middle","cost_micros":600}
    }));
    assert!(cascade_panel(&doc).unwrap()["complete"] == true);
    doc["results"][0]["observation"]["score_ppm"] = json!(800000);
    assert!(cascade_panel(&doc).is_err());
}

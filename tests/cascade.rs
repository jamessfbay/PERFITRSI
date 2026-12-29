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

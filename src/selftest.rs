//! Known-answer synthetic cases embedded in the standalone executable.
use perfit_rsi::{
    confirmation_digest, confirmation_units_digest, evaluate, evaluate_detailed, evaluate_study,
};
use serde_json::{json, Value};

fn cohort(
    template: &str,
    primary: &str,
    baseline: usize,
    candidate: usize,
    overlap: usize,
) -> Value {
    let mut doc: Value = serde_json::from_str(template).expect("bundled fixture");
    let sample = doc["pairs"][0].clone();
    let mut pairs = Vec::new();
    for i in 0..30 {
        let mut pair = sample.clone();
        pair["case_id"] = json!(format!("case-{i}"));
        pair["snapshot_id"] = json!(format!("snapshot-{i}"));
        for arm in ["baseline", "candidate"] {
            pair[arm]["evidence_id"] = json!(format!("{arm}-{i}"));
        }
        pair["baseline"][primary] = json!(i < baseline);
        pair["candidate"][primary] =
            json!(i < overlap || (baseline..baseline + candidate - overlap).contains(&i));
        pairs.push(pair);
    }
    doc["pairs"] = json!(pairs);
    doc["evidence_kind"] = json!("shadow");
    doc
}

fn check(name: &str, report: Result<Value, String>, expected: Value) -> Value {
    match report {
        Ok(value) => {
            let mut actual = json!({});
            for key in expected.as_object().unwrap().keys() {
                let path = format!("/{}", key.replace('.', "/"));
                let Some(field) = value.pointer(&path) else {
                    return json!({"name":name,"expected":expected,"passed":false,"error":format!("missing {path}")});
                };
                actual[key] = field.clone();
            }
            json!({"name":name,"expected":expected,"passed":actual==expected,"actual":actual})
        }
        Err(error) => json!({"name":name,"expected":expected,"passed":false,"error":error}),
    }
}

fn study_check(mut dev: Value, v2: bool) -> Result<Value, String> {
    let mut held = dev.clone();
    for (i, p) in held["pairs"].as_array_mut().unwrap().iter_mut().enumerate() {
        p["case_id"] = json!(format!("held-{i}"));
        p["snapshot_id"] = json!(format!("held-snapshot-{i}"));
        for arm in ["baseline", "candidate"] {
            p[arm]["evidence_id"] = json!(format!("held-{arm}-{i}"));
        }
    }
    let roster = if v2 {
        for experiment in [&mut dev, &mut held] {
            for pair in experiment["pairs"].as_array_mut().unwrap() {
                pair["unit_id"] = pair["case_id"].clone();
            }
        }
        confirmation_units_digest(held["pairs"].as_array().unwrap())?
    } else {
        confirmation_digest(held["pairs"].as_array().unwrap())?
    };
    dev["evidence_kind"] = json!("synthetic");
    let mut study = json!({"schema":"perfit-rsi-study/v1","study_id":"check","budget_id":"equal",
        "acceptance_contract":"separate","cost_unit":"calls","confirmation_cases_sha256":roster,
        "development":[dev]});
    if v2 {
        study["schema"] = json!("perfit-rsi-study/v2");
        study["case_unit"] = json!("issue");
        study["sampling_design"] = json!("fixed_iid_pairs");
    }
    let selection = evaluate_study(&study, None)?;
    study["selection_sha256"] = selection["selection_sha256"].clone();
    study["confirmation"] = held;
    let pass = evaluate_study(&study, None)?;
    for pair in study["confirmation"]["pairs"].as_array_mut().unwrap() {
        pair["candidate"]["accepted"] = json!(false);
        pair["baseline"]["accepted"] = json!(true);
    }
    let fail = evaluate_study(&study, None)?;
    Ok(
        json!({"selection":selection["status"],"selected":selection["selected_version"],
              "fresh_improvement":pass["status"],"fresh_regression":fail["status"]}),
    )
}

pub fn run() -> Value {
    let cto = |b, c, o| cohort(include_str!("../examples/cto.json"), "accepted", b, c, o);
    let bi = || {
        cohort(
            include_str!("../examples/bi.json"),
            "correct_handoff",
            10,
            20,
            10,
        )
    };
    let support = || {
        cohort(
            include_str!("../examples/generic.json"),
            "correct_route",
            10,
            20,
            10,
        )
    };
    let profiles: Value =
        serde_json::from_str(include_str!("../examples/generic-profiles.json")).unwrap();
    let mut checks = Vec::new();
    let mut trial = |name: &str, doc: Value, expected: Value| {
        checks.push(check(name, evaluate(&doc, Some(&profiles)), expected));
    };
    for (mode, verdict) in [
        ("synthetic", "test_further"),
        ("replay", "test_further"),
        ("shadow", "recommend_review"),
        ("observed", "recommend_review"),
    ] {
        let mut doc = bi();
        doc["evidence_kind"] = json!(mode);
        trial(&format!("bi-{mode}"), doc, json!({"verdict":verdict}));
    }

    trial(
        "cto-high-baseline-below-threshold",
        cto(29, 30, 29),
        json!({"verdict":"reject"}),
    );
    trial(
        "cto-zero-baseline-success",
        cto(0, 10, 0),
        json!({"verdict":"recommend_review","decision.relative_gain":null}),
    );
    for (name, shared) in [("retained-old-successes", 12), ("lost-old-successes", 0)] {
        trial(
            name,
            cto(12, 18, shared),
            json!({"verdict":"recommend_review","paired.both_passed":shared,
            "paired.improved":18-shared,"paired.regressed":12-shared,"paired.both_failed":shared}),
        );
    }
    for (unit, cost) in [("dollars", 0.01), ("cents", 1.0)] {
        let mut doc = cto(15, 16, 15);
        for p in doc["pairs"].as_array_mut().unwrap() {
            p["baseline"]["cost"] = json!(0);
            p["candidate"]["cost"] = json!(cost);
        }
        trial(
            &format!("zero-cost-to-paid-{unit}"),
            doc,
            json!({"verdict":"reject"}),
        );
    }
    let mut doc = cto(12, 18, 12);
    doc["pairs"][0]["candidate"]["cost"] = Value::Null;
    trial(
        "missing-observation",
        doc.clone(),
        json!({"verdict":"insufficient_evidence"}),
    );
    doc["pairs"].as_array_mut().unwrap().truncate(1);
    doc["pairs"][0]["candidate"]["contract_passed"] = json!(false);
    trial(
        "contract-failure-even-with-missing-cost",
        doc,
        json!({"verdict":"reject"}),
    );
    let mut doc = bi();
    doc["pairs"][0]["candidate"]["policy_violations"] = json!(1);
    trial("policy-violation", doc, json!({"verdict":"reject"}));
    let mut doc = support();
    doc["evidence_kind"] = json!("synthetic");
    trial(
        "custom-profile-passes",
        doc.clone(),
        json!({"verdict":"test_further"}),
    );
    for (metric, value) in [("coverage", json!(0.5)), ("transfer_count", json!(3))] {
        let mut guarded = doc.clone();
        for p in guarded["pairs"].as_array_mut().unwrap() {
            p["candidate"][metric] = value.clone();
        }
        trial(
            &format!("custom-guard-{metric}"),
            guarded,
            json!({"verdict":"reject"}),
        );
    }
    checks.push(check(
        "cto-one-fix-blocked",
        perfit_rsi::review_gate(&cto(20, 21, 20), None).map(|(_, v)| v),
        json!({"review.verdict":"insufficient_evidence","review.admission.p_value":0.5}),
    ));
    checks.push(check("study-independent-confirmation",study_check(cto(0,30,0),false),
        json!({"selection":"awaiting_confirmation","selected":"v2","fresh_improvement":"recommend_review","fresh_regression":"reject"})));
    checks.push(check("v2-independent-issue-confirmation",study_check(cto(12,20,12),true),
        json!({"selection":"awaiting_confirmation","selected":"v2","fresh_improvement":"recommend_review","fresh_regression":"reject"})));
    let mut partial = cto(12, 18, 0);
    partial["pairs"][0]["candidate"]["cost"] = Value::Null;
    checks.push(check(
        "missing-cost-visible-transitions",
        evaluate_detailed(&partial, None),
        json!({"verdict":"insufficient_evidence","score_diagnostics.comparable_pairs":30,
               "score_diagnostics.counts.improved":18,"score_diagnostics.counts.regressed":12}),
    ));
    partial["pairs"][0]["candidate"]["accepted"] = Value::Null;
    checks.push(check("missing-primary-abstains", evaluate_detailed(&partial, None),
        json!({"verdict":"insufficient_evidence","score_diagnostics.comparable_pairs":29,
               "score_diagnostics.primary_gain_gate_met":null,"score_diagnostics.interval_95":null})));
    let plan = perfit_rsi::SearchPlan {
        candidates: &["candidate"],
        sizes: [2, 1],
        minimum_deltas: [1, 0],
        budget: 6,
        order: perfit_rsi::ReadOrder::SessionHistory,
    };
    let session_check = (|| {
        let mut session = perfit_rsi::SearchSession::new("self-test/v1", plan.sizes)?;
        let first = session.search("self-test/v1", "baseline", &plan, |id, _, _| {
            Ok(id == "candidate")
        })?;
        let second = session.search("self-test/v1", "baseline", &plan, |_, _, _| {
            Err("unexpected repeat read".into())
        })?;
        Ok::<_, perfit_rsi::SearchError>(
            json!({"picked":first["candidate"],"repeat_reads":second["cells_read"]}),
        )
    })();
    checks.push(check(
        "exact-search-and-paid-receipt-reuse",
        session_check.map_err(|e| e.to_string()),
        json!({"picked":"candidate","repeat_reads":0}),
    ));
    let example = perfit_rsi::parse(include_str!("../examples/sweep.json"))
        .and_then(|v| perfit_rsi::sweep_document(&v));
    checks.push(check(
        "archived-threshold-sensitivity",
        example,
        json!({"winners":[[1,0,-1]],"role":"descriptive_only"}),
    ));
    let batch = (|| {
        let mut session = perfit_rsi::SearchSession::new("batch-demo", [32, 1])?;
        let plan = perfit_rsi::SearchPlan {
            candidates: &["v2"],
            sizes: [32, 1],
            minimum_deltas: [16, -1],
            budget: 48,
            order: perfit_rsi::ReadOrder::SessionHistory,
        };
        session.search_batched("batch-demo", "v1", &plan, 32, |id, _, indices| {
            Ok(vec![id == "v2"; indices.len()])
        })
    })();
    checks.push(check(
        "safe-batch-stops-on-first-proof",
        batch.map_err(|e: perfit_rsi::SearchError| e.to_string()),
        json!({"candidate":"v2","cells_read":48,"host_calls":2}),
    ));
    let ensemble = (|| {
        let calibration = perfit_rsi::parse(include_str!("../examples/ensemble-fit.json"))?;
        let policy = perfit_rsi::ensemble_document(&calibration)?;
        perfit_rsi::ensemble_document(
            &json!({"schema":"perfit-rsi-ensemble-next/v1","policy":policy,
            "cases":[{"id":"held-ticket","answers":{"router-a":"returns","router-b":"returns"}}]}),
        )
    })();
    checks.push(check("two-agree-can-stop",ensemble,
        json!({"steps.0.status":"decided","steps.0.prediction":"returns","steps.0.queried_members":2})));
    checks.push(check(
        "one-error-does-not-meet-fiftyfold",
        perfit_rsi::evaluate_error_target(
            &json!({"schema":"perfit-rsi-error-target/v1","reference":"parent",
        "candidate":"updated","target_factor":50,"design":"fixed_benchmark","cases":[
        {"id":"first","reference_correct":false,"candidate_correct":true},
        {"id":"second","reference_correct":false,"candidate_correct":false}]}),
        ),
        json!({"reference_errors":2,"candidate_errors":1,"observed_target_met":false}),
    ));
    let heldout = perfit_rsi::parse(include_str!("../examples/heldout.json"))
        .and_then(|v| perfit_rsi::heldout_document(&v));
    checks.push(check(
        "heldout-budget-and-gap",
        heldout,
        json!({"budgets.0.score":12.5,"budgets.1.score":37.5,"refused":1,"invalid":1}),
    ));
    let routes = perfit_rsi::parse(include_str!("../examples/scoped-route.json"))
        .and_then(|v| perfit_rsi::scoped_route_document(&v));
    checks.push(check(
        "scoped-repairs-with-a-global-regression-budget",
        routes,
        json!({"net_fixes":4,"regressions":1,"scopes.1.selected_id":"specialist"}),
    ));
    let passed = checks.iter().filter(|r| r["passed"] == true).count();
    json!({"schema":"perfit-rsi-self-evaluation/v1","evidence":"synthetic","passed":passed,"total":checks.len(),"checks":checks})
}

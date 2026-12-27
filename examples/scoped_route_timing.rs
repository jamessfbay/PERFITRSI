//! Release-only measurement driver for scripts/benchmark_scoped_routes.py.
use perfit_rsi::{parse, scoped_route_document};
use serde_json::{json, Value};
use std::{
    env,
    hint::black_box,
    io::{self, Read},
    time::Instant,
};

fn once(doc: &Value, individual: &mut Value, separate: bool) -> Result<Value, String> {
    if !separate {
        return scoped_route_document(doc);
    }
    let mut results = Vec::new();
    for b in doc["regression_budgets"].as_array().unwrap() {
        individual["max_regressions"] = b.clone();
        results.push(scoped_route_document(individual)?);
    }
    Ok(json!({"role":"development_selection_only","results":results}))
}

fn main() {
    let repeats: usize = env::args().nth(1).expect("repeats").parse().unwrap();
    let mut raw = String::new();
    io::stdin().read_to_string(&mut raw).unwrap();
    let doc = parse(&raw).unwrap();
    let mut individual = doc.clone();
    individual["schema"] = json!("perfit-rsi-scoped-route/v1");
    individual
        .as_object_mut()
        .unwrap()
        .remove("regression_budgets");
    let truth = scoped_route_document(&doc).unwrap();
    let mut ms = [Vec::new(), Vec::new()];
    for trial in 0..=repeats {
        for i in [trial % 2, (trial + 1) % 2] {
            let start = Instant::now();
            let result = once(black_box(&doc), &mut individual, i == 0).unwrap();
            let elapsed = start.elapsed().as_secs_f64() * 1000.0;
            assert_eq!(result, truth);
            if trial > 0 {
                ms[i].push(elapsed);
            }
        }
    }
    println!(
        "{}",
        json!({"native_separate_api":ms[0],"native_shared_frontier_api":ms[1]})
    );
}

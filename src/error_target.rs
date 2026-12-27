//! Paired, fixed-denominator evidence for a multiplicative error-reduction claim.
use crate::{interval::error_ratio_upper, protocol::identifier};
use serde_json::{json, Value};
use std::collections::HashSet;

/// Score every submitted pair, including incorrect or abstained answers. Hosts
/// must score abstentions as failures when the task requires an answer.
pub fn evaluate_error_target(doc: &Value) -> Result<Value, String> {
    if doc.as_object().map(|x| x.len()) != Some(6) || doc["schema"] != "perfit-rsi-error-target/v1"
    {
        return Err(
            "expected schema, design, target_factor, reference, candidate and cases".into(),
        );
    }
    let iid = match doc["design"].as_str() {
        Some("fixed_benchmark") => false,
        Some("fixed_iid_pairs") => true,
        _ => return Err("design must be fixed_benchmark or fixed_iid_pairs".into()),
    };
    let factor = doc["target_factor"]
        .as_u64()
        .filter(|&f| f >= 1)
        .ok_or("target_factor must be a positive integer")?;
    let reference = identifier(doc, "reference")?;
    let candidate = identifier(doc, "candidate")?;
    if reference == candidate {
        return Err("reference and candidate must have distinct identifiers".into());
    }
    let pairs = doc["cases"]
        .as_array()
        .filter(|v| !v.is_empty())
        .ok_or("expected nonempty cases")?;
    let mut seen = HashSet::with_capacity(pairs.len());
    let mut fixed = 0usize;
    let mut broken = 0usize;
    let mut both_wrong = 0usize;
    for pair in pairs {
        if pair.as_object().map(|x| x.len()) != Some(3) {
            return Err("expected id, reference_correct and candidate_correct".into());
        }
        let id = identifier(pair, "id")?;
        if !seen.insert(id) {
            return Err(format!("duplicate case id: {id}"));
        }
        let correct = |key: &str| {
            pair[key]
                .as_bool()
                .ok_or_else(|| format!("{id}: expected boolean {key}"))
        };
        match (correct("reference_correct")?, correct("candidate_correct")?) {
            (false, true) => fixed += 1,
            (true, false) => broken += 1,
            (false, false) => both_wrong += 1,
            (true, true) => (),
        }
    }
    let n = pairs.len();
    let original = fixed + both_wrong;
    let remaining = broken + both_wrong;
    let allowed = original as u64 / factor;
    let observed = (original > 0).then_some(remaining as u64 <= allowed);
    let confidence = if iid {
        let (upper, method) = error_ratio_upper(remaining, original, n);
        json!({"level":0.95,"method":method,"upper_error_ratio":upper,
            "supports_target":upper.is_some_and(|u| u <= 1.0/factor as f64)})
    } else {
        Value::Null
    };
    Ok(
        json!({"schema":"perfit-rsi-error-target-result/v1","design":doc["design"],
       "target_factor":factor,"reference":reference,"candidate":candidate,"cases":n,
       "fixed":fixed,"broken":broken,"both_wrong":both_wrong,"both_correct":n-both_wrong-fixed-broken,
       "reference_errors":original,"candidate_errors":remaining,
       "reference_error_rate":original as f64/n as f64,"candidate_error_rate":remaining as f64/n as f64,
       "observed_error_ratio":(original>0).then(||remaining as f64/original as f64),
       "maximum_candidate_errors":(original>0).then_some(allowed),
       "observed_target_met":observed,"confidence":confidence}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture(n: usize, bad: usize) -> Value {
        let cases: Vec<_> = (0..n)
            .map(|i| {
                json!({
                    "id": i.to_string(),
                    "reference_correct": false,
                    "candidate_correct": i >= bad
                })
            })
            .collect();
        json!({
            "schema": "perfit-rsi-error-target/v1",
            "design": "fixed_benchmark",
            "reference": "r",
            "candidate": "c",
            "target_factor": 50,
            "cases": cases
        })
    }

    #[test]
    fn scores_integer_boundary_and_handles_undefined_ratios() {
        let doc = fixture(100, 2);
        let r = evaluate_error_target(&doc).unwrap();
        assert_eq!(r["observed_target_met"], true);
        assert_eq!(r["maximum_candidate_errors"], 2);
        assert!(r["confidence"].is_null());
        assert_eq!(
            evaluate_error_target(&fixture(99, 2)).unwrap()["observed_target_met"],
            false
        );
        let mut zero = fixture(1, 0);
        zero["cases"][0]["reference_correct"] = json!(true);
        let r = evaluate_error_target(&zero).unwrap();
        assert!(r["observed_target_met"].is_null() && r["observed_error_ratio"].is_null());
        zero["cases"] = json!([zero["cases"][0], zero["cases"][0]]);
        assert!(evaluate_error_target(&zero).is_err());
    }

    #[test]
    fn distinguishes_observed_zero_from_population_evidence() {
        for (n, expected) in [(11, false), (1000, true)] {
            let mut doc = fixture(n, 0);
            doc["design"] = json!("fixed_iid_pairs");
            let r = evaluate_error_target(&doc).unwrap();
            assert_eq!(r["observed_target_met"], true);
            assert_eq!(r["confidence"]["supports_target"], expected);
            let a = 0.025_f64.powf(1.0 / n as f64);
            assert!(
                (r["confidence"]["upper_error_ratio"].as_f64().unwrap() - (1.0 - a) / a).abs()
                    < 2e-12
            );
        }
    }
}

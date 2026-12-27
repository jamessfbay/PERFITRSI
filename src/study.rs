//! Rank strategies against a shared baseline and independently confirm the winner.
use crate::{
    engine::{evaluate, evaluate_detailed},
    protocol::{digest, identifier},
};
use num_rational::BigRational;
use serde_json::{json, Map, Value};
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashSet};

/// Bind a planned confirmation roster without inspecting either arm's outcomes.
pub fn confirmation_digest(cases: &[Value]) -> Result<String, String> {
    let mut roster = Vec::with_capacity(cases.len());
    for case in cases {
        roster.push([
            identifier(case, "case_id")?,
            identifier(case, "snapshot_id")?,
        ]);
    }
    roster.sort_unstable();
    digest(&json!(roster))
}

fn unit_roster(cases: &[Value]) -> Result<Vec<[&str; 3]>, String> {
    let mut roster = Vec::with_capacity(cases.len());
    let mut units = HashSet::new();
    let mut ids = HashSet::new();
    for case in cases {
        let unit = identifier(case, "unit_id")?;
        let id = identifier(case, "case_id")?;
        if !units.insert(unit) {
            return Err(format!(
                "repeated sampling unit: {unit}; aggregate repeated trials before submission"
            ));
        }
        if !ids.insert(id) {
            return Err(format!("duplicate case_id: {id}"));
        }
        roster.push([id, identifier(case, "snapshot_id")?, unit]);
    }
    roster.sort_unstable();
    Ok(roster)
}

/// Bind every v2 confirmation case to its snapshot and independent sampling unit.
pub fn confirmation_units_digest(cases: &[Value]) -> Result<String, String> {
    digest(&json!(unit_roster(cases)?))
}

fn pairs(doc: &Value) -> Result<&Vec<Value>, String> {
    doc["pairs"]
        .as_array()
        .ok_or_else(|| "pairs: expected array".into())
}

fn baselines(cases: &[Value]) -> Result<BTreeMap<&str, (&str, &Value)>, String> {
    cases
        .iter()
        .map(|case| {
            Ok((
                identifier(case, "case_id")?,
                (identifier(case, "snapshot_id")?, &case["baseline"]),
            ))
        })
        .collect()
}

// Baselines from different language APIs may serialize the same measurement as 1 or 1.0.
// Match the reference protocol's numeric equality without rounding large integer counts.
fn python_number(value: &Value) -> Option<BigRational> {
    if let Value::Bool(flag) = value {
        return Some(BigRational::from_integer(u8::from(*flag).into()));
    }
    let number = value.as_number()?;
    let spelling = number.to_string();
    if spelling.contains(['.', 'e', 'E']) {
        BigRational::from_float(number.as_f64()?)
    } else {
        Some(BigRational::from_integer(spelling.parse().ok()?))
    }
}

fn observation_equal(a: &Value, b: &Value) -> bool {
    if a == b {
        return true;
    }
    match (a, b) {
        (Value::Object(left), Value::Object(right)) => {
            left.len() == right.len()
                && left.iter().all(|(key, v)| {
                    right
                        .get(key)
                        .is_some_and(|other| observation_equal(v, other))
                })
        }
        (Value::Array(left), Value::Array(right)) => {
            left.len() == right.len()
                && left.iter().zip(right).all(|(x, y)| observation_equal(x, y))
        }
        _ => python_number(a)
            .zip(python_number(b))
            .is_some_and(|(x, y)| x == y),
    }
}

struct Ranked<'a> {
    version: &'a str,
    net_fixes: i128,
    regressions: u64,
    cost: f64,
}

impl Ranked<'_> {
    fn compare(&self, other: &Self) -> Ordering {
        other
            .net_fixes
            .cmp(&self.net_fixes)
            .then(self.regressions.cmp(&other.regressions))
            .then_with(|| self.cost.total_cmp(&other.cost))
            .then(self.version.cmp(other.version))
    }
}

/// Evaluate a frozen study. The returned status is advisory and never executes a strategy.
pub fn evaluate_study(doc: &Value, manifest: Option<&Value>) -> Result<Value, String> {
    if !doc.is_object() {
        return Err("study: expected object".into());
    }
    let v2 = match doc["schema"].as_str() {
        Some("perfit-rsi-study/v1") => false,
        Some("perfit-rsi-study/v2") => true,
        _ => return Err("unsupported study schema".into()),
    };
    let assess = if v2 { evaluate_detailed } else { evaluate };
    let mut protocol = Map::new();
    if v2 {
        if doc["sampling_design"] != "fixed_iid_pairs" {
            return Err("v2 requires a preplanned fixed_iid_pairs sampling design".into());
        }
        protocol.insert("case_unit".into(), json!(identifier(doc, "case_unit")?));
        protocol.insert("sampling_design".into(), doc["sampling_design"].clone());
        // Bind the entire prespecified method (including its large-n fallback).
        protocol.insert("confirmation_policy".into(), json!("paired-fixed-iid/v1"));
        protocol.insert("study_schema".into(), doc["schema"].clone());
    }
    for key in [
        "study_id",
        "budget_id",
        "cost_unit",
        "acceptance_contract",
        "confirmation_cases_sha256",
    ] {
        protocol.insert(key.to_owned(), json!(identifier(doc, key)?));
    }
    let roster_hash = identifier(doc, "confirmation_cases_sha256")?;
    if roster_hash.len() != 64
        || !roster_hash
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        return Err("confirmation_cases_sha256: expected a lowercase SHA256 digest".into());
    }
    let development = doc["development"]
        .as_array()
        .filter(|cohorts| !cohorts.is_empty())
        .ok_or("development: expected at least one candidate experiment")?;
    let first = &development[0];
    let dev_units = if v2 {
        unit_roster(pairs(first)?)?
    } else {
        Vec::new()
    };
    let mut reports = Map::new();
    let mut inputs = Map::new();
    let mut baseline = BTreeMap::new();
    let mut candidate_receipts = HashSet::new();
    let mut ranking = Vec::new();
    let mut profile_hash = Value::Null;
    let mut rules = Value::Null;
    for experiment in development {
        let report = assess(experiment, manifest)?;
        let version = identifier(experiment, "candidate_version")?;
        if reports.contains_key(version) {
            return Err("duplicate candidate version".into());
        }
        let cases = pairs(experiment)?;
        let observed = baselines(cases)?;
        if reports.is_empty() {
            baseline = observed;
            profile_hash = report["profile_sha256"].clone();
            rules = report["rule_version"].clone();
        } else {
            if v2 && unit_roster(cases)? != dev_units {
                return Err("development candidates must share sampling units".into());
            }
            if ["profile", "scope", "baseline_version", "evidence_kind"]
                .iter()
                .any(|&k| experiment[k] != first[k])
            {
                return Err(
                    "development experiments must share profile, scope, baseline and evidence kind"
                        .into(),
                );
            }
            if observed.len() != baseline.len()
                || !observed.iter().all(|(id, (snap, row))| {
                    baseline.get(id).is_some_and(|(prev_snap, prev_row)| {
                        snap == prev_snap && observation_equal(row, prev_row)
                    })
                })
            {
                return Err(
                    "development experiments must share cases, snapshots and baseline observations"
                        .into(),
                );
            }
        }
        for case in cases {
            if !candidate_receipts.insert(identifier(&case["candidate"], "evidence_id")?) {
                return Err("candidate evidence reused across strategies".into());
            }
        }
        if matches!(
            report["verdict"].as_str(),
            Some("test_further" | "recommend_review")
        ) {
            let regressed = report["paired"]["regressed"]
                .as_u64()
                .ok_or("missing regressed count")?;
            let improved = report["paired"]["improved"]
                .as_u64()
                .ok_or("missing improved count")?;
            let cost = report["metrics"]["candidate"]["compute_cost"]
                .as_f64()
                .ok_or("missing candidate cost")?;
            ranking.push(Ranked {
                version,
                net_fixes: i128::from(improved) - i128::from(regressed),
                regressions: regressed,
                cost,
            });
        }
        inputs.insert(version.to_owned(), report["input_sha256"].clone());
        reports.insert(version.to_owned(), report);
    }
    let winner = ranking
        .iter()
        .min_by(|a, b| a.compare(b))
        .map(|r| r.version);
    let selection_id = digest(&json!({
        "protocol": protocol, "inputs": inputs, "profile": profile_hash, "rules": rules,
        "selection_rule": "net-fixes/regressions/cost/version-v1"
    }))?;
    let mut output = Value::Object(protocol);
    output["schema"] = json!(if v2 {
        "perfit-rsi-study-result/v2"
    } else {
        "perfit-rsi-study-result/v1"
    });
    output["selection_sha256"] = json!(selection_id);
    output["selected_version"] = json!(winner);
    output["development"] = Value::Object(reports);
    output["confirmation"] = Value::Null;
    let confirmation = &doc["confirmation"];
    if confirmation.is_null() {
        output["status"] = json!(if winner.is_some() {
            "awaiting_confirmation"
        } else {
            "no_eligible_candidate"
        });
        return Ok(output);
    }
    let version = winner.ok_or("confirmation supplied without an eligible candidate")?;
    if doc["selection_sha256"] != selection_id {
        return Err("confirmation requires selection_sha256 from the development result".into());
    }
    if !confirmation.is_object() {
        return Err("confirmation: expected object".into());
    }
    if confirmation["candidate_version"] != version
        || ["profile", "scope", "baseline_version"]
            .iter()
            .any(|&k| confirmation[k] != first[k])
    {
        return Err("confirmation does not match the selected comparison".into());
    }
    let confirmed = assess(confirmation, manifest)?;
    let used_snapshots: HashSet<_> = baseline.values().map(|(snap, _)| *snap).collect();
    for (_, row) in baseline.values() {
        candidate_receipts.insert(identifier(row, "evidence_id")?);
    }
    let fresh = pairs(confirmation)?;
    for case in fresh {
        if baseline.contains_key(identifier(case, "case_id")?)
            || used_snapshots.contains(identifier(case, "snapshot_id")?)
            || candidate_receipts.contains(identifier(&case["baseline"], "evidence_id")?)
            || candidate_receipts.contains(identifier(&case["candidate"], "evidence_id")?)
        {
            return Err("confirmation reuses development cases, snapshots or evidence".into());
        }
    }
    let fresh_hash = if v2 {
        let seen: HashSet<_> = dev_units.iter().map(|row| row[2]).collect();
        let roster = unit_roster(fresh)?;
        if roster.iter().any(|row| seen.contains(row[2])) {
            return Err("confirmation reuses a development sampling unit".into());
        }
        digest(&json!(roster))?
    } else {
        confirmation_digest(fresh)?
    };
    if fresh_hash != roster_hash {
        return Err("confirmation cases differ from the frozen roster".into());
    }
    output["status"] = confirmed["verdict"].clone();
    let bounds = if v2 {
        &confirmed["score_diagnostics"]["interval_95"]
    } else {
        &confirmed["paired"]["interval_95"]
    };
    if v2 {
        output["confirmation_interval"] = bounds.clone();
    }
    if confirmed["verdict"] == "recommend_review"
        && bounds["lower"]
            .as_f64()
            .ok_or("missing paired lower bound")?
            <= 0.0
    {
        output["status"] = json!("insufficient_evidence");
        output["reason"] =
            json!("The paired 95% interval on the confirmation cohort includes zero.");
    }
    output["confirmation"] = confirmed;
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn experiment(split: &str, version: &str, successes: usize, evidence: &str) -> Value {
        let mut doc: Value = serde_json::from_str(include_str!("../examples/cto.json")).unwrap();
        doc["candidate_version"] = json!(version);
        doc["evidence_kind"] = json!(evidence);
        let pairs: Vec<Value> = (0..30)
            .map(|i| {
                let mut case = doc["pairs"][0].clone();
                case["case_id"] = json!(format!("{split}-{i}"));
                case["snapshot_id"] = json!(format!("{split}-s{i}"));
                case["baseline"]["evidence_id"] = json!(format!("{split}-old-{i}"));
                case["candidate"]["evidence_id"] = json!(format!("{split}-{version}-{i}"));
                case["candidate"]["accepted"] = json!(i < successes);
                case["candidate"]["strategy_version"] = json!(version);
                case
            })
            .collect();
        doc["pairs"] = json!(pairs);
        doc
    }

    fn study() -> Value {
        let fresh = experiment("held", "v2", 30, "shadow");
        json!({"schema":"perfit-rsi-study/v1","study_id":"s","budget_id":"budget",
            "cost_unit":"calls","acceptance_contract":"v1",
            "confirmation_cases_sha256":confirmation_digest(pairs(&fresh).unwrap()).unwrap(),
            "development":[experiment("dev","v3",30,"synthetic"),experiment("dev","v2",30,"synthetic")]})
    }

    fn with_units(mut doc: Value) -> Value {
        for case in doc["pairs"].as_array_mut().unwrap() {
            case["unit_id"] = json!(format!("issue/{}", case["case_id"].as_str().unwrap()));
        }
        doc
    }

    fn study_v2(fresh: &Value) -> Value {
        let mut doc = study();
        doc["schema"] = json!("perfit-rsi-study/v2");
        doc["case_unit"] = json!("issue");
        doc["sampling_design"] = json!("fixed_iid_pairs");
        for e in doc["development"].as_array_mut().unwrap() {
            *e = with_units(e.take());
        }
        doc["confirmation_cases_sha256"] =
            json!(confirmation_units_digest(pairs(fresh).unwrap()).unwrap());
        doc
    }

    #[test]
    fn v2_confirms_predeclared_unit_level_improvement_and_preserves_vetoes() {
        let mut fresh = with_units(experiment("held", "v2", 8, "shadow"));
        let mut doc = study_v2(&fresh);
        doc["selection_sha256"] = evaluate_study(&doc, None).unwrap()["selection_sha256"].clone();
        doc["confirmation"] = fresh.clone();
        let report = evaluate_study(&doc, None).unwrap();
        assert_eq!(report["status"], "recommend_review");
        assert_eq!(
            report["confirmation_interval"]["method"],
            crate::interval::METHOD
        );
        assert!(report["confirmation_interval"]["lower"].as_f64().unwrap() > 0.0);
        assert!(
            report["confirmation"]["paired"]["interval_95"]["lower"]
                .as_f64()
                .unwrap()
                < 0.0
        );
        fresh["pairs"][0]["candidate"]["cost"] = Value::Null;
        doc["confirmation"] = fresh.clone();
        assert_eq!(
            evaluate_study(&doc, None).unwrap()["status"],
            "insufficient_evidence"
        );
        fresh["pairs"][1]["candidate"]["policy_violations"] = json!(1);
        doc["confirmation"] = fresh;
        assert_eq!(evaluate_study(&doc, None).unwrap()["status"], "reject");
    }

    #[test]
    fn v2_rejects_pseudoreplication_and_requires_matching_plan() {
        let fresh = with_units(experiment("held", "v2", 30, "observed"));
        let doc = study_v2(&fresh);
        let mut changed = doc.clone();
        changed["development"][1]["pairs"][0]["unit_id"] = json!("renamed");
        assert!(evaluate_study(&changed, None).is_err());
        let mut changed = doc.clone();
        changed["sampling_design"] = json!("adaptive");
        assert!(evaluate_study(&changed, None).is_err());
        let mut changed = doc.clone();
        changed["development"][0]["pairs"][0]["unit_id"] =
            changed["development"][0]["pairs"][1]["unit_id"].clone();
        assert!(evaluate_study(&changed, None)
            .unwrap_err()
            .contains("repeated sampling unit"));
        let mut changed = doc;
        changed["selection_sha256"] =
            evaluate_study(&changed, None).unwrap()["selection_sha256"].clone();
        changed["confirmation"] = fresh;
        changed["confirmation"]["pairs"][0]["unit_id"] =
            changed["development"][0]["pairs"][0]["unit_id"].clone();
        assert!(evaluate_study(&changed, None)
            .unwrap_err()
            .contains("reuses"));
        changed["confirmation"]["pairs"][0]["unit_id"] = json!("held-out-substitute");
        assert!(evaluate_study(&changed, None)
            .unwrap_err()
            .contains("frozen roster"));
    }

    #[test]
    fn roster_matches_python_including_non_ascii() {
        let mut cases = vec![
            json!({"case_id":"A🔥","snapshot_id":"\u{5934}"}),
            json!({"case_id":"a","snapshot_id":"⛄"}),
        ];
        let expected = "1abbf71204eee7760603a62aed2a9a597551f0fd545aa8e5b0279541bcd54b1d";
        for _ in 0..2 {
            assert_eq!(confirmation_digest(&cases).unwrap(), expected);
            cases.reverse();
        }
    }

    #[test]
    fn selects_stable_winner_and_confirms_only_supported_improvements() {
        let mut doc = study();
        doc["development"][1]["pairs"][0]["baseline"]["cost"] = json!(1.0);
        let result = evaluate_study(&doc, None).unwrap();
        assert_eq!(result["selected_version"], "v2");
        assert_eq!(result["status"], "awaiting_confirmation");
        doc["selection_sha256"] = result["selection_sha256"].clone();
        doc["development"].as_array_mut().unwrap().reverse();
        for (wins, kind, status) in [
            (30, "shadow", "recommend_review"),
            (1, "shadow", "insufficient_evidence"),
            (30, "replay", "test_further"),
            (0, "observed", "reject"),
        ] {
            doc["confirmation"] = experiment("held", "v2", wins, kind);
            assert_eq!(evaluate_study(&doc, None).unwrap()["status"], status);
        }
    }

    #[test]
    fn rejects_changed_or_reused_confirmation_evidence() {
        let mut doc = study();
        doc["selection_sha256"] = evaluate_study(&doc, None).unwrap()["selection_sha256"].clone();
        doc["confirmation"] = experiment("held", "v2", 30, "observed");
        for (field, value) in [
            ("case_id", "dev-1"),
            ("snapshot_id", "dev-s0"),
            ("case_id", "unplanned"),
        ] {
            let mut changed = doc.clone();
            changed["confirmation"]["pairs"][0][field] = json!(value);
            assert!(evaluate_study(&changed, None).is_err());
        }
        doc["confirmation"]["pairs"][0]["candidate"]["evidence_id"] = json!("dev-v3-5");
        assert!(evaluate_study(&doc, None).unwrap_err().contains("reuses"));
    }

    #[test]
    fn rejects_missing_candidate_or_conflicting_baselines() {
        let mut doc = study();
        doc["development"][0]["pairs"][0]["baseline"]["cost"] = json!(42);
        assert!(evaluate_study(&doc, None)
            .unwrap_err()
            .contains("baseline observations"));
        doc["development"] = json!([experiment("dev", "v2", 0, "synthetic")]);
        assert_eq!(
            evaluate_study(&doc, None).unwrap()["status"],
            "no_eligible_candidate"
        );
        doc["confirmation"] = experiment("held", "v2", 30, "shadow");
        assert!(evaluate_study(&doc, None)
            .unwrap_err()
            .contains("without an eligible candidate"));
    }
}

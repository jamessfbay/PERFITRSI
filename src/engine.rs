//! Deterministic evaluation of a single cohort of baseline/candidate observations.
use crate::protocol::{digest, identifier, number_text, profile, Profile};
use num_bigint::BigInt;
use num_rational::BigRational as Ratio;
use num_traits::{One, Signed, ToPrimitive, Zero};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

pub const RULE_VERSION: &str = "perfit-rsi-rules/1.1";

pub(crate) fn ratio(n: impl Into<BigInt>, d: impl Into<BigInt>) -> Ratio {
    Ratio::new(n.into(), d.into())
}

/// Project-owned policy. Rates use basis points to keep all effect gates exact.
#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct GatePolicy {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub measurement: Option<crate::Measurement>,
    pub min_pairs: usize,
    pub gain_bps: usize,
    pub protected_bps: usize,
    pub cost_bps: usize,
    /// Minimum total observed cost reduction, additional to the quality gates.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub min_cost_reduction_bps: Option<usize>,
    pub alpha_bps: usize,
}
impl Default for GatePolicy {
    fn default() -> Self {
        Self {
            measurement: None,
            min_pairs: 30,
            gain_bps: 500,
            protected_bps: 200,
            cost_bps: 1500,
            min_cost_reduction_bps: None,
            alpha_bps: 500,
        }
    }
}
impl GatePolicy {
    pub(crate) fn validate(&self) -> Result<(), String> {
        if let Some(m) = &self.measurement {
            m.validate()?;
        }
        if !(1..=1_000_000).contains(&self.min_pairs)
            || !(1..=10_000).contains(&self.gain_bps)
            || self.protected_bps > 10_000
            || self.cost_bps > 10_000
            || self
                .min_cost_reduction_bps
                .is_some_and(|n| !(1..=10_000).contains(&n))
            || !(1..=500).contains(&self.alpha_bps)
        {
            return Err("invalid sample size, effect limits or alpha".into());
        }
        Ok(())
    }
    fn required(&self, baseline: usize) -> usize {
        (baseline * self.gain_bps).div_ceil(10_000).max(1)
    }
    fn gain_met(&self, baseline: usize, candidate: usize) -> bool {
        candidate.saturating_sub(baseline) >= self.required(baseline)
    }
}

pub(crate) fn finite(x: &Ratio) -> Result<f64, String> {
    x.to_f64()
        .filter(|f| f.is_finite())
        .ok_or_else(|| "aggregate exceeds the JSON result numeric range".into())
}

// Python round(Fraction, 6) rounds to nearest with ties to even.
fn rounded(x: &Ratio) -> Result<f64, String> {
    let million = BigInt::from(1_000_000);
    let scaled = x * &million;
    let whole = scaled.to_integer();
    let remainder = scaled.numer() % scaled.denom();
    let twice = remainder.abs() * 2;
    let adjust =
        twice > *scaled.denom() || (twice == *scaled.denom() && &whole % 2 != BigInt::zero());
    let result = if adjust {
        whole + remainder.signum()
    } else {
        whole
    };
    finite(&Ratio::new(result, million))
}

// Match Python's JSON boundary: integer tokens stay exact; decimal tokens first
// become finite binary64 and thresholds use the shortest decimal spelling.
pub(crate) fn number(value: &Value, integer_only: bool) -> Option<Ratio> {
    let token = number_text(value.as_number()?).ok()?;
    let float: f64 = token.parse().ok()?;
    if !float.is_finite() || float < 0.0 {
        return None;
    }
    if !token.contains(['.', 'e', 'E']) {
        return token.parse::<BigInt>().ok().map(Ratio::from_integer);
    }
    if integer_only {
        return None;
    }
    let (mantissa, power) = match token.split_once('e') {
        Some((m, e)) => (m, e.parse::<i32>().ok()?),
        None => (token.as_str(), 0),
    };
    let decimals = mantissa.split_once('.').map_or(0, |(_, f)| f.len() as i32);
    let units: BigInt = mantissa.replace('.', "").parse().ok()?;
    let exp = power - decimals;
    let ten = BigInt::from(10).pow(exp.unsigned_abs());
    Some(if exp >= 0 {
        Ratio::from_integer(units * ten)
    } else {
        Ratio::new(units, ten)
    })
}

#[derive(Default)]
struct Totals {
    reward: Ratio,
    passed: usize,
    violations: BigInt,
    cost: Ratio,
    protected: BTreeMap<String, Ratio>,
}

impl Totals {
    fn metrics(&self, n: usize) -> Result<Value, String> {
        let mut guards = BTreeMap::new();
        for (key, sum) in &self.protected {
            guards.insert(key, finite(&(sum / BigInt::from(n)))?);
        }
        let efficiency = if self.cost.is_zero() {
            None
        } else {
            Some(finite(&(&self.reward / &self.cost))?)
        };
        let violations: serde_json::Number = self
            .violations
            .to_string()
            .parse()
            .map_err(|_| "policy violation total cannot be represented")?;
        Ok(
            json!({"primary_metric": finite(&(&self.reward/ratio(n,1)))?, "compute_cost": finite(&self.cost)?,
            "effective_results_per_cost": efficiency, "contract_pass_rate": self.passed as f64 / n as f64,
            "policy_violations": violations, "protected_metrics": guards}),
        )
    }
}

struct Observation<'a> {
    value: &'a Value,
    path: String,
    missing: &'a mut Vec<String>,
}

impl Observation<'_> {
    fn boolean(&mut self, key: &str) -> Result<Option<bool>, String> {
        let value = &self.value[key];
        if value.is_null() {
            self.missing.push(format!("{}.{key}", self.path));
            Ok(None)
        } else {
            value
                .as_bool()
                .map(Some)
                .ok_or_else(|| format!("{}.{key}: invalid bool", self.path))
        }
    }

    fn metric(&mut self, key: &str, kind: &str) -> Result<Ratio, String> {
        if kind == "bool" {
            return Ok(Ratio::from_integer(
                u8::from(self.boolean(key)? == Some(true)).into(),
            ));
        }
        if self.value[key].is_null() {
            self.missing.push(format!("{}.{key}", self.path));
            return Ok(Ratio::zero());
        }
        number(&self.value[key], kind == "count")
            .ok_or_else(|| format!("{}.{key}: invalid {kind}", self.path))
    }
}

#[derive(Default)]
struct Cohort<'a> {
    panel: crate::measurement::Panel,
    totals: [Totals; 2],
    receipts: HashSet<&'a str>,
    cases: HashSet<&'a str>,
    missing: Vec<String>,
    vetoes: Vec<String>,
    improved: Vec<&'a str>,
    regressed: Vec<&'a str>,
    both_passed: usize,
    both_failed: usize,
}

impl<'a> Cohort<'a> {
    fn read_pair(
        &mut self,
        pair: &'a Value,
        versions: [&str; 2],
        name: &str,
        spec: &Profile,
        measurement: Option<&crate::Measurement>,
    ) -> Result<(), String> {
        if !pair.is_object() {
            return Err("pair: expected object".into());
        }
        let case = identifier(pair, "case_id")?;
        identifier(pair, "snapshot_id")?;
        if !self.cases.insert(case) {
            return Err(format!("duplicate case_id: {case}"));
        }
        let mut wins = [None; 2];
        let mut scores = [None, None];
        for (i, arm) in ["baseline", "candidate"].iter().enumerate() {
            let record = &pair[*arm];
            let path = format!("{case}.{arm}");
            if !record.is_object() {
                return Err(format!("{path}: expected object"));
            }
            if !self.receipts.insert(identifier(record, "evidence_id")?) {
                return Err("evidence_id reused".into());
            }
            if record["strategy_version"].as_str() != Some(versions[i]) {
                return Err(format!("{path}: wrong strategy attribution"));
            }
            let mut row = Observation {
                value: record,
                path,
                missing: &mut self.missing,
            };
            let total = &mut self.totals[i];
            if let Some(cfg) = measurement {
                if let Some((n, variance)) = cfg.score(record, &spec.primary)? {
                    self.panel.variances[i] += variance;
                    total.reward += &n;
                    if cfg.repeats == 0 {
                        wins[i] = Some(!n.is_zero());
                    }
                    scores[i] = Some(n);
                } else {
                    row.missing.push(format!("{}.{}", row.path, spec.primary));
                }
            } else {
                wins[i] = row.boolean(&spec.primary)?;
                total.reward += ratio(u8::from(wins[i] == Some(true)), 1);
            }
            total.cost += row.metric("cost", "number")?;
            let checked = row.boolean("contract_passed")?;
            total.passed += usize::from(checked == Some(true));
            let violations = row.metric("policy_violations", "count")?.to_integer();
            if i == 1 {
                if checked == Some(false) {
                    self.vetoes
                        .push(format!("{case}: candidate failed a mandatory check"));
                }
                if !violations.is_zero() {
                    self.vetoes
                        .push(format!("{case}: candidate violated policy"));
                }
            }
            total.violations += violations;
            for key in spec.protected.keys() {
                let kind = match (name, key.as_str()) {
                    ("bi-handoff/v1", "missed_research") => "bool",
                    ("ctoloop-repair/v1", "repair_attempts") => "count",
                    _ => "number",
                };
                *total.protected.entry(key.clone()).or_default() += row.metric(key, kind)?;
            }
        }
        if let Some(cfg) = measurement {
            if cfg.repeats > 0 {
                if let [Some(a), Some(b)] = &scores {
                    match b.cmp(a) {
                        std::cmp::Ordering::Greater => self.improved.push(case),
                        std::cmp::Ordering::Less => self.regressed.push(case),
                        _ => (),
                    }
                }
            }
            self.panel.observe(pair, cfg, scores, &mut self.missing)?;
        }
        match wins {
            [Some(false), Some(true)] => self.improved.push(case),
            [Some(true), Some(false)] => self.regressed.push(case),
            [Some(true), Some(true)] => self.both_passed += 1,
            [Some(false), Some(false)] => self.both_failed += 1,
            _ => {}
        }
        Ok(())
    }

    fn paired(&self) -> Value {
        let n = self.cases.len();
        let gain = (self.improved.len() as f64 - self.regressed.len() as f64) / n as f64;
        let radius = (2.0 * 40.0_f64.ln() / n as f64).sqrt();
        json!({"improved": self.improved.len(), "regressed": self.regressed.len(),
            "both_passed": self.both_passed, "both_failed": self.both_failed,
            "improved_cases": self.improved, "regressed_cases": self.regressed, "absolute_gain": gain,
            "interval_95":{"method":"paired_hoeffding_fixed_n", "lower":(gain-radius).max(-1.0),"upper":(gain+radius).min(1.0)}})
    }

    fn score_diagnostics(&self, primary: &str, policy: &GatePolicy) -> Result<Value, String> {
        let improved = self.improved.len();
        let regressed = self.regressed.len();
        let comparable = improved + regressed + self.both_passed + self.both_failed;
        let baseline = regressed + self.both_passed;
        let candidate = improved + self.both_passed;
        let mut report = json!({
            "role": "descriptive_only", "primary_metric": primary,
            "total_pairs": self.cases.len(), "comparable_pairs": comparable,
            "counts": {"improved": improved, "regressed": regressed,
                       "both_passed": self.both_passed, "both_failed": self.both_failed},
            "baseline_successes": baseline, "candidate_successes": candidate,
            "absolute_gain": null, "relative_gain": null, "net_fixes": null,
            "primary_gain_gate_met": null, "primary_gate_required_net_fixes": null,
            "primary_gate_attainable": null, "interval_95": null,
        });
        if comparable == 0 {
            return Ok(report);
        }
        let net = BigInt::from(improved) - BigInt::from(regressed);
        report["net_fixes"] = json!(improved as i128 - regressed as i128);
        report["absolute_gain"] = json!(finite(&ratio(net.clone(), comparable))?);
        if baseline > 0 {
            report["relative_gain"] = json!(rounded(&ratio(net, baseline))?);
        }
        // Complete-case counts are descriptive. A missing arm can change both the
        // sign and size of a cohort's effect, so withhold the gate and interval.
        if comparable == self.cases.len() {
            report["primary_gain_gate_met"] = json!(policy.gain_met(baseline, candidate));
            let required = policy.required(baseline);
            report["primary_gate_required_net_fixes"] = json!(required);
            report["primary_gate_attainable"] = json!(comparable - baseline >= required);
            let (lower, upper) = crate::interval::paired_interval(improved, regressed, comparable);
            report["interval_95"] = json!({
                "method": crate::interval::method(comparable), "lower": lower, "upper": upper
            });
        }
        Ok(report)
    }

    fn decision(
        &self,
        spec: &Profile,
        policy: &GatePolicy,
    ) -> Result<(Value, Vec<String>, bool), String> {
        let [base, candidate] = &self.totals;
        let n = self.cases.len();
        let mut reasons = Vec::new();
        let gain = &candidate.reward - &base.reward;
        let relative_gain = if !base.reward.is_zero() {
            Some(rounded(&(&gain / &base.reward))?)
        } else {
            None
        };
        if !gain.is_positive() || gain < &base.reward * ratio(policy.gain_bps, 10000) {
            reasons.push(format!(
                "Primary metric improvement is below {}%.",
                policy.gain_bps as f64 / 100.
            ));
        }
        if candidate.passed != n {
            reasons.push("Schema and contract tests must pass at 100%.".into());
        }
        if !candidate.violations.is_zero() {
            reasons.push("Security or policy violations must be zero.".into());
        }
        let mut max_regression = Ratio::zero();
        for (key, direction) in &spec.protected {
            let before = &base.protected[key];
            let after = &candidate.protected[key];
            let change = if direction == "lower" {
                after - before
            } else {
                before - after
            };
            let regression = if !before.is_zero() {
                change / before
            } else if change.is_positive() {
                Ratio::one()
            } else {
                Ratio::zero()
            };
            if regression > ratio(policy.protected_bps, 10_000) {
                reasons.push(format!(
                    "Protected metric {key} regressed by more than {}%.",
                    policy.protected_bps as f64 / 100.
                ));
            }
            max_regression = max_regression.max(regression);
        }
        let cost_change = if base.cost.is_zero() {
            if !candidate.cost.is_zero() {
                reasons.push("Positive candidate cost versus a zero-cost baseline requires a separate budget rule.".into());
            }
            None
        } else {
            let change = (&candidate.cost - &base.cost) / &base.cost;
            if change > ratio(policy.cost_bps, 10_000)
                && &base.cost * &candidate.reward <= &candidate.cost * &base.reward
            {
                reasons.push(format!(
                    "Compute cost increased by more than {}% without better unit efficiency.",
                    policy.cost_bps as f64 / 100.
                ));
            }
            Some(rounded(&change)?)
        };
        let cost_target = policy.min_cost_reduction_bps.map(|minimum| {
            // Decide on totals before the six-decimal display rounding.
            let met = !base.cost.is_zero()
                && candidate.cost <= &base.cost * ratio(10_000 - minimum, 10_000);
            if !met {
                reasons.push(format!(
                    "Cost reduction requires a positive baseline and savings of at least {minimum} basis points."
                ));
            }
            json!({"minimum_bps":minimum,"met":met})
        });
        if n < policy.min_pairs {
            reasons.push(format!(
                "At least {} comparable cases are required to recommend promotion.",
                policy.min_pairs
            ));
        }
        let mut decision = json!({"passed":reasons.is_empty(), "reasons":reasons, "relative_gain":relative_gain,
            "max_regression":rounded(&max_regression)?, "cost_change":cost_change, "unverified_metrics":[]});
        if let Some(target) = cost_target {
            decision["cost_target"] = target;
        }
        Ok((
            decision,
            reasons,
            max_regression > ratio(policy.protected_bps, 10_000),
        ))
    }
}

/// Evaluate one offline cohort using a separately supplied host-owned profile manifest.
pub fn evaluate(doc: &Value, manifest: Option<&Value>) -> Result<Value, String> {
    evaluate_cohort(doc, manifest, false, &GatePolicy::default())
}

/// Include observed primary outcomes when additional evidence is missing.
/// Score diagnostics cannot upgrade the verdict or bypass a hard veto.
pub fn evaluate_detailed(doc: &Value, manifest: Option<&Value>) -> Result<Value, String> {
    evaluate_cohort(doc, manifest, true, &GatePolicy::default())
}

pub(crate) fn evaluate_cohort(
    doc: &Value,
    manifest: Option<&Value>,
    detailed: bool,
    policy: &GatePolicy,
) -> Result<Value, String> {
    evaluate_checked(doc, manifest, detailed, policy, None)
}

pub(crate) fn evaluate_checked(
    doc: &Value,
    manifest: Option<&Value>,
    detailed: bool,
    policy: &GatePolicy,
    safety: Option<&mut bool>,
) -> Result<Value, String> {
    if !doc.is_object() {
        return Err("experiment: expected object".into());
    }
    if doc["schema"] != "perfit-rsi/v1" {
        return Err("unsupported schema".into());
    }
    let name = identifier(doc, "profile")?;
    let spec = profile(name, manifest)?;
    let scope = identifier(doc, "scope")?;
    let mode = identifier(doc, "evidence_kind")?;
    if !matches!(mode, "synthetic" | "replay" | "shadow" | "observed") {
        return Err("unknown evidence_kind".into());
    }
    let versions = [
        identifier(doc, "baseline_version")?,
        identifier(doc, "candidate_version")?,
    ];
    if versions[0] == versions[1] {
        return Err("strategy versions must differ".into());
    }
    let pairs = doc["pairs"].as_array().ok_or("pairs: expected array")?;
    let mut cohort = Cohort::default();
    for pair in pairs {
        cohort.read_pair(pair, versions, name, &spec, policy.measurement.as_ref())?;
    }
    let mut output = json!({"schema":"perfit-rsi-result/v1","profile":name,"scope":scope,"evidence_kind":mode,
        "versions":{"baseline":versions[0],"candidate":versions[1]},"sample_size":pairs.len(),
        "rule_version":RULE_VERSION,"missing":cohort.missing,"decision":null,"paired":null,
        "profile_sha256":spec.fingerprint,"input_sha256":digest(doc)?});
    let graded = policy.measurement.as_ref().is_some_and(|m| m.repeats > 0);
    let mut extra_guard = false;
    if let Some(m) = &policy.measurement {
        let prior = cohort.vetoes.len();
        output["slices"] = cohort.panel.guards(
            m,
            policy.protected_bps,
            safety.is_some(),
            &mut cohort.missing,
            &mut cohort.vetoes,
        )?;
        output["missing"] = json!(cohort.missing);
        extra_guard = cohort.vetoes.len() > prior;
        output["slices"]["breach"] = json!(extra_guard);
    }
    if detailed {
        output["score_diagnostics"] = if graded {
            cohort.panel.diagnostics(
                &spec.primary,
                cohort.improved.len(),
                cohort.regressed.len(),
            )?
        } else {
            cohort.score_diagnostics(&spec.primary, policy)?
        };
    }
    if pairs.is_empty() || !cohort.missing.is_empty() {
        output["verdict"] = json!(if cohort.vetoes.is_empty() {
            "insufficient_evidence"
        } else {
            "reject"
        });
        cohort.vetoes.push(
            if pairs.is_empty() {
                "No paired cases."
            } else {
                "Required observations are missing."
            }
            .into(),
        );
        output["reasons"] = json!(cohort.vetoes);
        return Ok(output);
    }

    let (mut decision, rules, protected) = cohort.decision(&spec, policy)?;
    if let Some(flag) = safety {
        *flag = protected || extra_guard;
    }
    if extra_guard {
        decision["passed"] = json!(false);
        decision["reasons"] = json!(cohort.vetoes);
    }
    let passed = rules.is_empty();
    let mut reasons = cohort.vetoes.clone();
    reasons.extend(rules);
    let verdict = if !cohort.vetoes.is_empty() {
        "reject"
    } else if pairs.len() < policy.min_pairs {
        "insufficient_evidence"
    } else if !passed {
        "reject"
    } else if matches!(mode, "synthetic" | "replay") {
        reasons.push("Offline scores alone cannot support promotion.".into());
        "test_further"
    } else {
        "recommend_review"
    };
    output["decision"] = decision;
    output["paired"] = if graded {
        json!({"improved_cases":cohort.improved,"regressed_cases":cohort.regressed,
        "improved":cohort.improved.len(),"regressed":cohort.regressed.len(),"absolute_gain":output["score_diagnostics"]["absolute_gain"]})
    } else {
        cohort.paired()
    };
    output["verdict"] = json!(verdict);
    output["reasons"] = json!(reasons);
    output["metrics"] = json!({"baseline":cohort.totals[0].metrics(pairs.len())?, "candidate":cohort.totals[1].metrics(pairs.len())?});
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn examples(outcomes: &[(Option<bool>, Option<bool>)]) -> Value {
        let mut experiment: Value =
            serde_json::from_str(include_str!("../examples/cto.json")).unwrap();
        let template = experiment["pairs"][0].clone();
        experiment["pairs"] = Value::Array(
            outcomes
                .iter()
                .enumerate()
                .map(|(i, (baseline, candidate))| {
                    let mut pair = template.clone();
                    pair["case_id"] = json!(format!("case-{i}"));
                    pair["snapshot_id"] = json!(format!("snapshot-{i}"));
                    for (arm, accepted) in [("baseline", baseline), ("candidate", candidate)] {
                        pair[arm]["evidence_id"] = json!(format!("{arm}-{i}"));
                        pair[arm]["accepted"] = json!(accepted);
                    }
                    pair
                })
                .collect(),
        );
        experiment
    }

    #[test]
    fn diagnostics_report_scores_without_promoting_incomplete_evidence() {
        let mut outcomes = vec![(Some(true), Some(true)); 20];
        outcomes.push((Some(false), Some(true)));
        outcomes.extend([(Some(false), Some(false)); 9]);
        let mut doc = examples(&outcomes);
        doc["pairs"][0]["candidate"]["cost"] = Value::Null;
        let original = evaluate(&doc, None).unwrap();
        let mut detailed = evaluate_detailed(&doc, None).unwrap();
        assert_eq!(detailed["verdict"], "insufficient_evidence");
        let scores = detailed
            .as_object_mut()
            .unwrap()
            .remove("score_diagnostics")
            .unwrap();
        assert_eq!(detailed, original);
        assert_eq!(
            scores["counts"],
            json!({"both_passed":20, "both_failed":9, "improved":1, "regressed":0})
        );
        assert_eq!(scores["comparable_pairs"], 30);
        assert_eq!(scores["primary_gain_gate_met"], true);
        assert_eq!(scores["primary_gate_required_net_fixes"], 1);
        assert_eq!(scores["primary_gate_attainable"], true);
        assert_eq!(scores["relative_gain"], 0.05);
        assert_eq!(scores["interval_95"]["method"], crate::interval::method(30));
        doc["pairs"][1]["candidate"]["contract_passed"] = json!(false);
        let veto = evaluate_detailed(&doc, None).unwrap();
        assert_eq!(veto["verdict"], "reject");
        assert_eq!(veto["score_diagnostics"], scores);
    }

    #[test]
    fn diagnostics_pair_only_jointly_observed_outcomes() {
        let doc = examples(&[
            (Some(true), None),
            (None, Some(true)),
            (Some(true), Some(false)),
            (Some(true), Some(true)),
        ]);
        let report = evaluate_detailed(&doc, None).unwrap();
        let scores = &report["score_diagnostics"];
        assert_eq!(report["verdict"], "insufficient_evidence");
        assert_eq!(scores["total_pairs"], 4);
        assert_eq!(scores["comparable_pairs"], 2);
        assert_eq!(scores["baseline_successes"], 2);
        assert_eq!(scores["candidate_successes"], 1);
        assert_eq!(scores["counts"]["both_failed"], 0);
        assert_eq!(scores["net_fixes"], -1);
        assert_eq!(scores["absolute_gain"], -0.5);
        assert_eq!(scores["relative_gain"], -0.5);
        assert!(scores["primary_gain_gate_met"].is_null());
        assert!(scores["primary_gate_required_net_fixes"].is_null());
        assert!(scores["primary_gate_attainable"].is_null());
        assert!(scores["interval_95"].is_null());
    }

    #[test]
    fn diagnostics_preserve_undefined_quantities() {
        let scores = &evaluate_detailed(&examples(&[(None, Some(true))]), None).unwrap()
            ["score_diagnostics"];
        assert_eq!(scores["comparable_pairs"], 0);
        for field in [
            "net_fixes",
            "absolute_gain",
            "relative_gain",
            "primary_gain_gate_met",
            "interval_95",
        ] {
            assert!(scores[field].is_null());
        }
        let scores = &evaluate_detailed(&examples(&[(Some(false), Some(true))]), None).unwrap()
            ["score_diagnostics"];
        assert_eq!(scores["role"], "descriptive_only");
        assert_eq!(scores["primary_gain_gate_met"], true);
        assert_eq!(scores["absolute_gain"], 1.0);
        assert!(scores["relative_gain"].is_null());
    }

    #[test]
    fn diagnostics_explain_when_perfect_outcomes_cannot_meet_the_gain_gate() {
        let mut outcomes = vec![(Some(true), Some(true)); 29];
        outcomes.push((Some(false), Some(true)));
        let report = evaluate_detailed(&examples(&outcomes), None).unwrap();
        assert_eq!(report["verdict"], "reject");
        let scores = &report["score_diagnostics"];
        assert_eq!(scores["candidate_successes"], 30);
        assert_eq!(scores["net_fixes"], 1);
        assert_eq!(scores["primary_gate_required_net_fixes"], 2);
        assert_eq!(scores["primary_gate_attainable"], false);
        assert_eq!(scores["primary_gain_gate_met"], false);
    }

    #[test]
    fn decimal_number_semantics_and_half_even_rounding() {
        let parsed = |s: &str| serde_json::from_str::<Value>(s).unwrap();
        assert_eq!(
            number(&parsed("1.00000000000000000001"), false),
            Some(Ratio::one())
        );
        assert_eq!(number(&parsed("1.0"), true), None);
        assert_eq!(number(&parsed("1e-2"), false), Some(ratio(1, 100)));
        assert_eq!(rounded(&ratio(1, 2_000_000)).unwrap(), 0.0);
        assert_eq!(rounded(&ratio(-3, 2_000_000)).unwrap(), -0.000002);
    }
}

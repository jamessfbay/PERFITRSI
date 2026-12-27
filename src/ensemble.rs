//! Calibrated voting on categorical answers, with held-out, label-free inference.
//! The host supplies stable case and member identities and order-independent scores.

use crate::protocol::{digest, identifier};
use num_bigint::BigUint;
use num_rational::Ratio;
use num_traits::One;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;

const FIT: &str = "perfit-rsi-ensemble-fit/v1";
const APPLY: &str = "perfit-rsi-ensemble-apply/v1";
const NEXT: &str = "perfit-rsi-ensemble-next/v1";
const STEPS: &str = "perfit-rsi-ensemble-steps/v1";
const POLICY: &str = "perfit-rsi-ensemble-policy/v1";
const PREDICTIONS: &str = "perfit-rsi-ensemble-predictions/v1";

fn fields(doc: &Value, expected: &[&str]) -> Result<(), String> {
    if !doc.as_object().is_some_and(|object| {
        object.len() == expected.len() && expected.iter().all(|key| object.contains_key(*key))
    }) {
        return Err(format!(
            "expected exactly these fields: {}",
            expected.join(", ")
        ));
    }
    Ok(())
}

fn names<'a>(doc: &'a Value, field: &str, minimum: usize) -> Result<Vec<&'a str>, String> {
    let array = doc[field]
        .as_array()
        .ok_or_else(|| format!("expected {field} array"))?;
    if array.len() < minimum {
        return Err(format!("{field} requires at least {minimum} entries"));
    }
    let mut seen = HashSet::new();
    array
        .iter()
        .map(|value| {
            let text = value
                .as_str()
                .filter(|s| !s.is_empty() && s.trim() == *s)
                .ok_or_else(|| format!("invalid entry in {field}"))?;
            if !seen.insert(text) {
                return Err(format!("duplicate {field} entry: {text}"));
            }
            Ok(text)
        })
        .collect()
}

#[derive(PartialEq, Eq, Clone, Copy)]
enum Mode {
    Fit,
    Apply,
    Next,
}

struct Ballots {
    answers: Vec<Option<usize>>,
    queried: Vec<bool>,
    label: Option<usize>,
}

struct Layout<'a> {
    choices: Vec<&'a str>,
    members: Vec<&'a str>,
}

impl<'a> Layout<'a> {
    fn parse(doc: &'a Value) -> Result<Self, String> {
        Ok(Self {
            choices: names(doc, "choices", 2)?,
            members: names(doc, "members", 3)?,
        })
    }

    fn choice(&self, value: &Value, allowed: &[&str]) -> Result<usize, String> {
        let token = value.as_str().ok_or("expected a choice string")?;
        if !allowed.contains(&token) {
            return Err(format!("invalid choice: {token}"));
        }
        self.choices
            .iter()
            .position(|&s| s == token)
            .ok_or_else(|| format!("unknown choice: {token}"))
    }

    fn row(&self, row: &Value, mode: Mode) -> Result<Ballots, String> {
        let mut expected = vec!["id", "answers"];
        if mode == Mode::Fit {
            expected.push("label");
        }
        let restricted;
        let allowed = if row.get("allowed_choices").is_some() {
            expected.push("allowed_choices");
            restricted = names(row, "allowed_choices", 2)?;
            if restricted.iter().any(|s| !self.choices.contains(s)) {
                return Err("allowed_choices includes an unknown token".into());
            }
            restricted.as_slice()
        } else {
            self.choices.as_slice()
        };
        fields(row, &expected)?;
        let answers = row["answers"]
            .as_object()
            .ok_or("expected answers object")?;
        if answers.keys().any(|k| !self.members.contains(&k.as_str())) {
            return Err("answer roster includes an unknown member".into());
        }
        let mut predictions = Vec::with_capacity(self.members.len());
        let mut queried = Vec::with_capacity(self.members.len());
        for id in &self.members {
            let entry = answers.get(*id);
            if entry.is_none() && mode != Mode::Next {
                return Err(format!("missing answer for member {id}"));
            }
            queried.push(entry.is_some());
            predictions.push(
                entry
                    .filter(|v| !v.is_null())
                    .map(|v| self.choice(v, allowed))
                    .transpose()?,
            );
        }
        let truth = if mode == Mode::Fit {
            Some(self.choice(&row["label"], allowed)?)
        } else {
            None
        };
        Ok(Ballots {
            answers: predictions,
            queried,
            label: truth,
        })
    }
}

#[derive(Clone, Copy, Default)]
struct Counts {
    correct: u64,
    answered: u64,
}

impl Counts {
    // One pseudo-count per possible choice. Sum of log weights is equivalent
    // to a product of odds ratios. Use exact ratios so equal votes stay tied.
    fn odds(self, classes: usize) -> Ratio<BigUint> {
        let alternatives = BigUint::from(classes - 1);
        let numerator = &alternatives * (BigUint::from(self.correct) + 1usize);
        let denominator = BigUint::from(self.answered - self.correct) + alternatives;
        if numerator <= denominator {
            Ratio::one()
        } else {
            Ratio::new(numerator, denominator)
        }
    }
}

fn best_member(stats: &[Counts]) -> usize {
    let mut best = 0;
    for (i, member) in stats.iter().enumerate().skip(1) {
        if member.correct > stats[best].correct {
            best = i;
        }
    }
    best
}

fn case_hash(id: &str) -> String {
    format!("{:x}", Sha256::digest(id.as_bytes()))
}

fn cases(doc: &Value) -> Result<&Vec<Value>, String> {
    doc["cases"]
        .as_array()
        .ok_or_else(|| "expected cases array".into())
}

fn fit(doc: &Value) -> Result<Value, String> {
    fields(doc, &["schema", "choices", "members", "cases"])?;
    let layout = Layout::parse(doc)?;
    let rows = cases(doc)?;
    if rows.is_empty() {
        return Err("calibration requires at least one case".into());
    }
    let mut stats = vec![Counts::default(); layout.members.len()];
    let mut hashes = Vec::with_capacity(rows.len());
    for row in rows {
        let id = identifier(row, "id")?;
        hashes.push(case_hash(id));
        let ballots = layout
            .row(row, Mode::Fit)
            .map_err(|e| format!("{id}: {e}"))?;
        for (counts, answer) in stats.iter_mut().zip(ballots.answers) {
            if let Some(choice) = answer {
                counts.answered += 1;
                counts.correct += u64::from(Some(choice) == ballots.label);
            }
        }
    }
    hashes.sort_unstable();
    if hashes.windows(2).any(|w| w[0] == w[1]) {
        return Err("duplicate calibration case ID".into());
    }
    let best = layout.members[best_member(&stats)];
    let counts: Map<String, Value> = layout
        .members
        .iter()
        .zip(stats)
        .map(|(id, c)| {
            (
                id.to_string(),
                json!({"correct":c.correct,"answered":c.answered}),
            )
        })
        .collect();
    let mut policy = json!({"schema":POLICY,"choices":layout.choices,"members":layout.members,
        "calibration_size":rows.len(),"calibration_case_sha256":hashes,"stats":counts,"best_member":best});
    policy["policy_sha256"] = json!(digest(&policy)?);
    Ok(policy)
}

struct Fitted<'a> {
    layout: Layout<'a>,
    best: usize,
    weights: Vec<Ratio<BigUint>>,
    calibration_ids: Vec<&'a str>,
}

impl<'a> Fitted<'a> {
    fn load(doc: &'a Value) -> Result<Self, String> {
        fields(
            doc,
            &[
                "schema",
                "choices",
                "members",
                "calibration_size",
                "calibration_case_sha256",
                "stats",
                "best_member",
                "policy_sha256",
            ],
        )?;
        if doc["schema"] != POLICY {
            return Err("unknown ensemble policy schema".into());
        }
        let mut unsigned = doc.clone();
        unsigned.as_object_mut().unwrap().remove("policy_sha256");
        if doc["policy_sha256"].as_str() != Some(&digest(&unsigned)?) {
            return Err("policy_sha256 mismatch".into());
        }
        let layout = Layout::parse(doc)?;
        let size = doc["calibration_size"]
            .as_u64()
            .ok_or("invalid calibration_size")?;
        let hashes = doc["calibration_case_sha256"]
            .as_array()
            .ok_or("invalid calibration roster")?;
        if size == 0 || hashes.len() as u64 != size {
            return Err("inconsistent calibration size".into());
        }
        let mut calibration_ids = Vec::with_capacity(hashes.len());
        for hash in hashes {
            let s = hash.as_str().ok_or("invalid calibration case hash")?;
            if s.len() != 64
                || !s
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
                || calibration_ids.last().is_some_and(|prev| *prev >= s)
            {
                return Err("expected distinct calibration hashes in sorted order".into());
            }
            calibration_ids.push(s);
        }
        let object = doc["stats"].as_object().ok_or("invalid member stats")?;
        if object.len() != layout.members.len() {
            return Err("member statistics roster mismatch".into());
        }
        let mut stats = Vec::new();
        for id in &layout.members {
            let value = object.get(*id).ok_or("missing member statistics")?;
            fields(value, &["correct", "answered"])?;
            let correct = value["correct"].as_u64().ok_or("invalid correct count")?;
            let answered = value["answered"].as_u64().ok_or("invalid answered count")?;
            if correct > answered || answered > size {
                return Err("inconsistent member counts".into());
            }
            stats.push(Counts { correct, answered });
        }
        let best = best_member(&stats);
        if doc["best_member"].as_str() != Some(layout.members[best]) {
            return Err("inconsistent best member".into());
        }
        let weights = stats
            .into_iter()
            .map(|s| s.odds(layout.choices.len()))
            .collect();
        Ok(Self {
            layout,
            weights,
            best,
            calibration_ids,
        })
    }

    fn prediction(&self, id: &str, ballots: &Ballots, mode: Mode) -> Value {
        let answers = &ballots.answers;
        let mut votes = vec![0usize; self.layout.choices.len()];
        let mut odds = vec![Ratio::one(); self.layout.choices.len()];
        let mut answered = 0;
        for (&answer, weight) in answers.iter().zip(&self.weights) {
            if let Some(choice) = answer {
                votes[choice] += 1;
                odds[choice] *= weight;
                answered += 1;
            }
        }
        let single = answers[self.best];
        let token = |winner: Option<usize>| winner.map(|i| self.layout.choices[i]);
        let plurality = (answered > 0).then(|| preferred_max(&votes, single));
        let weighted = if odds.iter().all(|w| w.is_one()) {
            plurality
        } else {
            Some(preferred_max(&odds, single))
        };
        if mode == Mode::Apply {
            return json!({"id":id,"single":token(single),"plurality":token(plurality),
                "weighted":token(weighted),"answered_members":answered,"queried_members":answers.len()});
        }
        let remaining: Vec<_> = ballots
            .queried
            .iter()
            .enumerate()
            .filter_map(|(i, q)| (!q).then_some(i))
            .collect();
        let decided = if remaining.is_empty() {
            true
        } else if let Some(winner) = weighted {
            // No error independence assumption: all remaining members may agree
            // with any one challenger. Strict inequalities leave ambiguous ties open.
            let remaining_odds: Ratio<BigUint> = remaining
                .iter()
                .map(|&i| &self.weights[i])
                .cloned()
                .product();
            if odds[winner].is_one() {
                remaining_odds.is_one()
                    && votes
                        .iter()
                        .enumerate()
                        .all(|(i, &v)| i == winner || votes[winner] > v + remaining.len())
            } else {
                odds.iter()
                    .enumerate()
                    .all(|(i, v)| i == winner || odds[winner] > v * &remaining_odds)
            }
        } else {
            false
        };
        let next = if decided {
            None
        } else {
            // max_by_key returns its last tie; visit in reverse declared order.
            remaining
                .iter()
                .rev()
                .max_by_key(|&&i| (&self.weights[i], i == self.best))
                .map(|&i| self.layout.members[i])
        };
        json!({"id":id,"status":if decided {"decided"} else {"query"},
            "prediction":if decided {token(weighted)} else {None}, "next_member":next,
            "answered_members":answered,"queried_members":answers.len()-remaining.len()})
    }
}

fn preferred_max<T: Ord>(scores: &[T], preferred: Option<usize>) -> usize {
    let mut winner = preferred.unwrap_or(0);
    for (index, score) in scores.iter().enumerate() {
        if score > &scores[winner] {
            winner = index
        }
    }
    winner
}

fn apply(doc: &Value, mode: Mode) -> Result<Value, String> {
    fields(doc, &["schema", "policy", "cases"])?;
    let fitted = Fitted::load(&doc["policy"])?;
    let rows = cases(doc)?;
    let mut seen = HashSet::new();
    let mut predictions = Vec::with_capacity(rows.len());
    for row in rows {
        let id = identifier(row, "id")?;
        if !seen.insert(id) {
            return Err(format!("duplicate inference case ID: {id}"));
        }
        if fitted
            .calibration_ids
            .binary_search(&case_hash(id).as_str())
            .is_ok()
        {
            return Err(format!("case ID repeats a calibration case: {id}"));
        }
        let ballots = fitted
            .layout
            .row(row, mode)
            .map_err(|e| format!("{id}: {e}"))?;
        predictions.push(fitted.prediction(id, &ballots, mode));
    }
    let (schema, field) = if mode == Mode::Next {
        (STEPS, "steps")
    } else {
        (PREDICTIONS, "predictions")
    };
    Ok(
        json!({"schema":schema,"best_member":fitted.layout.members[fitted.best],
        "policy_sha256":doc["policy"]["policy_sha256"],(field):predictions}),
    )
}

/// Fit on labelled categorical predictions, or apply a frozen policy to disjoint,
/// unlabelled cases. An explicit null answer abstains. Missing member keys are
/// rejected. Compare `single`, `plurality` and `weighted` on identical cases;
/// the strongest calibration member wins ties, followed by declared choice order.
pub fn ensemble_document(doc: &Value) -> Result<Value, String> {
    match doc["schema"].as_str() {
        Some(FIT) => fit(doc),
        Some(APPLY) => apply(doc, Mode::Apply),
        Some(NEXT) => apply(doc, Mode::Next),
        _ => Err("unknown ensemble request schema".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn training() -> Value {
        json!({"schema":FIT, "choices":["A","B","C"], "members":["first","second","third"],
        "cases":[
            {"id":"t1","label":"A","answers":{"first":"A","second":"A","third":"B"}},
            {"id":"t2","label":"B","answers":{"first":"B","second":"C","third":"A"}},
            {"id":"t3","label":"C","answers":{"first":"C","second":null,"third":"C"}}
        ]})
    }

    fn request(policy: &Value, schema: &str, answers: Value) -> Value {
        json!({"schema":schema,"policy":policy,"cases":[{"id":"held","answers":answers}]})
    }

    #[test]
    fn learns_smoothed_odds_and_applies_without_labels() {
        let policy = ensemble_document(&training()).unwrap();
        let fitted = Fitted::load(&policy).unwrap();
        assert_eq!(policy["best_member"], "first");
        assert_eq!(policy["stats"]["second"], json!({"correct":1,"answered":2}));
        assert_eq!(
            fitted.weights[0],
            Ratio::from_integer(BigUint::from(4usize))
        );
        assert_eq!(fitted.weights[1], Ratio::new(4usize.into(), 3usize.into()));
        assert_eq!(fitted.weights[2], Ratio::one());
        let a = json!({"third":"B","second":"B","first":"A"});
        let r = ensemble_document(&request(&policy, APPLY, a)).unwrap();
        assert_eq!(r["predictions"][0]["plurality"], "B");
        assert_eq!(r["predictions"][0]["weighted"], "A");
        let abstain = json!({"third":null,"first":null,"second":null});
        let r = ensemble_document(&request(&policy, APPLY, abstain)).unwrap();
        assert_eq!(r["predictions"][0]["weighted"], Value::Null);
        assert_eq!(r["predictions"][0]["queried_members"], 3);
        assert_eq!(r["predictions"][0]["answered_members"], 0);
    }

    #[test]
    fn ties_fall_back_to_frozen_single_then_choice_order() {
        let mut fit = training();
        fit["cases"] =
            json!([{"id":"t","label":"C","answers":{"first":null,"second":"A","third":"B"}}]);
        let policy = ensemble_document(&fit).unwrap();
        assert_eq!(policy["best_member"], "first");
        for (a, expected) in [
            (json!({"first":"B","third":"C","second":"A"}), "B"),
            (json!({"first":null,"third":"C","second":"B"}), "B"),
            (json!({"second":"C","first":"B","third":"C"}), "C"),
        ] {
            let r = ensemble_document(&request(&policy, APPLY, a)).unwrap();
            assert_eq!(r["predictions"][0]["weighted"], expected);
            assert_eq!(r["predictions"][0]["plurality"], expected);
        }
        fit["members"] = json!(["second", "first", "third"]);
        let p2 = ensemble_document(&fit).unwrap();
        assert_eq!(p2["best_member"], "second");
        assert_ne!(policy["policy_sha256"], p2["policy_sha256"]);
    }

    #[test]
    fn rejects_labels_contamination_incomplete_rosters_and_tampering() {
        let policy = ensemble_document(&training()).unwrap();
        let good = request(
            &policy,
            APPLY,
            json!({"first":null,"second":"A","third":"B"}),
        );
        for (pointer, replacement) in [
            ("/cases/0/id", json!("t2")),
            ("/cases/0/answers/third", json!("D")),
            (
                "/cases/0/answers",
                json!({"first":"A","second":"A","extra":"C"}),
            ),
            ("/cases/0/answers", json!({"first":"A"})),
            ("/policy/members", json!(["second", "first", "third"])),
            ("/policy/best_member", json!("second")),
        ] {
            let mut bad = good.clone();
            *bad.pointer_mut(pointer).unwrap() = replacement;
            assert!(ensemble_document(&bad).is_err());
        }
        for schema in [NEXT, APPLY] {
            let mut bad = good.clone();
            bad["schema"] = schema.into();
            bad["cases"][0]["label"] = "A".into();
            assert!(ensemble_document(&bad).is_err());
            bad["cases"][0].as_object_mut().unwrap().remove("label");
            bad["cases"][0]["allowed_choices"] = json!(["A", "C"]);
            assert!(ensemble_document(&bad).is_err());
        }
        let mut bad = good.clone();
        bad["policy"]["stats"]["first"]["correct"] = json!(4);
        bad["policy"]
            .as_object_mut()
            .unwrap()
            .remove("policy_sha256");
        bad["policy"]["policy_sha256"] = digest(&bad["policy"]).unwrap().into();
        assert!(ensemble_document(&bad).is_err());
        let mut duplicate = training();
        duplicate["cases"][2]["id"] = json!("t1");
        assert!(ensemble_document(&duplicate).is_err());
    }

    #[test]
    fn next_verdict_matches_every_completion_including_abstention() {
        let standard = training();
        let mut zero = standard.clone();
        zero["cases"] =
            json!([{"id":"t","label":"A","answers":{"first":"C","second":"B","third":null}}]);
        let mut equal = zero.clone();
        equal["cases"][0]["answers"] = json!({"first":"A","second":"A","third":"A"});
        let mut early = false;
        for train in [standard, zero, equal] {
            let p = ensemble_document(&train).unwrap();
            let fitted = Fitted::load(&p).unwrap();
            for mask in 0..64 {
                let full = Ballots {
                    answers: (0..3)
                        .map(|i| ((mask >> (i * 2)) & 3usize).checked_sub(1))
                        .collect(),
                    queried: vec![true; 3],
                    label: None,
                };
                let target = fitted.prediction("v", &full, Mode::Apply)["weighted"].clone();
                for seen in 0..8 {
                    let mut partial = Ballots {
                        answers: full.answers.clone(),
                        queried: vec![true; 3],
                        label: None,
                    };
                    for i in 0..3 {
                        if seen & (1 << i) == 0 {
                            partial.answers[i] = None;
                            partial.queried[i] = false
                        }
                    }
                    let step = fitted.prediction("v", &partial, Mode::Next);
                    if step["status"] == "decided" {
                        assert_eq!(step["prediction"], target);
                        early |= seen != 7;
                        assert!(step["next_member"].is_null());
                    } else {
                        let i = fitted
                            .layout
                            .members
                            .iter()
                            .position(|id| Some(*id) == step["next_member"].as_str())
                            .unwrap();
                        assert!(!partial.queried[i]);
                    }
                }
            }
        }
        assert!(early);
    }

    #[test]
    fn public_next_requests_best_first_and_saves_calls_with_safe_margin() {
        let policy = ensemble_document(&training()).unwrap();
        let first = ensemble_document(&request(&policy, NEXT, json!({}))).unwrap();
        assert_eq!(first["steps"][0]["next_member"], "first");
        let decided = ensemble_document(&request(&policy, NEXT, json!({"first":"C"}))).unwrap();
        assert_eq!(decided["steps"][0]["status"], "decided");
        assert_eq!(decided["steps"][0]["prediction"], "C");
        assert_eq!(decided["steps"][0]["queried_members"], 1);
        let second = ensemble_document(&request(&policy, NEXT, json!({"first":null}))).unwrap();
        assert_eq!(second["steps"][0]["next_member"], "second");
        assert_eq!(second["steps"][0]["answered_members"], 0);
    }
}

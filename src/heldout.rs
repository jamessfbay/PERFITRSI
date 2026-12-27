//! Descriptive scoring of blinded host results at registered resource caps.
use crate::protocol::identifier;
use serde_json::{json, Value};
use std::collections::HashSet;

const FULL: u16 = 10_000;

#[derive(Clone, Copy)]
struct Contribution {
    required_bps: u16,
    score: f64,
}

#[derive(Default, Clone, Copy)]
struct Total {
    value: f64,
    correction: f64,
    count: usize,
}

impl Total {
    // Compensated summation keeps small positive and negative contributions.
    fn add(&mut self, value: f64) {
        let next = self.value + value;
        self.correction += if self.value.abs() >= value.abs() {
            (self.value - next) + value
        } else {
            (value - next) + self.value
        };
        self.value = next;
    }
    fn sum(self) -> f64 {
        self.value + self.correction
    }
}

struct Panel {
    entries: Vec<Contribution>,
    offset: Total,
    task_count: usize,
    invalid: usize,
    refused: usize,
}

fn fields(doc: &Value, keys: &[&str]) -> Result<(), String> {
    if doc
        .as_object()
        .is_some_and(|o| o.len() == keys.len() && keys.iter().all(|k| o.contains_key(*k)))
    {
        Ok(())
    } else {
        Err(format!("expected fields {}", keys.join(", ")))
    }
}

fn finite(doc: &Value, key: &str) -> Result<f64, String> {
    doc[key]
        .as_f64()
        .filter(|v| v.is_finite())
        .ok_or_else(|| format!("{key}: expected finite number"))
}

fn units(doc: &Value, key: &str) -> Result<u64, String> {
    doc[key]
        .as_u64()
        .ok_or_else(|| format!("{key}: expected nonnegative integer"))
}

fn required_bps(used: u64, limit: u64) -> u16 {
    ((used as u128 * FULL as u128).div_ceil(limit as u128)).min(FULL as u128 + 1) as u16
}

#[derive(Clone, Copy)]
enum Metric {
    Lift { baseline: f64 },
    Gap { baseline: f64, best: f64 },
}

impl Metric {
    fn from_task(metric: &str, task: &Value) -> Result<Self, String> {
        let baseline = finite(task, "baseline")?;
        match metric {
            "heldout_lift_pp" => {
                fields(task, &["id", "baseline", "time_limit", "compute_limit"])?;
                if !(0.0..=1.0).contains(&baseline) {
                    return Err("lift requires a baseline in [0,1]".into());
                }
                Ok(Self::Lift { baseline })
            }
            "gap_closed" => {
                fields(
                    task,
                    &["id", "baseline", "best", "time_limit", "compute_limit"],
                )?;
                let best = finite(task, "best")?;
                if best == baseline || !(best - baseline).is_finite() {
                    return Err("baseline and theoretical best require a finite nonzero gap".into());
                }
                Ok(Self::Gap { baseline, best })
            }
            _ => Err("metric must be gap_closed or heldout_lift_pp".into()),
        }
    }

    fn zero_offset(self) -> f64 {
        match self {
            Self::Lift { baseline } => -100.0 * baseline,
            Self::Gap { .. } => 0.0,
        }
    }

    fn contribution(self, raw: f64) -> Result<f64, String> {
        match self {
            Self::Lift { .. } if (0.0..=1.0).contains(&raw) => Ok(100.0 * raw),
            Self::Lift { .. } => Err("lift requires observed scores in [0,1]".into()),
            Self::Gap { baseline, best } => {
                if (best > baseline && raw > best) || (best < baseline && raw < best) {
                    return Err("observation exceeds the theoretical best".into());
                }
                Ok(100.0 * ((raw - baseline) / (best - baseline)).max(-1.0))
            }
        }
    }
}

impl Panel {
    fn from_document(doc: &Value, metric_name: &str) -> Result<Self, String> {
        let tasks = doc["tasks"]
            .as_array()
            .filter(|a| !a.is_empty())
            .ok_or("expected nonempty frozen task roster")?;
        let results = doc["results"]
            .as_object()
            .filter(|o| o.len() == tasks.len())
            .ok_or("results must cover the frozen roster exactly")?;
        let repeats = units(doc, "attempts_per_task")?;
        if repeats == 0 {
            return Err("expected positive attempts_per_task".into());
        }
        let mut panel = Self {
            entries: Vec::new(),
            offset: Total::default(),
            task_count: tasks.len(),
            invalid: 0,
            refused: 0,
        };
        let mut ids = HashSet::with_capacity(tasks.len());
        for task in tasks {
            let id = identifier(task, "id")?;
            if !ids.insert(id) {
                return Err(format!("duplicate task: {id}"));
            }
            let metric = Metric::from_task(metric_name, task)?;
            let time = units(task, "time_limit")?;
            let compute = units(task, "compute_limit")?;
            if time == 0 || compute == 0 {
                return Err(format!("{id}: resource limits must be positive"));
            }
            let attempts = results
                .get(id)
                .and_then(Value::as_array)
                .filter(|a| a.len() as u64 == repeats)
                .ok_or_else(|| format!("{id}: supply every scheduled attempt"))?;
            let start = panel.entries.len();
            let mut denominator = attempts.len();
            for attempt in attempts {
                match attempt["status"].as_str() {
                    Some("scored") => {
                        fields(attempt, &["status", "raw", "time_used", "compute_used"])?;
                        let required = required_bps(units(attempt, "time_used")?, time)
                            .max(required_bps(units(attempt, "compute_used")?, compute));
                        let score = metric.contribution(finite(attempt, "raw")?)?;
                        panel.entries.push(Contribution {
                            required_bps: required,
                            score,
                        });
                    }
                    Some("invalid") => {
                        fields(attempt, &["status"])?;
                        panel.invalid += 1;
                    }
                    Some("refused") => {
                        fields(attempt, &["status"])?;
                        panel.refused += 1;
                        if matches!(metric, Metric::Gap { .. }) {
                            denominator -= 1;
                        }
                    }
                    Some("platform_failure") => {
                        return Err(format!(
                            "{id}: replace the failed platform attempt before scoring"
                        ))
                    }
                    _ => return Err(format!("{id}: unknown or missing attempt status")),
                }
            }
            if denominator == 0 {
                return Err(format!("{id}: task has no gradable attempts"));
            }
            for entry in &mut panel.entries[start..] {
                entry.score /= denominator as f64;
            }
            panel.offset.add(metric.zero_offset());
        }
        Ok(panel)
    }

    fn direct(&self, cap: u16) -> Total {
        let mut total = Total::default();
        for entry in &self.entries {
            if entry.required_bps <= cap {
                total.add(entry.score);
                total.count += 1;
            }
        }
        total
    }

    // Sorting fewer attempts than requested outputs avoids a bin per empty query.
    fn sorted(&self, caps: &[u16]) -> Vec<Total> {
        let mut entries = self.entries.clone();
        entries.sort_unstable_by_key(|e| e.required_bps);
        let mut consumed = 0;
        let mut total = Total::default();
        caps.iter()
            .map(|&cap| {
                while consumed < entries.len() && entries[consumed].required_bps <= cap {
                    total.add(entries[consumed].score);
                    total.count += 1;
                    consumed += 1;
                }
                total
            })
            .collect()
    }

    fn totals(&self, caps: &[u16]) -> Vec<Total> {
        if caps.len() == 1 {
            return vec![self.direct(caps[0])];
        }
        // For small inputs, place each attempt directly in its first qualifying
        // query. Dense sweeps use the budget itself as an array index.
        let dense = self
            .entries
            .len()
            .saturating_mul(caps.len().ilog2() as usize)
            > FULL as usize;
        if !dense && caps.len() > self.entries.len() {
            return self.sorted(caps);
        }
        let mut bins = vec![Total::default(); if dense { FULL as usize + 1 } else { caps.len() }];
        for entry in &self.entries {
            let index = if dense {
                entry.required_bps as usize
            } else {
                caps.partition_point(|cap| *cap < entry.required_bps)
            };
            if let Some(bin) = bins.get_mut(index) {
                bin.add(entry.score);
                bin.count += 1;
            }
        }
        let mut cumulative = Total::default();
        let mut cursor = 0;
        caps.iter()
            .enumerate()
            .map(|(i, &cap)| {
                let end = if dense { cap as usize } else { i };
                for bin in &bins[cursor..=end] {
                    cumulative.add(bin.sum());
                    cumulative.count += bin.count;
                }
                cursor = end + 1;
                cumulative
            })
            .collect()
    }
}

/// Aggregate complete held-out score receipts by task under fixed time and compute limits.
/// The host owns the hidden split, grader, candidate identity, budgets, and attempt roster.
pub fn heldout_document(doc: &Value) -> Result<Value, String> {
    score_document(doc, Panel::totals)
}

type Aggregate = fn(&Panel, &[u16]) -> Vec<Total>;

fn score_document(doc: &Value, totals: Aggregate) -> Result<Value, String> {
    fields(
        doc,
        &[
            "schema",
            "metric",
            "candidate",
            "split_id",
            "attempts_per_task",
            "budget_bps",
            "tasks",
            "results",
        ],
    )?;
    if doc["schema"] != "perfit-rsi-heldout/v1" {
        return Err("expected perfit-rsi-heldout/v1".into());
    }
    let candidate = identifier(doc, "candidate")?;
    let split = identifier(doc, "split_id")?;
    let metric = identifier(doc, "metric")?;
    let budgets = doc["budget_bps"]
        .as_array()
        .filter(|a| !a.is_empty() && a.len() <= FULL as usize + 1)
        .ok_or("expected nonempty budget_bps array")?;
    let mut caps = Vec::with_capacity(budgets.len());
    for item in budgets {
        let cap = item
            .as_u64()
            .filter(|x| *x <= FULL as u64)
            .ok_or("budget_bps must be in [0,10000]")? as u16;
        if caps.last().is_some_and(|last| *last >= cap) {
            return Err("budget_bps must be strictly increasing".into());
        }
        caps.push(cap);
    }
    let panel = Panel::from_document(doc, metric)?;
    let rows: Vec<_> = caps
        .iter()
        .zip(totals(&panel, &caps))
        .map(|(cap, total)| {
            let mean = (panel.offset.sum() + total.sum()) / panel.task_count as f64;
            json!({
                "budget_bps": cap,
                "score": mean,
                "within_budget": total.count,
                "over_budget": panel.entries.len() - total.count
            })
        })
        .collect();
    Ok(json!({
        "schema": "perfit-rsi-heldout-result/v1",
        "role": "descriptive_only",
        "metric": metric,
        "candidate": candidate,
        "split_id": split,
        "tasks": panel.task_count,
        "attempts_per_task": doc["attempts_per_task"],
        "invalid": panel.invalid,
        "refused": panel.refused,
        "budgets": rows
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Value {
        crate::parse(include_str!("../examples/heldout.json")).unwrap()
    }

    #[test]
    fn published_metric_examples_and_budget_boundaries() {
        let mut doc = fixture();
        doc["budget_bps"] = json!([4999, 5000, 9999, 10000]);
        let output = heldout_document(&doc).unwrap();
        assert_eq!(output["invalid"], 1);
        assert_eq!(output["refused"], 1);
        assert_eq!(output["budgets"][0]["score"], 0.0);
        assert_eq!(output["budgets"][1]["score"], 12.5);
        assert_eq!(output["budgets"][2]["score"], 12.5);
        assert_eq!(output["budgets"][3]["score"], 37.5);
        assert_eq!(output["budgets"][2]["over_budget"], 1);

        doc["results"]["route-loss"][1]["raw"] = json!(100);
        assert_eq!(
            heldout_document(&doc).unwrap()["budgets"][3]["score"],
            -37.5
        );
        doc["results"]["route-loss"][1]["compute_used"] = json!(u64::MAX);
        assert_eq!(heldout_document(&doc).unwrap()["budgets"][3]["score"], 12.5);
        assert_eq!(required_bps(u64::MAX - 1, u64::MAX), FULL);
        assert_eq!(required_bps(u64::MAX, 1), FULL + 1);
    }

    #[test]
    fn rejects_loss_of_coverage_and_invalid_calibrations() {
        let mut doc = fixture();
        doc["results"]["route-loss"] = json!([{"status":"invalid"}]);
        assert!(heldout_document(&doc).is_err());
        for row in [
            json!({"status":"platform_failure"}),
            json!({"status":"refused"}),
            json!({"status":"scored","raw":-1,"time_used":1,"compute_used":1}),
        ] {
            doc["results"]["route-loss"] = json!([{"status":"refused"},row]);
            assert!(heldout_document(&doc).is_err());
        }
        for key in ["time_limit", "best"] {
            let mut bad = fixture();
            bad["tasks"][0][key] = if key == "best" {
                bad["tasks"][0]["baseline"].clone()
            } else {
                json!(0)
            };
            assert!(heldout_document(&bad).is_err());
        }
        let mut bad = fixture();
        bad["tasks"][1]["id"] = bad["tasks"][0]["id"].clone();
        assert!(heldout_document(&bad).is_err());
        for caps in [
            json!([]),
            json!([20, 10]),
            json!([500, 500]),
            json!([10001]),
        ] {
            bad = fixture();
            bad["budget_bps"] = caps;
            assert!(heldout_document(&bad).is_err());
        }
    }

    #[test]
    fn heldout_lift_uses_the_initial_task_score_and_full_task_weight() {
        let mut doc = fixture();
        doc["metric"] = json!("heldout_lift_pp");
        for task in doc["tasks"].as_array_mut().unwrap() {
            task.as_object_mut().unwrap().remove("best");
        }
        doc["tasks"][1]["baseline"] = json!(0.25);
        doc["results"]["route-loss"][1]["raw"] = json!(0.5);
        // Initial macro score 37.5%; final task scores 37.5% (one invalid) and 25% (one refusal).
        assert_eq!(
            heldout_document(&doc).unwrap()["budgets"][1]["score"],
            -6.25
        );
        // At half budget, the only scored route-loss attempt is over budget.
        assert_eq!(
            heldout_document(&doc).unwrap()["budgets"][0]["score"],
            -18.75
        );
    }

    #[test]
    fn all_refusals_are_failures_for_heldout_lift() {
        let mut doc = fixture();
        doc["metric"] = json!("heldout_lift_pp");
        for task in doc["tasks"].as_array_mut().unwrap() {
            task.as_object_mut().unwrap().remove("best");
            task["baseline"] = json!(0.5);
        }
        for rows in doc["results"].as_object_mut().unwrap().values_mut() {
            *rows = json!([{"status":"refused"},{"status":"refused"}]);
        }
        assert_eq!(
            heldout_document(&doc).unwrap()["budgets"][1]["score"],
            -50.0
        );
    }

    fn synthetic(tasks: usize, cap_count: usize) -> Value {
        let mut roster = Vec::new();
        let mut results = serde_json::Map::new();
        // Raw scores are multiples of 1/8; all inputs are artificial.
        for i in 0..tasks {
            let id = format!("routing-{i}");
            roster.push(
                json!({"id":id,"baseline":4,"best":12,"time_limit":10000,"compute_limit":10000}),
            );
            let rows: Vec<_> = (0..3)
                .map(|r| {
                    json!({"status":"scored","raw":((i*13+r*3)%17) as i64 - 4,
                       "time_used":(i*373+r*2267)%10417,"compute_used":(i*881+r*637)%10147})
                })
                .collect();
            results.insert(id, json!(rows));
        }
        let caps: Vec<_> = (1..=cap_count).map(|i| i * 10000 / cap_count).collect();
        json!({"schema":"perfit-rsi-heldout/v1","metric":"gap_closed","candidate":"routing",
        "split_id":"synthetic","attempts_per_task":3,"budget_bps":caps,"tasks":roster,"results":results})
    }

    fn scans(panel: &Panel, caps: &[u16]) -> Vec<Total> {
        caps.iter().map(|&cap| panel.direct(cap)).collect()
    }

    #[test]
    fn scores_match_scalar_and_sorted_controls_on_sparse_and_dense_panels() {
        for (tasks, ncaps) in [(45, 1), (45, 64), (4096, 256)] {
            let doc = synthetic(tasks, ncaps);
            let panel = Panel::from_document(&doc, "gap_closed").unwrap();
            let caps: Vec<_> = doc["budget_bps"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_u64().unwrap() as u16)
                .collect();
            let expected = scans(&panel, &caps);
            for candidate in [panel.totals(&caps), panel.sorted(&caps)] {
                for (x, y) in candidate.iter().zip(expected.iter()) {
                    assert_eq!(x.count, y.count);
                    assert!((x.sum() - y.sum()).abs() / (tasks as f64) < 1e-10);
                }
            }
        }
    }

    #[test]
    #[ignore = "local timing study, no time threshold"]
    fn benchmark_budget_sweeps() {
        use std::{hint::black_box, time::Instant};
        let mut rows = Vec::new();
        for tasks in [45, 4096] {
            for n in [1, 16, 256, 4096] {
                let doc = synthetic(tasks, n);
                let panel = Panel::from_document(&doc, "gap_closed").unwrap();
                let caps: Vec<_> = doc["budget_bps"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|v| v.as_u64().unwrap() as u16)
                    .collect();
                let raw = serde_json::to_string(&doc).unwrap();
                let controls: [Aggregate; 3] = [Panel::totals, scans, Panel::sorted];
                let mut samples: [Vec<f64>; 6] = std::array::from_fn(|_| Vec::new());
                let mut agreement = true;
                let reference = scans(&panel, &caps);
                for fun in controls {
                    for (a, b) in fun(&panel, &caps).iter().zip(&reference) {
                        agreement &= a.count == b.count
                            && (a.sum() - b.sum()).abs() / (tasks as f64) < 1e-10;
                    }
                }
                assert!(agreement);
                for r in 0..9 {
                    for j in 0..6 {
                        let i = (j + r) % 6;
                        let f = controls[i % 3];
                        let loops = if i < 3 && tasks == 45 && n <= 16 {
                            64
                        } else {
                            1
                        };
                        let start = Instant::now();
                        for _ in 0..loops {
                            if i < 3 {
                                black_box(f(black_box(&panel), black_box(&caps)));
                            } else {
                                let input = crate::parse(black_box(&raw)).unwrap();
                                let report = score_document(&input, f).unwrap();
                                black_box(serde_json::to_vec(&report).unwrap());
                            }
                        }
                        let us = start.elapsed().as_secs_f64() * 1e6 / loops as f64;
                        if r >= 2 {
                            samples[i].push(us);
                        }
                    }
                }
                let medians: Vec<_> = samples
                    .iter_mut()
                    .map(|s| {
                        s.sort_by(f64::total_cmp);
                        s[s.len() / 2]
                    })
                    .collect();
                rows.push(json!({"tasks":tasks,"receipts":tasks*3,"caps":n,"max_allowed_difference_points":1e-10,
                    "prepared_us":{"perfit":medians[0],"direct":medians[1],"sorted":medians[2]},
                    "json_to_json_us":{"perfit":medians[3],"direct":medians[4],"sorted":medians[5]}}));
            }
        }
        println!("{}", json!({"warmups":2,"measured":7,"workloads":rows}));
    }
}

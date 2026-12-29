//! Aggregate repeated scores within a case before making any inference.
use crate::engine::{finite, number, ratio};
use crate::protocol::identifier;
use num_rational::BigRational as Ratio;
use num_traits::{One, Zero};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Measurement {
    /// Zero selects the original Boolean contract. One selects a scalar in [0,1].
    pub repeats: usize,
    pub judge_version: Option<String>,
    pub latency_metric: Option<String>,
    /// Veto loss of a previously reached checker milestone on any pair.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub preserve_level: Option<u8>,
    /// Largest allowed absolute loss per case, in millionths of full scale.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_case_loss_ppm: Option<u32>,
    pub groups: Vec<String>,
    pub min_group_pairs: usize,
    pub max_group_loss_bps: usize,
}
impl Measurement {
    pub(crate) fn validate(&self) -> Result<(), String> {
        if self.max_case_loss_ppm.is_some_and(|v| v > 1_000_000) {
            return Err("max_case_loss_ppm exceeds full scale".into());
        }
        if self.preserve_level.is_some_and(|level| level > 4) {
            return Err("preserve_level must be in 0..4".into());
        }
        if self.repeats > 128
            || self.repeats > 1 && self.judge_version.is_none()
            || self
                .judge_version
                .as_ref()
                .is_some_and(|s| s.trim().is_empty())
            || self
                .latency_metric
                .as_ref()
                .is_some_and(|s| s.trim().is_empty())
            || self.groups.len() > 128
            || self.groups.iter().any(|s| s.trim().is_empty())
            || self.groups.iter().collect::<BTreeSet<_>>().len() != self.groups.len()
            || !self.groups.is_empty() && self.min_group_pairs == 0
            || self.max_group_loss_bps > 10000
        {
            return Err("invalid repeats, judge, latency or group policy".into());
        }
        Ok(())
    }
    pub(crate) fn score(&self, record: &Value, key: &str) -> Result<Option<(Ratio, f64)>, String> {
        if let Some(v) = &self.judge_version {
            if record["judge_version"] != *v {
                return Err("judge version mismatch".into());
            }
        }
        let raw = &record[key];
        if raw.is_null() {
            return Ok(None);
        }
        if self.repeats == 0 {
            return Ok(Some((
                ratio(
                    u8::from(raw.as_bool().ok_or("expected Boolean primary")?),
                    1,
                ),
                0.,
            )));
        }
        let scores = if self.repeats == 1 {
            std::slice::from_ref(raw)
        } else {
            raw.as_array()
                .filter(|a| a.len() == self.repeats)
                .ok_or("wrong number of judge repeats")?
                .as_slice()
        };
        let mut sum = Ratio::zero();
        let (mut avg, mut m2) = (0., 0.);
        for (i, v) in scores.iter().enumerate() {
            if v.is_null() {
                return Ok(None);
            }
            let n = number(v, false)
                .filter(|v| v <= &Ratio::one())
                .ok_or("expected a score in [0,1]")?;
            let x = finite(&n)?;
            sum += n;
            let d = x - avg;
            avg += d / (i + 1) as f64;
            m2 += d * (x - avg);
        }
        Ok(Some((
            sum / ratio(scores.len(), 1),
            m2 / (scores.len() - 1).max(1) as f64,
        )))
    }
}

#[derive(Default)]
pub(crate) struct Panel {
    pub scores: Vec<[Option<Ratio>; 2]>,
    pub variances: [f64; 2],
    latency: [Vec<Ratio>; 2],
    case_losses: Vec<String>,
    level_losses: Vec<String>,
    level_gains: Vec<String>,
    groups: BTreeMap<String, (usize, Ratio)>,
}

impl Panel {
    pub fn observe(
        &mut self,
        pair: &Value,
        cfg: &Measurement,
        scores: [Option<Ratio>; 2],
        missing: &mut Vec<String>,
    ) -> Result<(), String> {
        if let (Some(limit), [Some(a), Some(b)]) = (cfg.max_case_loss_ppm, &scores) {
            if a - b > ratio(limit, 1_000_000) {
                self.case_losses.push(identifier(pair, "case_id")?.into());
            }
        }
        if let Some(level) = cfg.preserve_level {
            let mut met = [None; 2];
            for (i, arm) in ["baseline", "candidate"].iter().enumerate() {
                let v = &pair[arm]["milestone"];
                if v.is_null() {
                    missing.push(format!("{}.{}.milestone", pair["case_id"], arm));
                } else {
                    let value = v
                        .as_i64()
                        .filter(|x| (-1..=4).contains(x))
                        .ok_or("expected integer milestone -1..4")?;
                    met[i] = Some(value >= i64::from(level));
                }
            }
            match met {
                [Some(true), Some(false)] => {
                    self.level_losses.push(identifier(pair, "case_id")?.into())
                }
                [Some(false), Some(true)] => {
                    self.level_gains.push(identifier(pair, "case_id")?.into())
                }
                _ => (),
            }
        }
        if let Some(key) = &cfg.latency_metric {
            for (i, arm) in ["baseline", "candidate"].iter().enumerate() {
                let v = &pair[arm][key];
                if v.is_null() {
                    missing.push(format!("{}.{}.{}", pair["case_id"], arm, key));
                } else {
                    self.latency[i].push(number(v, false).ok_or("invalid latency")?);
                }
            }
        }
        if !cfg.groups.is_empty() {
            let name = identifier(pair, "group")?;
            if !cfg.groups.iter().any(|v| v == name) {
                return Err("undeclared group".into());
            }
            if let [Some(a), Some(b)] = &scores {
                let g = self.groups.entry(name.into()).or_default();
                g.0 += 1;
                g.1 += b - a;
            }
        }
        self.scores.push(scores);
        Ok(())
    }

    pub fn guards(
        &mut self,
        cfg: &Measurement,
        limit: usize,
        monitor: bool,
        missing: &mut Vec<String>,
        vetoes: &mut Vec<String>,
    ) -> Result<Value, String> {
        let mut out = json!({"groups":{}});
        if let Some(limit) = cfg.max_case_loss_ppm {
            let breach = !self.case_losses.is_empty();
            if breach {
                vetoes.push("primary score exceeded the per-case loss limit".into());
            }
            out["case_loss"] =
                json!({"limit_ppm":limit,"breach":breach,"lost_cases":self.case_losses});
        }
        if let Some(level) = cfg.preserve_level {
            let breach = !self.level_losses.is_empty();
            if breach {
                vetoes.push(format!("candidate lost previously reached level {level}"));
            }
            out["milestone"] = json!({"level":level,"breach":breach,
                "lost_cases":self.level_losses,"gained_cases":self.level_gains});
        }
        if let Some(key) = &cfg.latency_metric {
            for v in &mut self.latency {
                v.sort_unstable();
            }
            let [a, b] = &self.latency;
            if !a.is_empty() && a.len() == self.scores.len() && b.len() == a.len() {
                for q in [95, 99] {
                    let index = (a.len() * q).div_ceil(100) - 1;
                    let breach = b[index] > &a[index] * ratio(10000 + limit, 10000);
                    out["latency"][format!("p{q}")] = json!({"metric":key,"baseline":finite(&a[index])?,"candidate":finite(&b[index])?,"breach":breach});
                    if breach {
                        vetoes.push(format!("{key} p{q} exceeded the allowed regression"));
                    }
                }
            }
        }
        for name in &cfg.groups {
            let (n, total) = self.groups.get(name).cloned().unwrap_or_default();
            let enough = n >= cfg.min_group_pairs;
            if !enough && !monitor {
                missing.push(format!("group {name} needs {} pairs", cfg.min_group_pairs));
            }
            let avg = total / ratio(n.max(1), 1);
            let breach = enough && avg < -ratio(cfg.max_group_loss_bps, 10000);
            if breach {
                vetoes.push(format!("primary score regressed in group {name}"));
            }
            out["groups"][name] =
                json!({"pairs":n,"mean_delta":(n!=0).then_some(finite(&avg)?),"breach":breach});
        }
        Ok(out)
    }
    pub fn diagnostics(&self, key: &str, up: usize, down: usize) -> Result<Value, String> {
        let mut deltas = vec![];
        for pair in &self.scores {
            if let [Some(a), Some(b)] = pair {
                deltas.push(finite(&(b - a))?);
            }
        }
        let n = deltas.len();
        let sum = deltas.iter().sum::<f64>();
        let mean = sum / n.max(1) as f64;
        let var = deltas.iter().map(|x| (x - mean).powi(2)).sum::<f64>()
            / n.saturating_sub(1).max(1) as f64;
        let total = self.scores.len();
        let gap = (total - n) as f64;
        Ok(
            json!({"primary_metric":key,"total_pairs":total,"comparable_pairs":n,
            "counts":{"improved":up,"regressed":down,"tied":n-up-down},
            "absolute_gain":(n>0).then_some(mean),"paired_variance":(n>1).then_some(var),
            "missing_mean_bounds":(total>0).then_some([(sum-gap)/total.max(1) as f64,(sum+gap)/total.max(1) as f64]),
            "within_case_variance":self.variances.map(|s|s/total.max(1) as f64)}),
        )
    }
}
pub(crate) fn bound(mean: f64, n: u64) -> f64 {
    (-0.5 * n as f64 * mean.max(0.).powi(2)).exp()
}

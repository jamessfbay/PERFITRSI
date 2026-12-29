use super::*;

#[derive(Serialize, Deserialize, Default, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub(super) struct Usage {
    pub cases: u64,
    pub tokens: u64,
    pub micros: u64,
}
impl Usage {
    pub fn covers(&self, u: Self) -> bool {
        self.cases >= u.cases && self.tokens >= u.tokens && self.micros >= u.micros
    }
    pub fn add(self, u: Self) -> Option<Self> {
        Some(Self {
            cases: self.cases.checked_add(u.cases)?,
            tokens: self.tokens.checked_add(u.tokens)?,
            micros: self.micros.checked_add(u.micros)?,
        })
    }
}
#[derive(Serialize, Deserialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub(super) struct Quota {
    pub total: Usage,
    pub per_job: Usage,
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(default, deny_unknown_fields)]
pub(super) struct Limits {
    pub max_pending: usize,
    pub batch_size: usize,
    pub lookup_seconds: u64,
    pub rollback_seconds: u64,
    pub monitor_seconds: u64,
    pub harm_min_pairs: usize,
    pub require_allocation: bool,
    pub quota: Option<Quota>,
    pub patch_keys: Option<Vec<String>>,
}
impl Default for Limits {
    fn default() -> Self {
        Self {
            max_pending: 1024,
            batch_size: 32,
            lookup_seconds: 30,
            rollback_seconds: 300,
            monitor_seconds: 0,
            require_allocation: false,
            harm_min_pairs: 10,
            quota: None,
            patch_keys: None,
        }
    }
}
impl Limits {
    pub fn validate(&self, usage: Usage, rules: &[project::Rule]) -> Result<()> {
        if !(1..=4096).contains(&self.max_pending)
            || !(1..=self.max_pending.min(256)).contains(&self.batch_size)
            || !(1..=3600).contains(&self.lookup_seconds)
            || !(1..=86400).contains(&self.rollback_seconds)
            || self.monitor_seconds > 86400
            || !(1..=100_000).contains(&self.harm_min_pairs)
        {
            return Err("invalid queue, monitor or recovery limits".into());
        }
        if let Some(q) = self.quota {
            if !q.total.covers(usage) || !q.total.covers(q.per_job) || q.per_job.cases == 0 {
                return Err("invalid total or per-job quota".into());
            }
        }
        if let Some(keys) = &self.patch_keys {
            for rule in rules {
                if rule
                    .patch
                    .as_object()
                    .unwrap()
                    .keys()
                    .any(|k| !keys.contains(k))
                {
                    return Err("patch key outside project allowlist".into());
                }
            }
        }
        Ok(())
    }
}

impl State {
    pub(super) fn configure(&mut self, doc: &Value) -> Result<()> {
        if self.job.is_some() || !matches!(self.phase, Idle | Stopped | AwaitingRules | Observer) {
            return Err("configuration requires a quiescent scope".into());
        }
        if doc["op"] == "configure" && doc.get("trust").is_some() {
            if self.trust.is_some() {
                return Err("verification keys are already pinned".into());
            }
            self.trust = trust::Trust::parse(doc)?;
        }
        if let Some(v) = doc.get("policy") {
            let p: crate::GatePolicy =
                serde_json::from_value(v.clone()).map_err(|e| e.to_string())?;
            p.validate()?;
            if self.attempt > 0 && p.alpha_bps > self.policy.alpha_bps {
                return Err("cannot increase alpha after testing".into());
            }
            self.policy = p;
        }
        if let Some(v) = doc.get("limits") {
            let limits: Limits = serde_json::from_value(v.clone()).map_err(|e| e.to_string())?;
            limits.validate(self.usage, &self.rules)?;
            if limits.max_pending < self.pending.len() {
                return Err("pending queue exceeds new cap".into());
            }
            self.limits = limits;
        }
        for key in ["budget", "max_stalled", "window_seconds", "canary_percent"] {
            if doc.get(key).is_none() {
                continue;
            }
            let v = number(doc, key)?;
            match key {
                "budget" if v >= self.spent => self.budget = v,
                "max_stalled" if v > 0 => self.max_stalled = v,
                "window_seconds" if (1..=2592000).contains(&v) => self.window_seconds = v,
                "canary_percent" if (1..=25).contains(&v) => self.canary_percent = v,
                _ => return Err(format!("invalid {key}")),
            }
        }
        if self.window_seconds > 60 && self.limits.monitor_seconds == 0 {
            self.limits.monitor_seconds = 60;
        }
        if self.limits.monitor_seconds >= self.window_seconds {
            return Err("monitor interval must be shorter than the observation window".into());
        }
        if self.phase == Stopped && doc["restart"] == true {
            if self.budget <= self.spent || self.stalled >= self.max_stalled {
                return Err("raise exhausted limits before restarting".into());
            }
            self.approval = Value::Null;
            self.retry_phase = None;
            self.set(Idle, "owner reopened scope for fresh feedback");
        }
        self.validate_generator()
    }
}

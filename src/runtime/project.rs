//! Immutable project definitions. The engine treats patches as opaque host data.
use super::*;

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Rule {
    pub on: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub family: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    vary: Option<Variation>,
    pub patch: Value,
    pub goal: String,
    pub falsifier: String,
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct Variation {
    field: String,
    values: Vec<Value>,
}

#[derive(Serialize, Deserialize, Default)]
pub(super) struct Outcomes {
    pub promoted: u64,
    pub failed: u64,
}

pub(super) fn rules(profile: &str, supplied: Option<&Value>) -> Result<Vec<Rule>> {
    let value = match supplied {
        Some(value) => value.clone(),
        None => crate::parse(include_str!("../../examples/runtime-presets.json"))?[profile].take(),
    };
    let rules: Vec<Rule> = serde_json::from_value(value)
        .map_err(|e| format!("expected candidate rules for {profile}: {e}"))?;
    if rules.is_empty() || rules.len() > 1024 {
        return Err("provide at least one bounded candidate rule".into());
    }
    let mut expanded = vec![];
    for mut rule in rules {
        if json!(rule).to_string().len() > 16384
            || rule
                .family
                .as_ref()
                .is_some_and(|s| s.is_empty() || s.trim() != s || s.len() > 128)
            || rule.on.is_empty()
            || rule.on.iter().any(|s| s.trim().is_empty() || s.trim() != s)
            || rule.goal.trim().is_empty()
            || rule.falsifier.trim().is_empty()
            || rule.patch.as_object().is_none_or(|o| o.is_empty())
        {
            return Err(
                "each rule requires signal names, a nonempty patch, goal and falsifier".into(),
            );
        }
        if let Some(v) = rule.vary.take() {
            if rule.family.is_none()
                || v.field.trim().is_empty()
                || rule.patch.get(&v.field).is_some()
                || !(1..=32).contains(&v.values.len())
                || v.values
                    .iter()
                    .any(|x| !x.is_boolean() && !x.is_number() && !x.is_string())
            {
                return Err("vary requires a family, a new field and 1..32 scalar choices".into());
            }
            for value in v.values {
                let mut candidate = rule.clone();
                candidate.patch[&v.field] = value;
                expanded.push(candidate);
            }
        } else {
            expanded.push(rule);
        }
        if expanded.len() > 1024 {
            return Err("expanded candidate limit exceeded".into());
        }
    }
    Ok(expanded)
}

impl State {
    pub(super) fn extend_rules(&mut self, doc: &Value) -> Result<()> {
        if self.project.is_none()
            || self.paused
            || self.spent >= self.budget
            || self.stalled >= self.max_stalled
            || doc["parent"] != self.baseline
            || !matches!(self.phase, Idle | AwaitingRules)
        {
            return Err("new hypotheses require an idle project or an exhausted rule set, budget and the current parent".into());
        }
        let additional = rules(&self.profile, Some(&doc["rules"]))?;
        self.limits.validate(self.usage, &additional)?;
        if self.rules.len() + additional.len() > 1024 {
            return Err("too many rules".into());
        }
        for rule in additional {
            if self.rules.iter().any(|old| old.patch == rule.patch) {
                return Err("candidate patch already registered".into());
            }
            self.rules.push(rule);
        }
        self.set(Idle, "new rules registered; waiting for matching evidence");
        Ok(())
    }

    pub(super) fn project_context(&self, mut value: Value) -> Value {
        if let Some(project) = &self.project {
            value["project"] = json!(project);
        }
        value
    }

    pub(super) fn profile_spec(&self) -> Result<crate::protocol::Profile> {
        crate::protocol::profile(&self.profile, self.manifest.as_ref())
    }

    pub(super) fn bind(&mut self, doc: &Value) -> Result<()> {
        if self.project.is_none()
            || self.phase != Observer
            || !self.handover.is_null()
            || doc["active"] != self.baseline
            || doc.get("canary") != Some(&Value::Null)
            || doc["simulated"] != self.simulated
        {
            return Err(
                "expected an unbound project, registered baseline and no active canary".into(),
            );
        }
        self.epoch = id(doc, "epoch")?.into();
        self.confirmed = json!({"active":self.baseline,"canary":null,"epoch":self.epoch});
        self.versions
            .insert(self.baseline.clone(), json!({"host_id":self.baseline}));
        self.set(Idle, "host confirmed baseline; waiting for feedback");
        Ok(())
    }

    // First protect the oldest serviceable signal. Within that cohort prefer
    // families with better smoothed outcomes, then broader coverage and smaller patches.
    pub(super) fn select_rule(&self, ledger: &Ledger) -> Result<Option<&Rule>> {
        let mut best = None;
        for rule in &self.rules {
            if ledger.known("patch", &digest(&rule.patch)?)?
                || self.versions.values().any(|v| v["patch"] == rule.patch)
            {
                continue;
            }
            let mut oldest = u64::MAX;
            let mut count = 0usize;
            for (key, signal) in &self.pending {
                if rule.on.iter().any(|kind| signal["kind"] == *kind) {
                    oldest = oldest.min(self.queue_order.get(key).copied().unwrap_or_default());
                    count += 1;
                }
            }
            let family_score = rule
                .family
                .as_ref()
                .and_then(|name| self.outcomes.get(name))
                .map_or(500_000, |h| {
                    (h.promoted + 1) * 1_000_000 / (h.promoted + h.failed + 2)
                });
            let rank = (
                oldest,
                std::cmp::Reverse(family_score),
                std::cmp::Reverse(count),
                rule.patch.as_object().unwrap().len(),
            );
            if count > 0 && best.is_none_or(|(prior, _)| rank < prior) {
                best = Some((rank, rule));
            }
        }
        Ok(best.map(|(_, rule)| rule))
    }
}

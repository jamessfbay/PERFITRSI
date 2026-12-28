//! Immutable project definitions. The engine treats patches as opaque host data.
use super::*;

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Rule {
    pub on: Vec<String>,
    pub patch: Value,
    pub goal: String,
    pub falsifier: String,
}

pub(super) fn rules(profile: &str, supplied: Option<&Value>) -> Result<Vec<Rule>> {
    let value = match supplied {
        Some(value) => value.clone(),
        None => crate::parse(include_str!("../../examples/runtime-presets.json"))?[profile].take(),
    };
    let rules: Vec<Rule> = serde_json::from_value(value)
        .map_err(|e| format!("expected candidate rules for {profile}: {e}"))?;
    if rules.is_empty() {
        return Err("provide at least one bounded candidate rule".into());
    }
    for rule in &rules {
        if rule.on.is_empty()
            || rule.on.iter().any(|s| s.trim().is_empty() || s.trim() != s)
            || rule.goal.trim().is_empty()
            || rule.falsifier.trim().is_empty()
            || rule.patch.as_object().is_none_or(|o| o.is_empty())
        {
            return Err(
                "each rule requires signal names, a nonempty patch, goal and falsifier".into(),
            );
        }
    }
    Ok(rules)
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

    pub(super) fn select_rule(&self) -> Option<&Rule> {
        self.rules.iter().find(|rule| {
            self.pending
                .values()
                .any(|s| rule.on.iter().any(|kind| s["kind"] == *kind))
                && !self.versions.values().any(|v| v["patch"] == rule.patch)
        })
    }
}

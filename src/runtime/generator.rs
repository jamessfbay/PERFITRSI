//! Synthesize a new declarative override from labeled failures, or request
//! an open-ended proposal from a separate, metered adapter.
use super::*;

#[derive(Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Generator {
    Learn {
        features: Vec<String>,
        actions: Vec<String>,
    },
    Adapter {
        protocol: String,
    },
}

impl Generator {
    pub fn parse(doc: &Value) -> Result<Option<Self>> {
        let Some(value) = doc.get("generator") else {
            return Ok(None);
        };
        id(doc, "project")?;
        let g: Self = serde_json::from_value(value.clone()).map_err(|e| e.to_string())?;
        match &g {
            Self::Learn { features, actions } => {
                for list in [features, actions] {
                    if list.is_empty()
                        || list.len() > 32
                        || list.iter().any(|s| s.trim().is_empty() || s.len() > 128)
                    {
                        return Err("declare 1..32 allowed features and actions".into());
                    }
                }
            }
            Self::Adapter { protocol } if protocol.trim().is_empty() || protocol.len() > 128 => {
                return Err("expected generator protocol".into())
            }
            _ => (),
        }
        Ok(Some(g))
    }
    pub fn retain(&self, signal: &Value, retained: &mut Value) -> Result<()> {
        if let Self::Learn { features, actions } = self {
            let data = signal["features"]
                .as_object()
                .ok_or("missing training features")?;
            let label = id(signal, "desired_action")?;
            if data.is_empty()
                || !actions.iter().any(|s| s == label)
                || data.iter().any(|(k, v)| {
                    !features.contains(k) || !(v.is_boolean() || v.is_number() || v.is_string())
                })
            {
                return Err("unexpected training feature or action".into());
            }
            retained["features"] = signal["features"].clone();
            retained["desired_action"] = json!(label);
        }
        Ok(())
    }
}

impl State {
    pub(super) fn validate_generator(&self) -> Result<()> {
        if let Some(g) = &self.generator {
            let keys = self
                .limits
                .patch_keys
                .as_ref()
                .filter(|keys| !keys.is_empty())
                .ok_or("automatic generation requires limits.patch_keys")?;
            if matches!(g, Generator::Learn { .. }) && !keys.iter().any(|s| s == "override") {
                return Err("learn requires the override key".into());
            }
        }
        Ok(())
    }
    pub(super) fn take_batch(&mut self, kinds: Option<&[String]>) {
        self.triggers.clear();
        let mut keys: Vec<_> = self
            .pending
            .iter()
            .filter(|(_, s)| kinds.is_none_or(|names| names.iter().any(|name| s["kind"] == *name)))
            .map(|(k, _)| k.clone())
            .collect();
        keys.sort_by_key(|k| self.queue_order.get(k).copied().unwrap_or_default());
        for k in keys.into_iter().take(self.limits.batch_size) {
            self.triggers.push(self.pending.remove(&k).unwrap());
            self.queue_order.remove(&k);
        }
    }

    pub(super) fn generate(&mut self, ledger: &Ledger) -> Result<()> {
        self.take_batch(None);
        self.new_round();
        self.candidate = Value::Null;
        match &self.generator {
            Some(Generator::Adapter { .. }) => {
                self.set(Propose, "waiting for a new project-specific hypothesis");
                Ok(())
            }
            Some(Generator::Learn { features, .. }) => {
                // Seed each conjunction with a positive case. Add predicates
                // that exclude the most conflicting labels. Never emit an
                // unconditional override or a previously tried patch.
                let mut best = None;
                for seed in &self.triggers {
                    let Some(label) = seed["desired_action"].as_str() else {
                        continue;
                    };
                    let mut matched: Vec<_> = self
                        .triggers
                        .iter()
                        .filter(|s| s["features"].is_object())
                        .collect();
                    let mut guard = BTreeMap::new();
                    for _ in 0..features.len() {
                        let choice = features
                            .iter()
                            .filter(|key| {
                                !guard.contains_key(key.as_str())
                                    && !seed["features"][*key].is_null()
                            })
                            .max_by_key(|key| {
                                let same =
                                    |s: &Value| s["features"][*key] == seed["features"][*key];
                                (
                                    matched
                                        .iter()
                                        .filter(|s| s["desired_action"] != label && !same(s))
                                        .count(),
                                    matched
                                        .iter()
                                        .filter(|s| s["desired_action"] == label && same(s))
                                        .count(),
                                )
                            });
                        let Some(key) = choice else {
                            break;
                        };
                        guard.insert(key.clone(), seed["features"][key].clone());
                        matched.retain(|s| s["features"][key] == seed["features"][key]);
                        if matched.iter().any(|s| s["desired_action"] != label) {
                            continue;
                        }
                        let patch = json!({"override":{"when":guard,"action":label}});
                        if ledger.known("patch", &digest(&patch)?)? {
                            continue;
                        }
                        let rank = (matched.len(), std::cmp::Reverse(guard.len()));
                        if best.as_ref().is_none_or(|(r, _)| rank > *r) {
                            best = Some((rank, patch));
                        }
                        break;
                    }
                }
                if let Some((_, patch)) = best {
                    let rule = json!({"on":["failure","regression","cost"],"family":"learned-override",
                        "patch":patch,"goal":"Correct the labeled failures sharing these features.",
                        "falsifier":"Reject if fresh paired utility fails to improve or a protected slice regresses."});
                    self.install_generated(ledger, &rule)
                } else {
                    self.finish(
                        false,
                        "no new consistent override, waiting for fresh labeled feedback",
                    );
                    Ok(())
                }
            }
            None => Err("missing generator".into()),
        }
    }

    pub(super) fn install_generated(&mut self, ledger: &Ledger, value: &Value) -> Result<()> {
        let mut rules = project::rules(&self.profile, Some(&json!([value])))?;
        self.limits.validate(self.usage, &rules)?;
        let rule = rules.pop().unwrap();
        if !rules.is_empty()
            || !self
                .triggers
                .iter()
                .any(|t| rule.on.iter().any(|k| t["kind"] == *k))
        {
            return Err("expected one proposal targeting the current failures".into());
        }
        if ledger.known("patch", &digest(&rule.patch)?)? {
            self.finish(false, "generator returned a previously tried patch");
            return Ok(());
        }
        self.install(rule)
    }
}

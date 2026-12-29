use super::*;

impl State {
    pub(super) fn signal(&mut self, ledger: &Ledger, signal: &Value) -> Result<bool> {
        let event = id(signal, "event_id")?;
        let case = id(signal, "case_id")?;
        let evidence = id(signal, "evidence_id")?;
        let kind = id(signal, "kind")?;
        let version = id(signal, "version")?;
        if !matches!(kind, "failure" | "regression" | "cost")
            && !self.rules.iter().any(|r| r.on.iter().any(|s| s == kind))
        {
            return Err("invalid signal kind".into());
        }
        if ledger.known("legacy_event", event)? {
            return Ok(false);
        }
        if version != self.baseline && !ledger.known("event", event)? {
            return Ok(false);
        }
        if signal.to_string().len() > 4096 {
            return Err("signal exceeds 4096 bytes".into());
        }
        if !ledger.claim("event", event, signal)? {
            return Ok(false);
        }
        if !ledger.claim("signal_evidence", evidence, &json!([case, version, kind]))? {
            return Ok(false);
        }
        let key = digest(&json!([case, kind, version]))?;
        // Only forward the signal contract. Opaque metadata remains in the host.
        let mut retained = json!({"case_id":case,"kind":kind,"version":version,"event_id":event,"evidence_id":evidence});
        if let Some(g) = &self.generator {
            g.retain(signal, &mut retained)?;
        }
        self.enqueue(key, retained)?;
        if matches!(self.phase, Idle | AwaitingRules) {
            self.set(Idle, "fresh feedback available");
        }
        Ok(true)
    }

    pub(super) fn enqueue(&mut self, key: String, signal: Value) -> Result<()> {
        if !self.pending.contains_key(&key) {
            if self.pending.len() >= self.limits.max_pending {
                return Err("pending queue full, retry later".into());
            }
            self.arrival += 1;
            self.queue_order.insert(key.clone(), self.arrival);
        }
        self.pending.insert(key, signal);
        Ok(())
    }

    fn fence(&mut self, ledger: &Ledger, doc: &Value) -> Result<()> {
        let manifest = &doc["manifest"];
        if !self.handover.is_null() && self.handover["manifest"] == *manifest {
            return Ok(());
        }
        if self.phase != Observer || !self.handover.is_null() {
            return Err("handover already registered".into());
        }
        if manifest["tenant"] != self.tenant
            || manifest["profile"] != self.profile
            || manifest["project"] != json!(self.project)
            || manifest["active"] != self.baseline
            || manifest["legacy_scan"] != false
            || manifest["legacy_dispatch"] != false
            || manifest["legacy_promotion"] != false
            || manifest["unsettled_jobs"] != 0
            || manifest["simulated"] != self.simulated
            || number(manifest, "observed_events")? == 0
        {
            return Err("require registered baseline, parallel observation, all legacy writers fenced and outstanding jobs reconciled".into());
        }
        self.epoch = id(manifest, "epoch")?.into();
        for (version, artifact) in manifest["versions"]
            .as_object()
            .ok_or("missing version map")?
        {
            if version.trim().is_empty() || !artifact.is_object() {
                return Err("invalid version mapping".into());
            }
            self.versions.insert(version.clone(), artifact.clone());
        }
        if !self.versions.contains_key(&self.baseline) {
            return Err("missing baseline mapping".into());
        }
        for event in manifest["nox_ids"].as_array().ok_or("missing NOX ledger")? {
            let event = event
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("invalid NOX id")?;
            ledger.claim("legacy_event", event, &Value::Null)?;
            self.pending.retain(|_, s| s["event_id"] != event);
        }
        self.queue_order.retain(|k, _| self.pending.contains_key(k));
        for item in manifest["inflight"]
            .as_array()
            .ok_or("missing in-flight roster")?
        {
            let old = id(item, "round_id")?;
            if item["parent"] != self.baseline
                || item["settled"] != true
                || !ledger.claim("legacy_round", old, item)?
            {
                return Err("invalid, duplicate or unsettled in-flight round".into());
            }
            self.signal(ledger, &item["signal"])?;
        }
        self.confirmed = json!({"active":self.baseline,"canary":null,"epoch":self.epoch});
        self.handover = json!({"sha256":digest(manifest)?,"manifest":manifest});
        self.reason = "owner must accept the fenced host manifest".into();
        Ok(())
    }

    pub(super) fn control(
        &mut self,
        ledger: &Ledger,
        doc: &Value,
        op: &str,
        now: u64,
    ) -> Result<()> {
        match op {
            "bind" => self.bind(doc)?,
            "extend" => self.extend_rules(doc)?,
            "signal" => {
                self.signal(ledger, &doc["signal"])?;
            }
            "fence" => self.fence(ledger, doc)?,
            "takeover"
                if self.phase == Observer
                    && !self.handover.is_null()
                    && doc["sha256"] == self.handover["sha256"] =>
            {
                self.set(Idle, "waiting for unprocessed failures");
            }
            "pause" => {
                self.paused = true;
                if matches!(self.phase, Observe | Promote) && self.job.is_none() {
                    self.rollback("operator paused rollout");
                }
            }
            "resume" => self.paused = false,
            "approve" | "deny" if self.phase == Approval && !self.paused => {
                let actor = id(doc, "reviewer")?;
                if actor != self.reviewer_id
                    || actor == self.owner
                    || id(doc, "binding")? != self.binding()?
                    || doc["binding"] != self.approval["binding"]
                {
                    return Err("independent reviewer and current release binding required".into());
                }
                self.approval["reviewer"] = json!(actor);
                self.approval["decision"] = json!(op);
                self.approval["at"] = json!(now);
                if op == "approve" {
                    self.set(Canary, "approved for bounded rollout")
                } else {
                    self.finish(false, "release denied")
                }
            }
            "retry" if matches!(self.phase, Evidence | EvaluatorFault) => {
                let key = id(doc, "new_input_id")?;
                if !ledger.claim("retry", key, &json!(self.round))? {
                    return Err("fresh input required".into());
                }
                if self.retry_phase.is_none() {
                    return Err("missing retry target".into());
                }
                self.snapshot.clear();
                self.set(Freeze, "fresh input registered");
            }
            "stop"
                if self.job.is_none()
                    && matches!(
                        self.phase,
                        Idle | Propose
                            | Replay
                            | AwaitingRules
                            | Shadow
                            | Freeze
                            | Evidence
                            | EvaluatorFault
                            | Approval
                            | Canary
                    ) =>
            {
                self.set(Stopped, id(doc, "reason")?);
            }
            _ => return Err("operation invalid for phase or stale binding".into()),
        }
        Ok(())
    }

    pub(super) fn binding(&self) -> Result<String> {
        let mut data=self.project_context(json!({"purpose":"production-release/v1","tenant":self.tenant,"profile":self.profile,
            "epoch":self.epoch,"simulated":self.simulated,"round":self.round,"candidate":self.candidate,
            "review":self.review,"rule":crate::engine::RULE_VERSION,"policy":self.policy,"limits":self.limits,"attempt":self.attempt,"budget":self.budget,"spent":self.spent,
            "percent":self.canary_percent,"window":self.window_seconds,"snapshot":self.snapshot}));
        if self.generator.is_some() {
            data["generator"] = json!(self.generator);
        }
        if self.trust.is_some() {
            data["trust"] = json!(self.trust);
        }
        digest(&data)
    }

    fn start(&mut self, ledger: &Ledger) -> Result<()> {
        self.pending.retain(|_, s| s["version"] == self.baseline);
        self.queue_order.retain(|k, _| self.pending.contains_key(k));
        if self.pending.is_empty() {
            self.reason = "waiting for new evidence".into();
            return Ok(());
        }
        let Some(rule) = self.select_rule(ledger)?.cloned() else {
            if self.generator.is_some() {
                return self.generate(ledger);
            }
            self.set(
                AwaitingRules,
                "waiting for an untried rule matching pending feedback",
            );
            return Ok(());
        };
        self.take_batch(Some(&rule.on));
        self.new_round();
        self.install(rule)
    }

    pub(super) fn new_round(&mut self) {
        self.monitor = Value::Null;
        self.rollback_deadline = 0;
        self.escalated = false;
        self.round += 1;
        self.snapshot.clear();
        self.review = Value::Null;
        self.approval = Value::Null;
        self.due = 0;
    }

    pub(super) fn install(&mut self, rule: project::Rule) -> Result<()> {
        let version = digest(&json!([
            self.tenant,
            self.project,
            self.profile,
            self.epoch,
            self.round,
            self.baseline,
            rule.patch
        ]))?;
        self.candidate = json!({"version":version,"parent":self.baseline,"patch":rule.patch,"family":rule.family,
            "target_failures":self.triggers,"goal":rule.goal,"prior_outcome":self.feedback,
            "falsifier":rule.falsifier});
        self.versions.insert(version, self.candidate.clone());
        self.set(Freeze, "freeze baseline and host evidence");
        Ok(())
    }

    pub(super) fn finish(&mut self, success: bool, reason: &str) {
        if let Some(family) = self.candidate["family"].as_str() {
            let h = self.outcomes.entry(family.to_owned()).or_default();
            if success {
                h.promoted += 1;
            } else {
                h.failed += 1;
            }
        }
        if success {
            self.stalled = 0;
            self.feedback = Value::Null
        } else {
            self.stalled += 1
        }
        if self.stalled >= self.max_stalled {
            self.set(Stopped, "consecutive non-improvement limit")
        } else if self.spent >= self.budget {
            self.set(Stopped, "budget exhausted")
        } else {
            self.set(Idle, reason)
        }
    }

    pub(super) fn tick(
        &mut self,
        ledger: &Ledger,
        now: u64,
        explicit_lookup: bool,
    ) -> Result<Value> {
        if self.phase == Observe && self.monitor_late(now) {
            self.job = None;
            self.rollback("canary monitoring heartbeat missing");
        }
        if self.escalated && self.job.is_some() && !explicit_lookup {
            return Ok(Value::Null);
        }
        // A missing read-only observation cannot hold a rollout open indefinitely.
        if self.phase == Observe && (self.paused || now >= self.due + self.limits.lookup_seconds) {
            self.job = None;
            self.rollback("canary paused or observation deadline expired");
        }
        if let Some(job) = &mut self.job {
            if now < job.check_at {
                return Ok(Value::Null);
            }
            job.probes += 1;
            job.check_at = now + self.limits.lookup_seconds;
            let lookup = json!({"action":"lookup","tenant":self.tenant,"profile":self.profile,
                "epoch":self.epoch,"job_id":job.request["job_id"],"simulated":self.simulated,
                "probe":job.probes,"original_action":job.request["action"]});
            return Ok(self.project_context(lookup));
        }
        if self.paused && !matches!(self.phase, Rollback | Observe) {
            return Ok(Value::Null);
        }
        if self.phase == Idle && !self.pending.is_empty() && self.spent >= self.budget {
            self.set(Stopped, "budget exhausted");
            return Ok(Value::Null);
        }
        if self.phase == Idle && !self.pending.is_empty() {
            self.start(ledger)?
        }
        if self.phase == Observe && now < self.due {
            return Ok(Value::Null);
        }
        let action = match self.phase {
            Propose => "propose",
            Freeze => "freeze",
            Replay => "replay",
            Shadow => "shadow",
            Canary => "canary",
            Observe => "observed",
            Rollback => "rollback",
            Promote => "promote",
            _ => return Ok(Value::Null),
        };
        if matches!(self.phase, Canary | Promote)
            && (self.approval["decision"] != "approve"
                || self.approval["rule_version"] != crate::engine::RULE_VERSION
                || self.approval["profile_sha256"] != self.profile_spec()?.fingerprint
                || (self.phase == Canary && self.approval["binding"] != self.binding()?))
        {
            return Err("production approval required".into());
        }
        let cost = u64::from(matches!(self.phase, Propose | Replay | Shadow));
        if self.budget - self.spent < cost || (self.phase == Freeze && self.budget == self.spent) {
            self.set(Stopped, "budget exhausted");
            return Ok(Value::Null);
        }
        let mut reservation = None;
        if cost > 0 {
            if let Some(q) = self.limits.quota {
                let Some(total) = self
                    .usage
                    .add(q.per_job)
                    .filter(|&total| q.total.covers(total))
                else {
                    self.set(Stopped, "resource quota exhausted");
                    return Ok(Value::Null);
                };
                self.usage = total;
                reservation = Some(q.per_job);
            }
            if self.phase == Shadow {
                self.attempt += 1;
            }
        }
        self.spent += cost;
        self.sequence += 1;
        let key = digest(&json!([
            self.tenant,
            self.project.as_ref(),
            self.profile,
            self.epoch,
            self.round,
            self.sequence,
            action
        ]))?;
        let request = json!({"schema":"perfit-rsi-job/v1","job_id":key,"tenant":self.tenant,
            "profile":self.profile,"epoch":self.epoch,"round":self.round,"simulated":self.simulated,
            "action":action,"candidate":self.candidate,"baseline":self.baseline,"snapshot":self.snapshot,
            "canary_percent":self.canary_percent,"window_seconds":self.window_seconds,
            "observe_after":self.due,"resource_cap":reservation,"monitor_seconds":self.limits.monitor_seconds,"approval":self.approval,"reserved_units":cost,"issued_at":now});
        let mut request = self.project_context(request);
        if self.phase == Propose {
            request["generator"] = json!(self.generator);
            request["failures"] = json!(self.triggers);
            request["prior_outcome"] = self.feedback.clone();
            request["patch_keys"] = json!(self.limits.patch_keys);
            request["policy"] = json!(self.policy);
        }
        self.job = Some(Job {
            request: request.clone(),
            check_at: now + self.limits.lookup_seconds,
            probes: 0,
        });
        self.reason = format!("waiting for {action} receipt");
        Ok(request)
    }
}

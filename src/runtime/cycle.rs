use super::*;

impl State {
    fn signal(&mut self, ledger: &Ledger, signal: &Value) -> Result<()> {
        let event = id(signal, "event_id")?;
        let case = id(signal, "case_id")?;
        let evidence = id(signal, "evidence_id")?;
        let kind = id(signal, "kind")?;
        let version = id(signal, "version")?;
        if !matches!(kind, "failure" | "regression" | "cost") {
            return Err("invalid signal kind".into());
        }
        if !ledger.claim("event", event, &Value::Null)? {
            return Ok(());
        }
        if !ledger.claim("signal_evidence", evidence, &json!([case, version, kind]))? {
            return Ok(());
        }
        if version != self.baseline {
            return Ok(());
        }
        self.pending
            .insert(digest(&json!([case, kind, version]))?, signal.clone());
        if self.phase == Idle {
            self.reason = "fresh failures available".into()
        }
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
            || manifest["active"] != "A"
            || manifest["legacy_scan"] != false
            || manifest["legacy_dispatch"] != false
            || manifest["legacy_promotion"] != false
            || manifest["unsettled_jobs"] != 0
            || manifest["simulated"] != self.simulated
            || number(manifest, "observed_events")? == 0
        {
            return Err("require A, parallel observation, all legacy writers fenced and outstanding jobs reconciled".into());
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
        if !self.versions.contains_key("A") {
            return Err("missing A mapping".into());
        }
        for event in manifest["nox_ids"].as_array().ok_or("missing NOX ledger")? {
            let event = event
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("invalid NOX id")?;
            ledger.claim("event", event, &Value::Null)?;
            self.pending.retain(|_, s| s["event_id"] != event);
        }
        for item in manifest["inflight"]
            .as_array()
            .ok_or("missing in-flight roster")?
        {
            let old = id(item, "round_id")?;
            if item["parent"] != "A"
                || item["settled"] != true
                || !ledger.claim("legacy_round", old, item)?
            {
                return Err("invalid, duplicate or unsettled in-flight round".into());
            }
            self.signal(ledger, &item["signal"])?;
        }
        self.confirmed = json!({"active":"A","canary":null,"epoch":self.epoch});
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
            "signal" => self.signal(ledger, &doc["signal"])?,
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
                if actor == self.owner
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
                        Idle | Replay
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
        digest(
            &json!({"purpose":"production-release/v1","tenant":self.tenant,"profile":self.profile,
            "epoch":self.epoch,"simulated":self.simulated,"round":self.round,"candidate":self.candidate,
            "review":self.review,"rule":crate::engine::RULE_VERSION,"budget":self.budget,"spent":self.spent,
            "percent":self.canary_percent,"window":self.window_seconds,"snapshot":self.snapshot}),
        )
    }

    fn start(&mut self) -> Result<()> {
        self.triggers = std::mem::take(&mut self.pending)
            .into_values()
            .filter(|s| s["version"] == self.baseline)
            .collect();
        if self.triggers.is_empty() {
            return Ok(());
        }
        self.round += 1;
        let cost = self.triggers.iter().any(|s| s["kind"] == "cost");
        let tried_conservative = self.versions.values().any(|v| {
            v["patch"]["guard"] == "no_new_sources" || v["patch"]["max_recovery_attempts"] == 1
        });
        let cautious = !tried_conservative && (cost || self.round > 1);
        let (patch, goal) = match self.profile.as_str() {
            "bi-handoff/v1" => (
                json!({"guard":if cautious {"no_new_sources"} else {"repeated_without_new_sources"},
                    "only_action":"Test with a customer","require_open_question":true}),
                "Improve correct handoffs without increasing missed research",
            ),
            "ctoloop-repair/v1" => (
                json!({"max_recovery_attempts":if cautious {1} else {2},"require_new_evidence":true}),
                "Increase accepted repairs without more attempts or elapsed time",
            ),
            _ => return Err("no generator for profile".into()),
        };
        let version = digest(&json!([
            self.tenant,
            self.profile,
            self.epoch,
            self.round,
            self.baseline,
            patch
        ]))?;
        self.candidate = json!({"version":version,"parent":self.baseline,"patch":patch,
            "target_failures":self.triggers,"goal":goal,"prior_outcome":self.feedback,
            "falsifier":"relative gain below 5%, protected or cost gate failure, contract or policy veto"});
        self.snapshot.clear();
        self.review = Value::Null;
        self.approval = Value::Null;
        self.due = 0;
        if self.versions.values().any(|v| v["patch"] == patch) {
            self.set(Stopped, "bounded candidate rules exhausted");
            return Ok(());
        }
        self.versions.insert(version, self.candidate.clone());
        self.set(Freeze, "freeze baseline and host evidence");
        Ok(())
    }

    pub(super) fn finish(&mut self, success: bool, reason: &str) {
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

    pub(super) fn tick(&mut self, now: u64) -> Result<Value> {
        // A missing read-only observation cannot hold a rollout open indefinitely.
        if self.phase == Observe && (self.paused || now >= self.due + 30) {
            self.job = None;
            self.rollback("canary paused or observation deadline expired");
        }
        if let Some(job) = &mut self.job {
            if now < job.check_at {
                return Ok(Value::Null);
            }
            job.probes += 1;
            job.check_at = now + 30;
            return Ok(
                json!({"action":"lookup","tenant":self.tenant,"profile":self.profile,
                "epoch":self.epoch,"job_id":job.request["job_id"],"simulated":self.simulated,
                "probe":job.probes,"original_action":job.request["action"]}),
            );
        }
        if self.paused && !matches!(self.phase, Rollback | Observe) {
            return Ok(Value::Null);
        }
        if self.phase == Idle && !self.pending.is_empty() {
            self.start()?
        }
        if self.phase == Observe && now < self.due {
            return Ok(Value::Null);
        }
        let action = match self.phase {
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
                || self.approval["profile_sha256"]
                    != crate::protocol::profile(&self.profile, None)?.fingerprint
                || (self.phase == Canary && self.approval["binding"] != self.binding()?))
        {
            return Err("production approval required".into());
        }
        let cost = u64::from(matches!(self.phase, Replay | Shadow));
        if self.budget - self.spent < cost || (self.phase == Freeze && self.budget == self.spent) {
            self.set(Stopped, "budget exhausted");
            return Ok(Value::Null);
        }
        self.spent += cost;
        self.sequence += 1;
        let key = digest(&json!([
            self.tenant,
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
            "observe_after":self.due,"approval":self.approval,"reserved_units":cost,"issued_at":now});
        self.job = Some(Job {
            request: request.clone(),
            check_at: now + 30,
            probes: 0,
        });
        self.reason = format!("waiting for {action} receipt");
        Ok(request)
    }
}

use super::*;

impl State {
    pub(super) fn experiment(&self, pairs: &[Value], action: &str) -> Value {
        json!({"schema":"perfit-rsi/v1","scope":self.tenant,"profile":self.profile,
            "baseline_version":self.baseline,"candidate_version":self.candidate["version"],
            "pairs":pairs,"evidence_kind":action})
    }

    pub(super) fn claim_panel(&self, ledger: &Ledger, pairs: &[Value], action: &str) -> Result<()> {
        for pair in pairs {
            if pair["snapshot_id"] != self.snapshot {
                return Err("case outside frozen snapshot".into());
            }
            for arm in ["baseline", "candidate"] {
                let key = id(&pair[arm], "evidence_id")?;
                if !ledger.claim("evidence", key, &json!([self.round, action]))? {
                    return Err("evidence already consumed".into());
                }
            }
            if action != "replay" || pair.get("execution_id").is_some() {
                let key = id(pair, "execution_id")?;
                if !ledger.claim("execution", key, &json!([self.round, action]))? {
                    return Err("execution already counted".into());
                }
            }
        }
        Ok(())
    }

    fn evidence(&mut self, ledger: &Ledger, reply: &Value, action: &str) -> Result<()> {
        if id(reply, "kind")? != action || reply["snapshot"] != self.snapshot {
            return Err("evidence kind or snapshot mismatch".into());
        }
        let pairs = reply["pairs"].as_array().ok_or("missing paired results")?;
        let prior = if action == "observed" {
            self.monitor["count"].as_u64().unwrap_or_default() as usize
        } else {
            0
        };
        self.claim_panel(ledger, &pairs[prior..], action)?;
        let experiment = self.experiment(pairs, action);
        let phase = self.phase;
        let attempt = if phase == Replay {
            None
        } else {
            Some(self.attempt.max(1))
        };
        let result = crate::review_gate_with_policy(
            &experiment,
            self.manifest.as_ref(),
            &self.policy,
            attempt,
        );
        self.review = match result {
            Ok((_, report)) => report,
            Err(error) => {
                self.review = json!({"fault":error,"kind":action});
                if phase == Observe {
                    self.rollback("online evaluator failure")
                } else {
                    self.retry_phase = Some(phase);
                    self.set(
                        EvaluatorFault,
                        "repair evaluator input and supply new evidence",
                    );
                }
                return Ok(());
            }
        };
        let verdict = self.review["review"]["verdict"]
            .as_str()
            .ok_or("missing gate verdict")?;
        if phase == Observe {
            if verdict == "recommend_review" && !self.paused {
                self.set(Promote, "online gates passed within approved rollout");
            } else {
                self.rollback("online gate failed, incomplete, or paused")
            }
            return Ok(());
        }
        match verdict {
            "test_further" if phase == Replay => self.set(Shadow, "run a fresh shadow experiment"),
            "insufficient_evidence" => {
                self.retry_phase = Some(phase);
                self.set(
                    Evidence,
                    "supply a fresh complete panel meeting the sample and paired evidence gates",
                );
            }
            "reject" => self.finish(false, "candidate rejected by gate"),
            "recommend_review" if phase == Shadow => {
                self.approval = json!({"purpose":"production-release/v1","binding":self.binding()?,
                    "rule_version":crate::engine::RULE_VERSION,"input_sha256":self.review["review"]["input_sha256"],
                    "profile_sha256":self.review["review"]["profile_sha256"]});
                self.set(Approval, "independent production approval required");
            }
            _ => return Err("unexpected evaluator verdict".into()),
        }
        Ok(())
    }

    pub(super) fn rollback(&mut self, reason: &str) {
        self.feedback = json!({"version":self.candidate["version"],"reason":reason,
            "online_verdict":self.review["review"]["verdict"],
            "regressed_cases":self.review["review"]["paired"]["regressed_cases"],
            "offline_binding":self.approval["binding"]});
        let loss = &self.review["review"]["slices"]["case_loss"];
        if loss["breach"] == true {
            self.feedback["case_loss"] = loss.clone();
        }
        let level = &self.review["review"]["slices"]["milestone"];
        if level["breach"] == true {
            self.feedback["milestone"] = level.clone();
        }
        self.set(Rollback, "awaiting confirmed restoration of baseline");
    }

    fn version_receipt(&mut self, reply: &Value, now: u64) -> Result<()> {
        let active = id(reply, "active")?;
        let canary = reply.get("canary").ok_or("missing canary readback")?;
        let cleared = canary.is_null() && reply["canary_percent"] == 0;
        let restored = active == self.baseline && cleared;
        let applied = active == self.baseline
            && *canary == self.candidate["version"]
            && reply["canary_percent"] == self.canary_percent;
        self.confirmed = json!({"active":active,"canary":canary,"at":now,"epoch":self.epoch,
            "canary_percent":reply["canary_percent"]});
        match self.phase {
            Canary if applied => {
                self.due = now + self.window_seconds;
                if self.paused {
                    self.rollback("paused during canary activation")
                } else {
                    self.set(Observe, "waiting for full observation window")
                }
            }
            Promote if *active == self.candidate["version"] && cleared => {
                self.baseline = active.into();
                self.finish(true, "new baseline confirmed");
            }
            Rollback if restored => {
                let signal = json!({"case_id":self.triggers[0]["case_id"],"kind":"regression",
                    "version":self.baseline,"evidence_id":reply["job_id"],"event_id":reply["job_id"],
                    "source":"confirmed_rollback","outcome":self.feedback});
                self.escalated = false;
                self.rollback_deadline = 0;
                // The reserved recovery slot cannot block a verified rollback.
                let key = digest(&signal)?;
                if matches!(self.generator, Some(generator::Generator::Learn { .. })) {
                    for trigger in &self.triggers {
                        if trigger.get("features").is_none() {
                            continue;
                        }
                        let k = digest(&json!([
                            trigger["case_id"],
                            trigger["kind"],
                            trigger["version"]
                        ]))?;
                        if !self.pending.contains_key(&k)
                            && self.pending.len() < self.limits.max_pending
                        {
                            self.arrival += 1;
                            self.queue_order.insert(k.clone(), self.arrival);
                            self.pending.insert(k, trigger.clone());
                        }
                    }
                }
                self.arrival += 1;
                self.queue_order.insert(key.clone(), self.arrival);
                self.pending.insert(key, signal);
                self.finish(false, "rollback confirmed; online outcome queued");
            }
            Rollback => return Err("baseline restoration unconfirmed".into()),
            _ => self.rollback("rollout readback differs from approved version"),
        }
        Ok(())
    }

    pub(super) fn receive(&mut self, ledger: &Ledger, doc: &Value, now: u64) -> Result<()> {
        let reply = &doc["receipt"];
        let job_id = id(reply, "job_id")?;
        if !ledger.claim("receipt", job_id, reply)? {
            return Ok(());
        }
        let job = self.job.take().ok_or("no pending job")?;
        let request = &job.request;
        for key in [
            "tenant",
            "project",
            "profile",
            "epoch",
            "job_id",
            "action",
            "simulated",
            "round",
        ] {
            if reply[key] != request[key] {
                return Err(format!("receipt mismatch: {key}"));
            }
        }
        if reply["version"] != self.candidate["version"]
            || reply["units"] != request["reserved_units"]
        {
            return Err("candidate or charge mismatch".into());
        }
        if !request["resource_cap"].is_null() {
            let cap: limits::Usage = serde_json::from_value(request["resource_cap"].clone())
                .map_err(|e| e.to_string())?;
            let used: limits::Usage =
                serde_json::from_value(reply["usage"].clone()).map_err(|e| e.to_string())?;
            if !cap.covers(used)
                || used.cases
                    != if self.phase == Propose {
                        0
                    } else {
                        reply["pairs"].as_array().ok_or("missing pairs")?.len() as u64
                    }
            {
                return Err("resource cap exceeded or case count mismatch".into());
            }
            self.usage.cases -= cap.cases - used.cases;
            self.usage.tokens -= cap.tokens - used.tokens;
            self.usage.micros -= cap.micros - used.micros;
        }
        match self.phase {
            Propose => {
                if reply["parent"] != self.baseline || reply.get("version") != Some(&Value::Null) {
                    return Err("stale proposal parent".into());
                }
                self.install_generated(ledger, &reply["rule"])?;
            }
            Freeze => {
                if reply["active"] != self.baseline || reply.get("canary") != Some(&Value::Null) {
                    return Err("host baseline drift".into());
                }
                self.confirmed =
                    json!({"active":self.baseline,"canary":null,"at":now,"epoch":self.epoch});
                self.snapshot = id(reply, "snapshot")?.into();
                if !ledger.claim("snapshot", &self.snapshot, &json!(self.round))? {
                    return Err("snapshot already frozen".into());
                }
                let phase = self.retry_phase.take().unwrap_or(Replay);
                self.set(phase, "snapshot frozen");
            }
            Replay | Shadow => self.evidence(ledger, reply, id(request, "action")?)?,
            Observe => {
                if reply["active"] != self.baseline
                    || reply["canary"] != self.candidate["version"]
                    || reply["canary_percent"] != self.canary_percent
                    || number(reply, "window_end")? < self.due
                    || number(reply, "window_end")? > now
                    || number(reply, "window_start")? != self.due - self.window_seconds
                {
                    return Err("unverified canary or observation window".into());
                }
                if self.monitor_late(now)
                    || !self
                        .allocation_ok(reply, self.monitor["look"].as_u64().unwrap_or(0) + 1)
                        .unwrap_or(false)
                    || self
                        .check_prefix(reply["pairs"].as_array().ok_or("missing pairs")?)
                        .is_err()
                {
                    self.rollback("missing or inconsistent monitored observations");
                } else {
                    self.evidence(ledger, reply, "observed")?;
                }
            }
            Canary | Rollback | Promote => self.version_receipt(reply, now)?,
            _ => return Err("receipt unexpected in current phase".into()),
        }
        Ok(())
    }
}

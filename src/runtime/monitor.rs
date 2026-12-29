//! Early safety looks cannot approve a release. A look is a cumulative,
//! append-only panel of observations for this exact canary.
use super::*;

impl State {
    // Allocation totals cover all routed units, including unlabelled traffic.
    // This is an operational alarm. It cannot authenticate the host logs.
    pub(super) fn allocation_ok(&self, doc: &Value, look: u64) -> Result<bool> {
        if !self.limits.require_allocation {
            return Ok(true);
        }
        let a = &doc["allocation"];
        let assigned = number(a, "canary")?;
        let control = number(a, "control")?;
        let total = assigned
            .checked_add(control)
            .filter(|n| (1..=1_000_000_000).contains(n))
            .ok_or("invalid traffic totals")?;
        if assigned < self.monitor["allocation"]["canary"].as_u64().unwrap_or(0)
            || control < self.monitor["allocation"]["control"].as_u64().unwrap_or(0)
        {
            return Err("allocation counts decreased".into());
        }
        let delta = assigned as f64 / total as f64 - self.canary_percent as f64 / 100.;
        let alpha = 0.01 / (look as f64 * (look as f64 + 1.));
        Ok(2. * (-2. * total as f64 * delta * delta).exp() > alpha)
    }

    pub(super) fn monitor_late(&self, now: u64) -> bool {
        let interval = self.limits.monitor_seconds;
        if interval == 0 {
            return false;
        }
        let last = self.monitor["at"]
            .as_u64()
            .unwrap_or(self.due - self.window_seconds);
        last + interval < self.due && now > last + interval
    }

    pub(super) fn check_prefix(&self, pairs: &[Value]) -> Result<()> {
        let n = self.monitor["count"].as_u64().unwrap_or_default() as usize;
        if n > 0 && (n > pairs.len() || digest(&json!(&pairs[..n]))? != self.monitor["prefix"]) {
            return Err("canary panel removed or changed prior observations".into());
        }
        Ok(())
    }

    pub(super) fn monitor_panel(&mut self, ledger: &Ledger, doc: &Value, now: u64) -> Result<()> {
        let key = id(doc, "look_id")?;
        if !ledger.claim("canary_look", key, doc)? {
            return Ok(());
        }
        if self.phase != Observe
            || self.job.is_some()
            || now >= self.due
            || doc["epoch"] != self.epoch
            || doc["baseline"] != self.baseline
            || doc["version"] != self.candidate["version"]
            || doc["snapshot"] != self.snapshot
            || doc["canary_percent"] != self.canary_percent
            || doc["window_start"] != self.due - self.window_seconds
        {
            return Err("unverified canary look".into());
        }
        if self.monitor_late(now) {
            self.rollback("canary monitoring heartbeat missing");
            return Ok(());
        }
        let pairs = doc["pairs"].as_array().ok_or("expected cumulative pairs")?;
        self.check_prefix(pairs)?;
        let prior = self.monitor["count"].as_u64().unwrap_or_default() as usize;
        if pairs.len() <= prior {
            return Err("monitor requires new observations".into());
        }
        self.claim_panel(ledger, &pairs[prior..], "observed")?;
        let experiment = self.experiment(pairs, "observed");
        let mut policy = self.policy.clone();
        policy.min_pairs = 1;
        let mut protected = false;
        let review = crate::engine::evaluate_checked(
            &experiment,
            self.manifest.as_ref(),
            true,
            &policy,
            Some(&mut protected),
        )?;
        let counts = &review["score_diagnostics"]["counts"];
        let losses = number(counts, "regressed")? as usize;
        let wins = number(counts, "improved")? as usize;
        let look = self.monitor["look"].as_u64().unwrap_or(0) + 1;
        let alpha = 0.05 / (look as f64 * (look as f64 + 1.));
        let p = if policy.measurement.as_ref().is_some_and(|m| m.repeats > 0) {
            crate::measurement::bound(
                -review["score_diagnostics"]["absolute_gain"]
                    .as_f64()
                    .unwrap_or_default(),
                pairs.len() as u64,
            )
        } else {
            crate::interval::upper_tail(losses, losses + wins, 0.5)
        };
        let hard_veto = pairs.iter().any(|pair| {
            pair["candidate"]["contract_passed"] == false
                || pair["candidate"]["policy_violations"]
                    .as_u64()
                    .is_some_and(|v| v > 0)
        });
        let incomplete = review["decision"].is_null();
        let allocation_ok = self.allocation_ok(doc, look)?;
        let harm = !allocation_ok
            || hard_veto
            || incomplete
            || (pairs.len() >= self.limits.harm_min_pairs && (protected || p + 1e-18 <= alpha));
        self.monitor = json!({"look":look,"count":pairs.len(),"at":now,"prefix":digest(&doc["pairs"])?,
            "p_harm":p,"alpha":alpha,"protected_breach":protected,"hard_veto":hard_veto,"incomplete":incomplete,
            "counts":counts,"stop":harm,"allocation_ok":allocation_ok,
            "allocation":if self.limits.require_allocation{doc["allocation"].clone()}else{Value::Null}});
        if harm {
            self.review = json!({"review":review});
            self.rollback("early canary safety stop");
        }
        Ok(())
    }
}

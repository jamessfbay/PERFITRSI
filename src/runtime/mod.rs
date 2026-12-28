//! A single durable writer per tenant and strategy. Host effects happen after commit.
mod cycle;
mod limits;
mod monitor;
mod store;
pub use store::backup;
mod project;
mod worker;
pub use worker::Worker;
mod receipt;

use crate::protocol::{digest, identifier as id};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    env,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

type Result<T> = std::result::Result<T, String>;

fn db_error(e: rusqlite::Error) -> String {
    format!("database: {e}")
}

fn number(doc: &Value, key: &str) -> Result<u64> {
    doc[key]
        .as_u64()
        .ok_or_else(|| format!("{key}: expected nonnegative integer"))
}

fn token(secret: &str) -> Result<String> {
    if secret.len() < 24 {
        return Err("use a random credential of at least 24 bytes".to_string());
    }
    digest(&json!(secret))
}

#[derive(Serialize, Deserialize, PartialEq, Debug, Clone, Copy)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Observer,
    Idle,
    AwaitingRules,
    Freeze,
    Replay,
    Shadow,
    Evidence,
    EvaluatorFault,
    Approval,
    Canary,
    Observe,
    Promote,
    Rollback,
    Stopped,
}
use Phase::*;

#[derive(Serialize, Deserialize)]
struct Job {
    request: Value,
    check_at: u64,
    probes: u64,
}

#[derive(Serialize, Deserialize)]
struct State {
    #[serde(default)]
    outcomes: BTreeMap<String, project::Outcomes>,
    #[serde(default)]
    policy: crate::GatePolicy,
    #[serde(default)]
    attempt: u64,
    #[serde(default)]
    limits: limits::Limits,
    #[serde(default)]
    usage: limits::Usage,
    #[serde(default)]
    monitor: Value,
    #[serde(default)]
    rollback_deadline: u64,
    #[serde(default)]
    escalated: bool,
    #[serde(default)]
    last_time: u64,
    #[serde(default)]
    reviewer_id: String,
    #[serde(default)]
    arrival: u64,
    #[serde(default)]
    queue_order: BTreeMap<String, u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    project: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    manifest: Option<Value>,
    #[serde(default)]
    rules: Vec<project::Rule>,
    tenant: String,
    profile: String,
    owner: String,
    simulated: bool,
    epoch: String,
    phase: Phase,
    reason: String,
    paused: bool,
    round: u64,
    sequence: u64,
    budget: u64,
    spent: u64,
    stalled: u64,
    max_stalled: u64,
    window_seconds: u64,
    canary_percent: u64,
    due: u64,
    baseline: String,
    confirmed: Value,
    versions: BTreeMap<String, Value>,
    pending: BTreeMap<String, Value>,
    triggers: Vec<Value>,
    candidate: Value,
    snapshot: String,
    review: Value,
    approval: Value,
    feedback: Value,
    job: Option<Job>,
    retry_phase: Option<Phase>,
    handover: Value,
}

impl State {
    fn initial(doc: &Value) -> Result<Self> {
        let profile = id(doc, "profile")?.to_string();
        let project = doc
            .get("project")
            .map(|_| id(doc, "project").map(String::from))
            .transpose()?;
        let baseline = if project.is_some() {
            id(doc, "baseline")?
        } else {
            "A"
        };
        if project.is_none()
            && ["metrics", "rules", "baseline"]
                .iter()
                .any(|k| doc.get(k).is_some())
        {
            return Err("project required for custom registration".into());
        }
        let manifest = doc.get("metrics").map(|metrics|
            json!({"schema":"perfit-rsi-profiles/v1","profiles":{(profile.as_str()):metrics}}));
        crate::protocol::profile(&profile, manifest.as_ref())?;
        let rules = project::rules(&profile, doc.get("rules"))?;
        let window = number(doc, "window_seconds")?;
        let percent = number(doc, "canary_percent")?;
        let max_stalled = number(doc, "max_stalled")?;
        if !(1..=86400 * 30).contains(&window) || !(1..=25).contains(&percent) || max_stalled == 0 {
            return Err("expected window 1..2592000s, canary 1..25%, positive stall limit".into());
        }
        let reviewer_id = if doc.get("reviewer_id").is_some() {
            id(doc, "reviewer_id")?
        } else {
            "release-reviewer"
        };
        if reviewer_id == id(doc, "owner")? {
            return Err("reviewer must be independent".into());
        }
        let mut state = Self {
            outcomes: BTreeMap::new(),
            reviewer_id: reviewer_id.into(),
            policy: Default::default(),
            limits: Default::default(),
            usage: Default::default(),
            monitor: Value::Null,
            attempt: 0,
            rollback_deadline: 0,
            escalated: false,
            last_time: 0,
            arrival: 0,
            queue_order: BTreeMap::new(),
            rules,
            manifest,
            project: project.clone(),
            tenant: id(doc, "tenant")?.to_string(),
            profile,
            owner: id(doc, "owner")?.to_string(),
            simulated: doc["simulated"].as_bool().ok_or("declare simulated")?,
            epoch: String::new(),
            phase: Observer,
            reason: if project.is_some() {
                "awaiting host baseline confirmation"
            } else {
                "awaiting host fence and owner acceptance"
            }
            .into(),
            paused: false,
            round: 0,
            sequence: 0,
            budget: number(doc, "budget")?,
            spent: 0,
            stalled: 0,
            max_stalled,
            window_seconds: window,
            canary_percent: percent,
            due: 0,
            baseline: baseline.into(),
            confirmed: Value::Null,
            versions: BTreeMap::new(),
            pending: BTreeMap::new(),
            triggers: vec![],
            candidate: Value::Null,
            snapshot: String::new(),
            review: Value::Null,
            approval: Value::Null,
            feedback: Value::Null,
            job: None,
            retry_phase: None,
            handover: Value::Null,
        };
        state.configure(doc)?;
        Ok(state)
    }

    fn set(&mut self, phase: Phase, reason: &str) {
        self.phase = phase;
        self.reason = reason.into();
    }

    fn next(&self) -> &'static str {
        if self.escalated {
            return "operator_reconciliation";
        }
        if self.job.is_some() {
            return "receipt_or_lookup";
        }
        if self.paused && !matches!(self.phase, Rollback | Observe) {
            return "resume";
        }
        match self.phase {
            Observer if self.project.is_some() && self.handover.is_null() => "bind",
            Observer if self.handover.is_null() => "host_fence",
            Observer => "takeover",
            Idle if self.pending.is_empty() => "signal",
            AwaitingRules => "extend",
            Evidence => "fresh_evidence",
            EvaluatorFault => "repair_and_retry",
            Approval => "release_decision",
            Stopped => "stopped",
            _ => "tick",
        }
    }
}

// Claims, receipt identities, evidence and audit events commit with the transition.
struct Ledger<'a> {
    conn: &'a Connection,
    scope: String,
}
impl Ledger<'_> {
    fn claim(&self, kind: &str, key: &str, value: &Value) -> Result<bool> {
        let hash = digest(value)?;
        let inserted = self
            .conn
            .execute(
                "INSERT OR IGNORE INTO claims VALUES (?1,?2,?3,?4)",
                params![self.scope, kind, key, hash],
            )
            .map_err(db_error)?;
        if inserted == 0 {
            let prior: String = self
                .conn
                .query_row(
                    "SELECT hash FROM claims WHERE scope=?1 AND kind=?2 AND id=?3",
                    params![self.scope, kind, key],
                    |r| r.get(0),
                )
                .map_err(db_error)?;
            if prior != hash {
                return Err(format!("conflicting {kind} identity"));
            }
        }
        Ok(inserted == 1)
    }
}

/// Run one authenticated command. Polling clients execute only the returned dispatch.
pub fn command(path: &str, doc: &Value) -> Result<Value> {
    let get = |name: &str| env::var(name).map_err(|_| format!("missing {name}"));
    let auth = get("RSI_TOKEN")?;
    if doc["op"] == "rotate" {
        let new = if doc["revoke"] == true {
            None
        } else {
            Some(get("RSI_NEW_TOKEN")?)
        };
        return execute_inner(path, doc, &auth, None, None, new.as_deref());
    }
    if doc["op"] == "init" {
        return execute(
            path,
            doc,
            &auth,
            Some((&get("RSI_HOST_TOKEN")?, &get("RSI_REVIEW_TOKEN")?)),
        );
    }
    execute(path, doc, &auth, None)
}

/// Embedded API. Supply the acting credential directly. For init, also supply
/// (host, reviewer) to register the other roles. Credentials never enter audit JSON.
pub fn execute(
    path: &str,
    doc: &Value,
    credential: &str,
    register: Option<(&str, &str)>,
) -> Result<Value> {
    execute_inner(path, doc, credential, register, None, None)
}

fn execute_inner(
    path: &str,
    doc: &Value,
    credential: &str,
    register: Option<(&str, &str)>,
    lease: Option<&worker::Lease>,
    replacement: Option<&str>,
) -> Result<Value> {
    let op = id(doc, "op")?;
    let tenant = id(doc, "tenant")?;
    let profile = id(doc, "profile")?;
    let scope = if doc.get("project").is_some() {
        digest(&json!([tenant, id(doc, "project")?, profile]))?
    } else {
        digest(&json!([tenant, profile]))?
    };
    let auth = token(credential)?;
    let mut db = store::open(path, op == "init")?;
    let readonly = matches!(op, "audit" | "status" | "health" | "version");
    let tx = db
        .transaction_with_behavior(if readonly {
            TransactionBehavior::Deferred
        } else {
            TransactionBehavior::Immediate
        })
        .map_err(db_error)?;
    let ledger = Ledger { conn: &tx, scope };
    if op == "init" {
        let initial = State::initial(doc)?;
        let (host, reviewer) = register.ok_or("missing host and reviewer credentials")?;
        let host = token(host)?;
        let reviewer = token(reviewer)?;
        if auth == host || auth == reviewer || host == reviewer {
            return Err("distinct role credentials required".into());
        }
        tx.execute(
            "INSERT INTO scopes VALUES (?1,?2,?3,?4,?5)",
            params![
                ledger.scope,
                store::salted(&auth)?,
                store::salted(&host)?,
                store::salted(&reviewer)?,
                json!(initial).to_string()
            ],
        )
        .map_err(db_error)?;
    }
    let (owner, host, reviewer, raw): (String, String, String, String) = tx
        .query_row(
            "SELECT owner,host,reviewer,state FROM scopes WHERE scope=?",
            [&ledger.scope],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
        )
        .optional()
        .map_err(db_error)?
        .ok_or("unknown scope or credential")?;
    let roles = [("owner", &owner), ("host", &host), ("reviewer", &reviewer)];
    let mut acting = None;
    for (name, hash) in roles {
        if store::matches(hash, &auth)? {
            acting = Some(name);
        }
    }
    let role = acting.ok_or("unknown scope or credential")?;
    let allowed = match op {
        "status" | "audit" | "health" | "version" => true,
        "monitor" | "bind" | "fence" | "signal" | "tick" | "receipt" | "lookup" | "absent" => {
            role == "host"
        }
        "approve" | "deny" => role == "reviewer",
        _ => role == "owner",
    };
    if !allowed {
        return Err("role cannot perform operation".into());
    }
    let mut state: State =
        serde_json::from_str(&raw).map_err(|e| format!("database: invalid state: {e}"))?;
    // Databases created by 0.10 stored the built-in profile only.
    if state.rules.is_empty() && state.project.is_none() {
        state.rules = project::rules(&state.profile, None)?;
    }
    let wall = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|e| e.to_string())?
        .as_secs();
    let now = wall.max(state.last_time);
    let expires: Option<u64> = tx
        .query_row(
            "SELECT expires FROM credential_expiry WHERE scope=? AND role=?",
            params![ledger.scope, role],
            |r| r.get(0),
        )
        .optional()
        .map_err(db_error)?;
    if expires.is_some_and(|end| now >= end) {
        return Err("credential expired or revoked".into());
    }
    let before = json!(state);
    if state.reviewer_id.is_empty() {
        state.reviewer_id = "release-reviewer".into();
    }
    let generation = ledger.fence_worker(op, lease, now)?;
    let mut out = json!({"dispatch":null});
    if !readonly {
        for (name, stored) in roles {
            if !stored.contains(':') {
                tx.execute(
                    &format!("UPDATE scopes SET {name}=? WHERE scope=?"),
                    params![store::salted(stored)?, ledger.scope],
                )
                .map_err(db_error)?;
            }
        }
        if wall < state.last_time && state.phase == Observe {
            state.job = None;
            state.rollback("clock moved backwards during canary");
        }
        if state.phase == Rollback && state.rollback_deadline != 0 && now >= state.rollback_deadline
        {
            state.escalated = true;
            state.reason = "rollback overdue, operator must reconcile actual host binding".into();
        }
    }
    match op {
        "init" | "status" => (),
        "prune_audit" => {
            let through = number(doc, "through")?;
            let deleted=tx.execute("DELETE FROM audit WHERE scope=?1 AND seq<=?2 AND seq<(SELECT max(seq) FROM audit WHERE scope=?1)",params![ledger.scope,through]).map_err(db_error)?;
            out["deleted"] = json!(deleted);
        }
        "rotate" => {
            let target = id(doc, "role")?;
            if !matches!(target, "owner" | "host" | "reviewer") {
                return Err("invalid credential role".into());
            }
            let revoke = doc["revoke"] == true;
            if target == "owner" && (revoke || doc.get("expires_at").is_some()) {
                return Err("owner requires a persistent replacement".into());
            }
            let hash = if revoke {
                store::random_id()?
            } else {
                token(replacement.ok_or("supply RSI_NEW_TOKEN")?)?
            };
            for (_, stored) in roles {
                if store::matches(stored, &hash)? {
                    return Err("require fresh distinct credential".into());
                }
            }
            if target == "reviewer" && !revoke {
                let reviewer = id(doc, "reviewer_id")?;
                if reviewer == state.owner {
                    return Err("independent reviewer required".into());
                }
                state.reviewer_id = reviewer.into();
            }
            tx.execute(
                &format!("UPDATE scopes SET {target}=? WHERE scope=?"),
                params![store::salted(&hash)?, ledger.scope],
            )
            .map_err(db_error)?;
            tx.execute(
                "DELETE FROM credential_expiry WHERE scope=? AND role=?",
                params![ledger.scope, target],
            )
            .map_err(db_error)?;
            if doc.get("expires_at").is_some() {
                let end = number(doc, "expires_at")?;
                if end <= now {
                    return Err("expiry must be in the future".into());
                }
                tx.execute(
                    "INSERT INTO credential_expiry VALUES(?,?,?)",
                    params![ledger.scope, target, end],
                )
                .map_err(db_error)?;
            }
            if target == "host" {
                tx.execute("UPDATE leases SET expires=0 WHERE scope=?", [&ledger.scope])
                    .map_err(db_error)?;
            }
        }
        "health" => {
            store::integrity(&tx)?;
            out["health"] = json!({"schema_version":store::SCHEMA,"sqlite":"ok","pending":state.pending.len(),
                "rollback_overdue":state.escalated || (state.phase==Rollback && state.rollback_deadline!=0 && now>=state.rollback_deadline),
                "clock_regression":wall<state.last_time,"spent":state.spent,"attempt":state.attempt,
                "probes":state.job.as_ref().map(|j|j.probes).unwrap_or_default()});
        }
        "version" => {
            let raw: String = tx
                .query_row(
                    "SELECT body FROM versions WHERE scope=? AND id=?",
                    params![ledger.scope, id(doc, "version")?],
                    |r| r.get(0),
                )
                .optional()
                .map_err(db_error)?
                .ok_or("unknown version")?;
            out["version"] =
                serde_json::from_str(&raw).map_err(|_| "database: invalid artifact")?;
        }
        "audit" => ledger.audit(doc, &mut out)?,
        "tick" | "lookup" => {
            if op == "lookup" {
                if let Some(job) = &mut state.job {
                    job.check_at = 0;
                } else if lease.is_none() {
                    return Err("no pending job".into());
                }
            }
            out["dispatch"] = state.tick(&ledger, now, op == "lookup" && lease.is_none())?;
        }
        "absent" => {
            let job = state.job.as_mut().ok_or("no pending job")?;
            if job.probes == 0
                || doc["probe"] != job.probes
                || doc["job_id"] != job.request["job_id"]
            {
                return Err("missing matching host absence check".into());
            }
            if state.paused && !matches!(state.phase, Rollback | Observe) {
                return Err("paused".into());
            }
            job.probes = 0;
            job.check_at = now + state.limits.lookup_seconds;
            out["dispatch"] = job.request.clone();
        }
        "receipt" => state.receive(&ledger, doc, now)?,
        "monitor" => state.monitor_panel(&ledger, doc, now)?,
        "configure" => state.configure(doc)?,
        _ => state.control(&ledger, doc, op, now)?,
    }
    if let Some(generation) = generation {
        if out["dispatch"].is_null() {
            tx.execute("UPDATE leases SET expires=0 WHERE scope=?", [&ledger.scope])
                .map_err(db_error)?;
        } else {
            out["dispatch"]["worker_fence"] = json!(generation);
        }
    }
    if state.phase == Rollback && state.rollback_deadline == 0 {
        state.rollback_deadline = now + state.limits.rollback_seconds;
    }
    if !readonly
        && (matches!(op, "init" | "rotate" | "configure" | "prune_audit") || before != json!(state))
    {
        state.last_time = now;
        ledger.archive_versions(&mut state)?;
        let record = json!({"at":now,"round":state.round,"role":role,"op":op,"command_sha256":digest(doc)?,
            "phase":state.phase,"version":state.candidate["version"],"binding":state.approval["binding"],
            "reviewer":state.approval["reviewer"],"decision":state.approval["decision"],
            "verdict":state.review["review"]["verdict"],"spent":state.spent,"usage":state.usage,
            "action":out["dispatch"]["action"],"worker_fence":generation,"escalated":state.escalated});
        tx.execute(
            "INSERT INTO audit(scope,body) VALUES (?,?)",
            params![ledger.scope, record.to_string()],
        )
        .map_err(db_error)?;
        tx.execute(
            "UPDATE scopes SET state=? WHERE scope=?",
            params![
                serde_json::to_string(&state).map_err(|e| e.to_string())?,
                ledger.scope
            ],
        )
        .map_err(db_error)?;
    }
    out["next"] = json!(state.next());
    out["state"] = json!(state);
    tx.commit().map_err(db_error)?;
    Ok(out)
}

//! A single durable writer per tenant and strategy. Host effects happen after commit.
#[macro_use]
mod database;
use database::Database;
mod cycle;
mod limits;
mod monitor;
mod store;
pub use store::backup;
mod project;
mod worker;
pub use worker::Worker;
mod generator;
mod receipt;
mod trust;

use crate::protocol::{digest, identifier as id};
use rusqlite::{Connection, TransactionBehavior};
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
    Propose,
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    generator: Option<generator::Generator>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    trust: Option<trust::Trust>,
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
        let generator = generator::Generator::parse(doc)?;
        let rules = if generator.is_some() && doc.get("rules").is_none() {
            vec![]
        } else {
            project::rules(&profile, doc.get("rules"))?
        };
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
            generator,
            trust: trust::Trust::parse(doc)?,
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
            AwaitingRules if self.generator.is_some() => "signal",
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
    conn: &'a Database,
    scope: String,
}
impl Ledger<'_> {
    fn claim(&self, kind: &str, key: &str, value: &Value) -> Result<bool> {
        let hash = digest(value)?;
        let inserted = write_sql!(
            self.conn,
            "INSERT INTO claims VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
            self.scope,
            kind,
            key,
            hash
        );
        if inserted == 0 {
            let (prior,)=read_sql!(self.conn,"SELECT hash FROM claims WHERE scope=$1 AND kind=$2 AND id=$3",[self.scope,kind,key],[0:String]).pop().ok_or("database: missing claim")?;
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
        return execute_inner(path, doc, &auth, None, None, new.as_deref(), None);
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
    execute_inner(path, doc, credential, register, None, None, None)
}

fn execute_inner(
    path: &str,
    doc: &Value,
    credential: &str,
    register: Option<(&str, &str)>,
    lease: Option<&worker::Lease>,
    replacement: Option<&str>,
    cached: Option<&Database>,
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
    let readonly = matches!(op, "audit" | "status" | "health" | "version");
    let owned;
    let tx = match cached {
        Some(db) => {
            db.begin_local(readonly)?;
            db
        }
        None => {
            owned = Database::begin(path, op == "init", readonly, &scope)?;
            &owned
        }
    };
    let ledger = Ledger { conn: tx, scope };
    if op == "init" {
        let initial = State::initial(doc)?;
        let (host, reviewer) = register.ok_or("missing host and reviewer credentials")?;
        let host = token(host)?;
        let reviewer = token(reviewer)?;
        if auth == host || auth == reviewer || host == reviewer {
            return Err("distinct role credentials required".into());
        }
        write_sql!(
            tx,
            "INSERT INTO scopes VALUES ($1,$2,$3,$4,$5)",
            ledger.scope,
            store::salted(&auth)?,
            store::salted(&host)?,
            store::salted(&reviewer)?,
            json!(initial).to_string()
        );
    }
    let (owner,host,reviewer,raw)=read_sql!(tx,"SELECT owner,host,reviewer,state FROM scopes WHERE scope=$1",[ledger.scope],[0:String,1:String,2:String,3:String]).pop().ok_or("unknown scope or credential")?;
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
        "monitor" | "bind" | "fence" | "signal" | "signals" | "tick" | "receipt" | "lookup"
        | "absent" => role == "host",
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
    let wall = tx.wall()?;
    let now = wall.max(state.last_time);
    let expires=read_sql!(tx,"SELECT expires FROM credential_expiry WHERE scope=$1 AND role=$2",[ledger.scope,role],[0:i64]).pop().map(|(n,)|n as u64);
    if expires.is_some_and(|end| now >= end) {
        return Err("credential expired or revoked".into());
    }
    let provenance = match (&state.trust, op) {
        (Some(t), "receipt" | "monitor") => t.verify(&ledger, doc)?,
        _ => Value::Null,
    };
    let before = json!(state);
    if state.reviewer_id.is_empty() {
        state.reviewer_id = "release-reviewer".into();
    }
    let generation = ledger.fence_worker(op, lease, now)?;
    let mut out = json!({"dispatch":null});
    if !readonly {
        for (name, stored) in roles {
            if !stored.contains(':') {
                write_sql!(
                    tx,
                    &format!("UPDATE scopes SET {name}=$1 WHERE scope=$2"),
                    store::salted(stored)?,
                    ledger.scope
                );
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
            let deleted=write_sql!(tx,"DELETE FROM audit WHERE scope=$1 AND seq<=$2 AND seq<(SELECT max(seq) FROM audit WHERE scope=$1)",ledger.scope,i64::try_from(through).map_err(|_|"cursor out of range")?);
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
            write_sql!(
                tx,
                &format!("UPDATE scopes SET {target}=$1 WHERE scope=$2"),
                store::salted(&hash)?,
                ledger.scope
            );
            write_sql!(
                tx,
                "DELETE FROM credential_expiry WHERE scope=$1 AND role=$2",
                ledger.scope,
                target
            );
            if doc.get("expires_at").is_some() {
                let end = number(doc, "expires_at")?;
                if end <= now {
                    return Err("expiry must be in the future".into());
                }
                write_sql!(
                    tx,
                    "INSERT INTO credential_expiry VALUES($1,$2,$3)",
                    ledger.scope,
                    target,
                    i64::try_from(end).map_err(|_| "expiry out of range")?
                );
            }
            if target == "host" {
                write_sql!(
                    tx,
                    "UPDATE leases SET expires=0 WHERE scope=$1",
                    ledger.scope
                );
            }
        }
        "health" => {
            let storage = tx.health()?;
            out["health"] = json!({"schema_version":store::SCHEMA,"pending":state.pending.len(),
                "rollback_overdue":state.escalated || (state.phase==Rollback && state.rollback_deadline!=0 && now>=state.rollback_deadline),
                "clock_regression":wall<state.last_time,"spent":state.spent,"attempt":state.attempt,
                "probes":state.job.as_ref().map(|j|j.probes).unwrap_or_default()});
            out["health"]
                .as_object_mut()
                .unwrap()
                .extend(storage.as_object().unwrap().clone());
        }
        "version" => {
            let (raw,)=read_sql!(tx,"SELECT body FROM versions WHERE scope=$1 AND id=$2",[ledger.scope,id(doc,"version")?],[0:String]).pop().ok_or("unknown version")?;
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
        "signals" => {
            let signals = doc["signals"]
                .as_array()
                .filter(|a| (1..=256).contains(&a.len()))
                .ok_or("expected 1..256 signals")?;
            let mut accepted = 0;
            for event in signals {
                for key in ["tenant", "project", "profile"] {
                    if event.get(key).is_some_and(|v| v != &doc[key]) {
                        return Err("mixed signal scopes".into());
                    }
                }
                accepted += usize::from(state.signal(&ledger, event)?);
            }
            out["batch"] = json!({"accepted":accepted,"ignored":signals.len()-accepted});
        }
        "receipt" => state.receive(&ledger, doc, now)?,
        "monitor" => state.monitor_panel(&ledger, doc, now)?,
        "configure" => state.configure(doc)?,
        _ => state.control(&ledger, doc, op, now)?,
    }
    if let Some(generation) = generation {
        if out["dispatch"].is_null() {
            write_sql!(
                tx,
                "UPDATE leases SET expires=0 WHERE scope=$1",
                ledger.scope
            );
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
        let mut record = json!({"at":now,"round":state.round,"role":role,"op":op,"command_sha256":digest(doc)?,"provenance":provenance,
            "phase":state.phase,"version":state.candidate["version"],"binding":state.approval["binding"],
            "reviewer":state.approval["reviewer"],"decision":state.approval["decision"],
            "verdict":state.review["review"]["verdict"],"spent":state.spent,"usage":state.usage,
            "action":out["dispatch"]["action"],"worker_fence":generation,"escalated":state.escalated});
        if op == "signals" {
            record["batch"] = out["batch"].clone();
        }
        write_sql!(
            tx,
            "INSERT INTO audit(scope,body) VALUES ($1,$2)",
            ledger.scope,
            record.to_string()
        );
        write_sql!(
            tx,
            "UPDATE scopes SET state=$1 WHERE scope=$2",
            serde_json::to_string(&state).map_err(|e| e.to_string())?,
            ledger.scope
        );
    }
    out["next"] = json!(state.next());
    out["state"] = json!(state);
    tx.commit()?;
    Ok(out)
}

/// A local host process can reuse one SQLite connection. Every request still
/// checks the acting credential and commits independently before returning.
pub struct Session {
    db: Database,
    path: String,
}

impl Session {
    pub fn open(path: &str) -> Result<Self> {
        if path == "postgres" || path.contains("://") {
            return Err("runtime-session requires a local SQLite file".into());
        }
        Ok(Self {
            db: Database::Local(store::open(path, false)?),
            path: path.to_owned(),
        })
    }

    pub fn execute(&mut self, doc: &Value, credential: &str) -> Result<Value> {
        if matches!(doc["op"].as_str(), Some("init" | "rotate")) {
            return Err("use runtime for init and rotate".into());
        }
        let conn = match &self.db {
            Database::Local(c) => c,
            #[cfg(feature = "postgres-store")]
            Database::Shared(_) => return Err("database: expected SQLite session".into()),
        };
        if !conn.is_autocommit() {
            return Err("database: reopen session after rollback failure".into());
        }
        let result = execute_inner(
            &self.path,
            doc,
            credential,
            None,
            None,
            None,
            Some(&self.db),
        );
        if !conn.is_autocommit() {
            conn.execute_batch("ROLLBACK").map_err(db_error)?;
            return result.and(Err("database: missing commit".into()));
        }
        result
    }
}

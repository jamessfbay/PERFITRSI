//! A single durable writer per tenant and strategy. Host effects happen after commit.
mod cycle;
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
    e.to_string()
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
        Ok(Self {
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
        })
    }

    fn set(&mut self, phase: Phase, reason: &str) {
        self.phase = phase;
        self.reason = reason.into();
    }

    fn next(&self) -> &'static str {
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

    fn audit(&self) -> Result<Value> {
        let mut stmt = self
            .conn
            .prepare("SELECT body FROM audit WHERE scope=? ORDER BY seq")
            .map_err(db_error)?;
        let rows = stmt
            .query_map([&self.scope], |r| r.get::<_, String>(0))
            .map_err(db_error)?;
        let mut events = vec![];
        for row in rows {
            events.push(crate::parse(&row.map_err(db_error)?)?);
        }
        Ok(Value::Array(events))
    }
}

/// Run one authenticated command. Polling clients execute only the returned dispatch.
pub fn command(path: &str, doc: &Value) -> Result<Value> {
    let get = |name: &str| env::var(name).map_err(|_| format!("missing {name}"));
    let auth = get("RSI_TOKEN")?;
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
    if path.is_empty() || path == ":memory:" {
        return Err("persistent database path required".into());
    }
    let op = id(doc, "op")?;
    let tenant = id(doc, "tenant")?;
    let profile = id(doc, "profile")?;
    let scope = if doc.get("project").is_some() {
        digest(&json!([tenant, id(doc, "project")?, profile]))?
    } else {
        digest(&json!([tenant, profile]))?
    };
    let auth = token(credential)?;
    let mut db = Connection::open(path).map_err(db_error)?;
    db.busy_timeout(Duration::from_secs(10)).map_err(db_error)?;
    db.execute_batch("PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS scopes(scope TEXT PRIMARY KEY,owner TEXT,host TEXT,reviewer TEXT,state TEXT);
        CREATE TABLE IF NOT EXISTS claims(scope TEXT,kind TEXT,id TEXT,hash TEXT,PRIMARY KEY(scope,kind,id));
        CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY,scope TEXT,body TEXT);
        CREATE INDEX IF NOT EXISTS audit_by_scope ON audit(scope,seq);").map_err(db_error)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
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
                auth,
                host,
                reviewer,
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
    let role = if auth == owner {
        "owner"
    } else if auth == host {
        "host"
    } else if auth == reviewer {
        "reviewer"
    } else {
        return Err("unknown scope or credential".into());
    };
    let allowed = match op {
        "status" | "audit" => true,
        "bind" | "fence" | "signal" | "tick" | "receipt" | "lookup" | "absent" => role == "host",
        "approve" | "deny" => role == "reviewer",
        _ => role == "owner",
    };
    if !allowed {
        return Err("role cannot perform operation".into());
    }
    let mut state: State = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    // Databases created by 0.10 stored the built-in profile only.
    if state.rules.is_empty() && state.project.is_none() {
        state.rules = project::rules(&state.profile, None)?;
    }
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|e| e.to_string())?
        .as_secs();
    let before = json!(state);
    let mut out = json!({"dispatch":null});
    match op {
        "init" | "status" => (),
        "audit" => out["events"] = ledger.audit()?,
        "tick" => out["dispatch"] = state.tick(now)?,
        "lookup" => {
            state.job.as_mut().ok_or("no pending job")?.check_at = 0;
            out["dispatch"] = state.tick(now)?;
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
            job.check_at = now + 30;
            out["dispatch"] = job.request.clone();
        }
        "receipt" => state.receive(&ledger, doc, now)?,
        _ => state.control(&ledger, doc, op, now)?,
    }
    let after = json!(state);
    if op == "init" || before != after || op == "signal" {
        let record = json!({"at":now,"round":state.round,"role":role,"op":op,"command":doc,
            "phase":state.phase,"reason":state.reason,"candidate":state.candidate,
            "review":if op=="receipt"{&state.review}else{&Value::Null},
            "spent":state.spent,"dispatch":out["dispatch"]});
        tx.execute(
            "INSERT INTO audit(scope,body) VALUES (?,?)",
            params![ledger.scope, record.to_string()],
        )
        .map_err(db_error)?;
        tx.execute(
            "UPDATE scopes SET state=? WHERE scope=?",
            params![after.to_string(), ledger.scope],
        )
        .map_err(db_error)?;
    }
    out["next"] = json!(state.next());
    out["state"] = after;
    tx.commit().map_err(db_error)?;
    Ok(out)
}

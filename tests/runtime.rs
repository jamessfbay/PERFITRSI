//! Native recovery tests exercise the real database across independent clients.
use perfit_rsi::runtime::{execute, Worker};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::PathBuf;

const OWNER: &str = "owner-synthetic-credential-0000";
const HOST: &str = "host-synthetic-credential-0000";
const REVIEWER: &str = "reviewer-synthetic-credential-0000";

struct Database(PathBuf);
impl Drop for Database {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
impl Database {
    fn new() -> Self {
        let mut id = [0u8; 16];
        getrandom::getrandom(&mut id).unwrap();
        Self(std::env::temp_dir().join(format!("rsi-test-{}.db", u128::from_ne_bytes(id))))
    }
    fn path(&self) -> &str {
        self.0.to_str().unwrap()
    }
    fn send(&self, mut command: Value) -> Result<Value, String> {
        let config: Value =
            serde_json::from_str(include_str!("../examples/support-runtime.json")).unwrap();
        for k in ["tenant", "project", "profile"] {
            command[k] = config[k].clone();
        }
        execute(self.path(), &command, HOST, None)
    }
    fn register(&self) {
        let mut doc: Value =
            serde_json::from_str(include_str!("../examples/support-runtime.json")).unwrap();
        doc["rules"][1]["patch"]["limit"] = json!(1);
        let rule = &mut doc["rules"][0];
        rule["family"] = json!("routing");
        rule["vary"] = json!({"field":"limit","values":[2,3]});
        execute(self.path(), &doc, OWNER, Some((HOST, REVIEWER))).unwrap();
        self.send(json!({"op":"bind","active":doc["baseline"],"canary":null,"epoch":"v1","simulated":true})).unwrap();
        self.signal("first");
    }
    fn signal(&self, event: &str) {
        self.send(json!({"op":"signal","signal":{"event_id":event,"case_id":"one","evidence_id":event,"version":"router-2026.12","kind":"misrouted_ticket"}})).unwrap();
    }
    fn worker(&self) -> Worker<'_> {
        Worker::new(
            self.path(),
            HOST,
            "example-org",
            "helpdesk",
            "support-routing/v1",
        )
        .unwrap()
    }
}

#[test]
fn lease_takeover_rejects_stale_callback_and_preserves_job_identity() {
    let db = Database::new();
    db.register();
    let err = db.worker().step(|first| {
        assert_eq!(first["candidate"]["patch"]["limit"], 2);
        assert!(db
            .worker()
            .step(|_| panic!("duplicate dispatch"))
            .unwrap_err()
            .contains("busy"));
        Connection::open(db.path())
            .unwrap()
            .execute("UPDATE leases SET expires=0", [])
            .unwrap();
        let mut calls = 0;
        let newer = db.worker().step(|r| {
            calls += 1;
            assert_eq!(first["job_id"], r["job_id"]);
            assert!(r["worker_fence"].as_u64() > first["worker_fence"].as_u64());
            match calls {
                1 => {
                    assert_eq!(r["action"], "lookup");
                    Ok(json!({"absent":r["job_id"]}))
                }
                2 => {
                    assert_eq!(r["action"], "freeze");
                    Err("uncertain".into())
                }
                _ => panic!("unexpected invocation"),
            }
        });
        assert_eq!(newer.unwrap_err(), "uncertain");
        assert_eq!(calls, 2);
        Ok(json!({"job_id":first["job_id"]}))
    });
    assert!(err.unwrap_err().contains("superseded"));
    assert_eq!(
        db.send(json!({"op":"status"})).unwrap()["state"]["sequence"],
        1
    );
}

#[test]
fn migrates_legacy_events_and_preserves_credentials() {
    use sha2::{Digest, Sha256};
    let db = Database::new();
    db.register();
    let conn = Connection::open(db.path()).unwrap();
    conn.execute_batch(
        "DROP TABLE leases; DROP TABLE versions; DROP TABLE credential_expiry;
        PRAGMA user_version=0; UPDATE claims SET hash='old' WHERE kind='event';",
    )
    .unwrap();
    let hash = format!("{:x}", Sha256::digest(json!(HOST).to_string()));
    conn.execute("UPDATE scopes SET host=?", [&hash]).unwrap();
    db.signal("first");
    let after: String = conn
        .query_row("SELECT host FROM scopes", [], |r| r.get(0))
        .unwrap();
    assert_ne!(hash, after);
    assert_eq!(
        db.send(json!({"op":"health"})).unwrap()["health"]["schema_version"],
        1
    );
    conn.execute_batch("PRAGMA user_version=500;").unwrap();
    assert!(db
        .send(json!({"op":"tick"}))
        .unwrap_err()
        .contains("newer schema"));
}

#[test]
fn family_outcomes_change_the_next_bounded_hypothesis() {
    let db = Database::new();
    db.register();
    let freeze = db.send(json!({"op":"tick"})).unwrap()["dispatch"].clone();
    let mut receipt = json!({"active":freeze["baseline"],"canary":null,"snapshot":"snap","units":0,"version":freeze["candidate"]["version"]});
    for k in [
        "tenant",
        "project",
        "profile",
        "job_id",
        "epoch",
        "round",
        "simulated",
        "action",
    ] {
        receipt[k] = freeze[k].clone();
    }
    db.send(json!({"op":"receipt","receipt":receipt})).unwrap();
    let job = db.send(json!({"op":"tick"})).unwrap()["dispatch"].clone();
    let arm = |name: &str, version: &Value| json!({"evidence_id":name,"strategy_version":version,"contract_passed":false,"policy_violations":0,"cost":1,"transfer_count":0,"coverage":1,"correct_route":true});
    receipt["job_id"] = job["job_id"].clone();
    receipt["units"] = json!(1);
    receipt["action"] = json!("replay");
    receipt["kind"] = json!("replay");
    receipt["pairs"] = json!([{"case_id":"x","snapshot_id":"snap","baseline":arm("base",&job["baseline"]),"candidate":arm("new",&job["candidate"]["version"])}]);
    let failed = db.send(json!({"op":"receipt","receipt":receipt})).unwrap();
    assert_eq!(failed["state"]["outcomes"]["routing"]["failed"], 1);
    db.signal("second");
    let next = db.send(json!({"op":"tick"})).unwrap();
    assert_eq!(
        next["dispatch"]["candidate"]["patch"]["billing_terms"][1],
        "invoice charge"
    );
    let saved = db
        .send(json!({"op":"version","version":freeze["candidate"]["version"]}))
        .unwrap();
    assert_eq!(saved["version"], freeze["candidate"]);
}

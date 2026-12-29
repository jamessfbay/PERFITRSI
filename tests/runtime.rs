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

fn hex(data: &[u8]) -> String {
    data.iter().map(|b| format!("{b:02x}")).collect()
}

fn sign_payload(mut body: Value) -> Value {
    use ed25519_dalek::{Signer, SigningKey};
    use sha2::{Digest, Sha256};
    let raw = serde_json::to_string(&body).unwrap();
    let hash = format!("{:x}", Sha256::digest(raw.as_bytes()));
    let source = SigningKey::from_bytes(&[1; 32]);
    let adapter = SigningKey::from_bytes(&[2; 32]);
    let a = hex(&source
        .sign(format!("perfit-rsi/source/v1\n{hash}").as_bytes())
        .to_bytes());
    let b = hex(&adapter
        .sign(format!("perfit-rsi/receipt/v1\n{hash}\n{a}").as_bytes())
        .to_bytes());
    body["proof"] = json!({"raw":raw,"source_signature":a,"receipt_signature":b});
    body
}

fn response(job: &Value) -> Value {
    let mut receipt = json!({"version":job["candidate"]["version"],"units":job["reserved_units"]});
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
        receipt[key] = job[key].clone();
    }
    receipt
}
fn automatic(kind: Value) -> Value {
    let mut cfg = perfit_rsi::parse(include_str!("../examples/support-runtime.json")).unwrap();
    cfg.as_object_mut().unwrap().remove("rules");
    cfg["generator"] = kind;
    cfg["limits"] = json!({"patch_keys":["override"]});
    cfg
}

#[test]
fn signed_source_and_learned_rule_reach_graded_shadow_review() {
    use ed25519_dalek::SigningKey;
    let db = Database::new();
    let mut cfg = automatic(
        json!({"kind":"learn","features":["topic","locale"],"actions":["billing","tech"]}),
    );
    cfg["simulated"] = json!(false);
    cfg["policy"] = json!({"measurement":{"repeats":3,"judge_version":"quality/v1","latency_metric":"ms","groups":["chat","email"],"min_group_pairs":10}});
    let init = |v: &Value| execute(db.path(), v, OWNER, Some((HOST, REVIEWER)));
    assert!(init(&cfg).is_err());
    let key = |byte| {
        hex(SigningKey::from_bytes(&[byte; 32])
            .verifying_key()
            .as_bytes())
    };
    cfg["trust"] = json!({"source_key":key(1),"receipt_key":key(1)});
    assert!(init(&cfg).is_err());
    cfg["trust"]["receipt_key"] = json!(key(2));
    init(&cfg).unwrap();
    db.send(
        json!({"op":"bind","active":cfg["baseline"],"epoch":"e","simulated":false,"canary":null}),
    )
    .unwrap();
    for (i, label) in ["billing", "billing", "tech"].iter().enumerate() {
        db.send(json!({"op":"signal","signal":{"event_id":i.to_string(),"case_id":i.to_string(),"evidence_id":i.to_string(),
            "kind":"failure","version":cfg["baseline"],"features":{"topic":if i<2{"refund"}else{"device"},"locale":"en"},"desired_action":label}})).unwrap();
    }
    let tick = || db.send(json!({"op":"tick"})).unwrap()["dispatch"].clone();
    let submit = |r: &Value| db.send(json!({"op":"receipt","receipt":r}));
    let freeze = tick();
    assert_eq!(
        freeze["candidate"]["patch"],
        json!({"override":{"when":{"topic":"refund"},"action":"billing"}})
    );
    let mut r = response(&freeze);
    r["active"] = cfg["baseline"].clone();
    r["canary"] = Value::Null;
    r["snapshot"] = json!("panel");
    assert!(submit(&r).is_err());
    let signed = sign_payload(r);
    for key in ["receipt_signature", "source_signature"] {
        let mut bad = signed.clone();
        bad["proof"][key] = json!("00".repeat(64));
        assert!(submit(&bad).is_err());
    }
    let mut changed = signed.clone();
    changed["snapshot"] = json!("relabel");
    assert!(submit(&changed).is_err());
    submit(&signed).unwrap();
    submit(&signed).unwrap();
    for action in ["replay", "shadow"] {
        let job = tick();
        assert_eq!(job["action"], action);
        let mut r = response(&job);
        r["kind"] = json!(action);
        r["snapshot"] = json!("panel");
        let mut pairs = vec![];
        for i in 0..40 {
            let arm = |name: &str, version: &Value, score: f64| {
                json!({"strategy_version":version,"evidence_id":format!("{action}-{name}-{i}"),"source_record_id":format!("log-{action}-{name}-{i}"),
                "correct_route":[score,score+0.1,score],"ms":5,"judge_version":"quality/v1",
                "coverage":1,"transfer_count":0,"cost":1,"contract_passed":true,"policy_violations":0})
            };
            pairs.push(json!({"case_id":format!("c{i}"),"execution_id":format!("{action}-{i}"),"snapshot_id":"panel",
                "group":if i%2==0{"chat"}else{"email"},"baseline":arm("base",&cfg["baseline"],0.1),
                "candidate":arm("new",&freeze["candidate"]["version"],0.8)}));
        }
        r["pairs"] = json!(pairs);
        let signed = sign_payload(r);
        let mut changed = signed.clone();
        changed["pairs"][0]["candidate"]["cost"] = json!(0);
        assert!(submit(&changed).is_err());
        let state = submit(&signed).unwrap()["state"].clone();
        assert_eq!(
            state["phase"],
            if action == "replay" {
                "shadow"
            } else {
                "approval"
            }
        );
        let d = &state["review"]["review"]["score_diagnostics"];
        assert_eq!(d["comparable_pairs"], 40);
        assert!(d["within_case_variance"][0].as_f64().unwrap() > 0.);
    }
    let audit = db.send(json!({"op":"audit"})).unwrap();
    assert!(
        audit["events"].as_array().unwrap().last().unwrap()["provenance"]["source_sha256"]
            .is_string()
    );
}

#[test]
fn metered_open_proposal_is_bound_to_parent_and_allowlist() {
    let db = Database::new();
    let cfg = automatic(json!({"kind":"adapter","protocol":"example/project-rules-v1"}));
    execute(db.path(), &cfg, OWNER, Some((HOST, REVIEWER))).unwrap();
    db.send(
        json!({"op":"bind","active":cfg["baseline"],"epoch":"e","canary":null,"simulated":true}),
    )
    .unwrap();
    db.send(json!({"op":"signal","signal":{"event_id":"a","evidence_id":"b","case_id":"c","kind":"failure","version":cfg["baseline"]}})).unwrap();
    let job = db.send(json!({"op":"tick"})).unwrap()["dispatch"].clone();
    assert_eq!(job["action"], "propose");
    assert_eq!(job["reserved_units"], 1);
    assert_eq!(job["failures"][0]["case_id"], "c");
    let mut r = response(&job);
    r["parent"] = cfg["baseline"].clone();
    r["rule"] = json!({"on":["failure"],"patch":{"other":"invalid"},"goal":"improve","falsifier":"quality falls"});
    assert!(db.send(json!({"op":"receipt","receipt":r})).is_err());
    r["rule"]["patch"] = json!({"override":{"topic":"refund"}});
    let state = db.send(json!({"op":"receipt","receipt":r})).unwrap()["state"].clone();
    assert_eq!(state["phase"], "freeze");
    assert_eq!(state["spent"], 1);
    assert!(state["approval"].is_null());
}

#[test]
fn existing_project_can_pin_trust_once_and_cannot_disable_it() {
    use ed25519_dalek::SigningKey;
    let db = Database::new();
    db.register();
    let key = |v| hex(SigningKey::from_bytes(&[v; 32]).verifying_key().as_bytes());
    let mut config = json!({"op":"configure","tenant":"example-org","project":"helpdesk","profile":"support-routing/v1",
        "trust":{"source_key":key(1),"receipt_key":key(2)}});
    execute(db.path(), &config, OWNER, None).unwrap();
    config["trust"] = Value::Null;
    assert!(execute(db.path(), &config, OWNER, None).is_err());
    let mut r = response(&db.send(json!({"op":"tick"})).unwrap()["dispatch"]);
    r["active"] = json!("router-2026.12");
    r["snapshot"] = json!("old");
    r["canary"] = Value::Null;
    assert!(db.send(json!({"op":"receipt","receipt":r})).is_err());
    db.send(json!({"op":"receipt","receipt":sign_payload(r)}))
        .unwrap();
}

#[test]
fn session_batch_is_atomic_reauthenticates_and_deduplicates_after_reopen() {
    use perfit_rsi::runtime::Session;
    let db = Database::new();
    db.register();
    let mut session = Session::open(db.path()).unwrap();
    let mut batch = json!({"op":"signals","tenant":"example-org","project":"helpdesk","profile":"support-routing/v1",
        "signals":[{"event_id":"x","case_id":"x","evidence_id":"one","version":"router-2026.12","kind":"failure"},
        {"event_id":"x","case_id":"y","evidence_id":"two","version":"router-2026.12","kind":"failure"}]});
    assert!(session.execute(&batch, REVIEWER).is_err());
    assert!(session
        .execute(&batch, HOST)
        .unwrap_err()
        .contains("conflicting event"));
    batch["signals"][1]["event_id"] = json!("y");
    batch["signals"][1]["tenant"] = json!("another");
    assert!(session.execute(&batch, HOST).is_err());
    batch["signals"][1]
        .as_object_mut()
        .unwrap()
        .remove("tenant");
    assert_eq!(
        session.execute(&batch, HOST).unwrap()["batch"],
        json!({"accepted":2,"ignored":0})
    );
    drop(session);
    assert_eq!(
        db.send(batch.clone()).unwrap()["batch"],
        json!({"accepted":0,"ignored":2})
    );
    let mut session = Session::open(db.path()).unwrap();
    batch["signals"] = json!([]);
    assert!(session.execute(&batch, HOST).is_err());
    assert_eq!(
        db.send(json!({"op":"status"})).unwrap()["state"]["pending"]
            .as_object()
            .unwrap()
            .len(),
        3
    );
}

#[test]
fn supported_generator_waits_then_discovers_a_shared_two_feature_guard() {
    let db = Database::new();
    let mut cfg = automatic(
        json!({"kind":"learn","features":["a","b","serial"],"actions":["fix","keep"],"min_support":2}),
    );
    execute(db.path(), &cfg, OWNER, Some((HOST, REVIEWER))).unwrap();
    db.send(
        json!({"op":"bind","active":cfg["baseline"],"epoch":"v1","simulated":true,"canary":null}),
    )
    .unwrap();
    let send = |i: usize, a: bool, b: bool, label: &str| {
        db.send(json!({"op":"signal","signal":{"event_id":format!("e{i}"),"case_id":format!("c{i}"),"evidence_id":format!("s{i}"),
            "version":cfg["baseline"],"kind":"failure","features":{"a":a,"b":b,"serial":i},"desired_action":label}})).unwrap();
    };
    send(0, true, true, "fix");
    let pending = db.send(json!({"op":"tick"})).unwrap();
    assert_eq!(pending["next"], "signal");
    assert_eq!(pending["state"]["round"], 0);
    assert_eq!(pending["state"]["spent"], 0);
    send(1, false, true, "keep");
    send(2, true, false, "keep");
    send(3, true, true, "fix");
    let proposal = db.send(json!({"op":"tick"})).unwrap();
    assert_eq!(
        proposal["dispatch"]["candidate"]["patch"],
        json!({"override":{"when":{"a":true,"b":true},"action":"fix"}})
    );
    cfg["generator"]["min_support"] = json!(1);
    let invalid = Database::new();
    assert!(execute(invalid.path(), &cfg, OWNER, Some((HOST, REVIEWER))).is_err());
}

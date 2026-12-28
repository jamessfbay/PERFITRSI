//! SQLite migrations, private database files and bounded audit reads.
use super::*;
use std::fs::OpenOptions;
use subtle::ConstantTimeEq;

pub(super) const SCHEMA: i64 = 1;
fn private_file(path: &str, create: bool) -> Result<()> {
    if path.is_empty() || path == ":memory:" || path.starts_with("file:") {
        return Err("persistent database path required".into());
    }
    let mut open = OpenOptions::new();
    open.read(true).write(create).create_new(create);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        open.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let file = open.open(path).map_err(|e| format!("database: {e}"))?;
    let meta = file.metadata().map_err(|e| format!("database: {e}"))?;
    if !meta.is_file() {
        return Err("database: expected a regular file".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o077 != 0 {
            return Err("database: restrict file permissions to 0600 before opening".into());
        }
    }
    Ok(())
}
pub(super) fn open(path: &str, create: bool) -> Result<Connection> {
    if create && !std::path::Path::new(path).exists() {
        private_file(path, true)?;
    } else {
        private_file(path, false)?;
    }
    let mut db = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)
        .map_err(db_error)?;
    db.busy_timeout(Duration::from_secs(10)).map_err(db_error)?;
    let version: i64 = db
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .map_err(db_error)?;
    if version > SCHEMA {
        return Err("database: newer schema, upgrade the runtime".into());
    }
    if version == 0 && !create && db.prepare("SELECT state FROM scopes LIMIT 0").is_err() {
        return Err("database: missing runtime schema".into());
    }
    let mode: String = db
        .query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0))
        .map_err(db_error)?;
    if mode != "wal" {
        return Err("database: WAL unavailable".into());
    }
    db.execute_batch("PRAGMA synchronous=FULL")
        .map_err(db_error)?;
    if version == 0 {
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(db_error)?;
        if tx
            .query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
            .map_err(db_error)?
            == 0
        {
            tx.execute_batch("CREATE TABLE IF NOT EXISTS scopes(scope TEXT PRIMARY KEY,owner TEXT,host TEXT,reviewer TEXT,state TEXT);
                CREATE TABLE IF NOT EXISTS claims(scope TEXT,kind TEXT,id TEXT,hash TEXT,PRIMARY KEY(scope,kind,id));
                CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY,scope TEXT,body TEXT);
                CREATE INDEX IF NOT EXISTS audit_by_scope ON audit(scope,seq);
                CREATE TABLE leases(scope TEXT PRIMARY KEY,holder TEXT,generation INTEGER,expires INTEGER);
                CREATE TABLE versions(scope TEXT,id TEXT,body TEXT, PRIMARY KEY(scope,id));
                CREATE TABLE IF NOT EXISTS credential_expiry(scope TEXT,role TEXT,expires INTEGER, PRIMARY KEY(scope,role));
                UPDATE claims SET kind='legacy_event' WHERE kind='event';
                PRAGMA user_version=1;").map_err(db_error)?;
        }
        tx.commit().map_err(db_error)?;
    }
    Ok(db)
}

/// Local operator utility. Copy to a new private file, including committed WAL pages.
/// Restoring uses the same operation with the backup as the source.
pub fn backup(path: &str, destination: &str) -> Result<()> {
    private_file(path, false)?;
    let db = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(db_error)?;
    db.prepare("SELECT state FROM scopes LIMIT 0")
        .map_err(db_error)?;
    if db
        .query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
        .map_err(db_error)?
        > SCHEMA
    {
        return Err("database: unsupported backup schema".into());
    }
    integrity(&db)?;
    private_file(destination, true)?;
    let mut dest = Connection::open(destination).map_err(db_error)?;
    {
        let backup = rusqlite::backup::Backup::new(&db, &mut dest).map_err(db_error)?;
        backup
            .run_to_completion(128, Duration::from_millis(10), None)
            .map_err(db_error)?;
    }
    integrity(&dest)
}

pub(super) fn integrity(conn: &Connection) -> Result<()> {
    let check: String = conn
        .query_row("PRAGMA quick_check", [], |r| r.get(0))
        .map_err(db_error)?;
    if check != "ok" {
        return Err("database: integrity check failed".into());
    }
    Ok(())
}

pub(super) fn random_id() -> Result<String> {
    let mut buf = [0u8; 16];
    getrandom::getrandom(&mut buf).map_err(|e| e.to_string())?;
    Ok(format!("{:032x}", u128::from_le_bytes(buf)))
}

pub(super) fn salted(hash: &str) -> Result<String> {
    let salt = random_id()?;
    Ok(format!("{salt}:{}", digest(&json!([salt, hash]))?))
}
pub(super) fn matches(stored: &str, hash: &str) -> Result<bool> {
    let (expected, actual) = match stored.split_once(':') {
        Some((salt, expected)) => (expected, digest(&json!([salt, hash]))?),
        None => (stored, hash.to_owned()),
    };
    Ok(bool::from(expected.as_bytes().ct_eq(actual.as_bytes())))
}

impl Ledger<'_> {
    pub(super) fn audit(&self, doc: &Value, out: &mut Value) -> Result<()> {
        let opt = |k, default| {
            if doc.get(k).is_some() {
                number(doc, k)
            } else {
                Ok(default)
            }
        };
        let after = opt("after", 0)?;
        let limit = opt("limit", 50)?;
        if !(1..=200).contains(&limit) {
            return Err("audit limit must be 1..200".into());
        }
        let mut stmt = self
            .conn
            .prepare("SELECT seq,body FROM audit WHERE scope=? AND seq>? ORDER BY seq LIMIT ?")
            .map_err(db_error)?;
        let mut rows = stmt
            .query(params![self.scope, after, limit + 1])
            .map_err(db_error)?;
        let mut events = vec![];
        let mut cursor = after;
        out["has_more"] = json!(false);
        while let Some(row) = rows.next().map_err(db_error)? {
            if events.len() >= limit as usize {
                out["has_more"] = json!(true);
                break;
            }
            cursor = row.get(0).map_err(db_error)?;
            let raw: String = row.get(1).map_err(db_error)?;
            let mut event: Value =
                serde_json::from_str(&raw).map_err(|_| "database: invalid audit event")?;
            // Do not expose legacy payloads through the paginated API.
            if event.get("command").is_some() {
                event = json!({"at":event["at"],"role":event["role"],"round":event["round"],
                    "phase":event["phase"],"op":event["op"],"spent":event["spent"],"legacy":true});
            }
            event["seq"] = json!(cursor);
            events.push(event);
        }
        out["after"] = json!(cursor);
        out["events"] = json!(events);
        Ok(())
    }

    pub(super) fn archive_versions(&self, state: &mut State) -> Result<()> {
        for (version, artifact) in &state.versions {
            self.conn
                .execute(
                    "INSERT OR IGNORE INTO versions VALUES(?,?,?)",
                    params![self.scope, version, artifact.to_string()],
                )
                .map_err(db_error)?;
            if !artifact["patch"].is_null() {
                self.claim("patch", &digest(&artifact["patch"])?, &Value::Null)?;
            }
        }
        state
            .versions
            .retain(|key, _| *key == state.baseline || state.candidate["version"] == *key);
        Ok(())
    }
    pub(super) fn known(&self, kind: &str, key: &str) -> Result<bool> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM claims WHERE scope=? AND kind=? AND id=?)",
                params![self.scope, kind, key],
                |r| r.get(0),
            )
            .map_err(db_error)
    }
}

//! One transaction per command. Dropping an uncommitted connection rolls back.
//! Both backends use the same statements and bound values.
use super::*;
#[cfg(feature = "postgres-store")]
use std::cell::RefCell;

pub(super) enum Database {
    Local(Connection),
    #[cfg(feature = "postgres-store")]
    Shared(RefCell<postgres::Client>),
}

#[cfg(feature = "postgres-store")]
pub(super) fn pg_error(e: postgres::Error) -> String {
    format!(
        "database: PostgreSQL {}",
        e.code()
            .map_or("connection or protocol error", |c| c.code())
    )
}

macro_rules! write_sql {
    ($db:expr,$sql:expr,$($value:expr),+ $(,)?) => {{
        match $db {
            Database::Local(c)=>c.prepare_cached($sql).map_err(db_error)?.execute(rusqlite::params![$($value),+]).map_err(db_error)? as u64,
            #[cfg(feature="postgres-store")]
            Database::Shared(c)=>c.borrow_mut().execute($sql,&[$(&$value),+]).map_err(crate::runtime::database::pg_error)?,
        }
    }};
}

// Field positions are explicit so the type and column order stay identical.
macro_rules! read_sql {
    ($db:expr,$sql:expr,[$($value:expr),+],[$($n:literal:$ty:ty),+]) => {{
        match $db {
            Database::Local(c)=>{
                let mut stmt=c.prepare_cached($sql).map_err(db_error)?;
                let rows=stmt.query_map(rusqlite::params![$($value),+], |r|Ok(($(r.get::<_, $ty>($n)?,)+))).map_err(db_error)?;
                rows.collect::<std::result::Result<Vec<_>,_>>().map_err(db_error)?
            }
            #[cfg(feature="postgres-store")]
            Database::Shared(c)=>{
                let rows=c.borrow_mut().query($sql,&[$(&$value),+]).map_err(crate::runtime::database::pg_error)?;
                rows.iter().map(|r|Ok(($(r.try_get::<_, $ty>($n)?,)+))).collect::<std::result::Result<Vec<_>,postgres::Error>>().map_err(crate::runtime::database::pg_error)?
            }
        }
    }};
}

impl Database {
    pub(super) fn begin(path: &str, create: bool, readonly: bool, scope: &str) -> Result<Self> {
        if path == "postgres" {
            #[cfg(feature = "postgres-store")]
            return Self::shared(scope, create, readonly);
            #[cfg(not(feature = "postgres-store"))]
            {
                let _ = scope;
                return Err("database: build with --features postgres-store".into());
            }
        }
        if path.contains("://") {
            return Err("database: use postgres and RSI_DATABASE_URL, or a local path".into());
        }
        let db = Self::Local(store::open(path, create)?);
        db.begin_local(readonly)?;
        Ok(db)
    }

    pub(super) fn begin_local(&self, readonly: bool) -> Result<()> {
        let c = match self {
            Self::Local(c) => c,
            #[cfg(feature = "postgres-store")]
            Self::Shared(_) => return Err("database: expected SQLite session".into()),
        };
        c.execute_batch(if readonly { "BEGIN" } else { "BEGIN IMMEDIATE" })
            .map_err(db_error)?;
        Ok(())
    }

    #[cfg(feature = "postgres-store")]
    fn shared(scope: &str, create: bool, readonly: bool) -> Result<Self> {
        use postgres::config::{SslMode, TargetSessionAttrs};
        let mut cfg = env::var("RSI_DATABASE_URL")
            .map_err(|_| "database: missing RSI_DATABASE_URL")?
            .parse::<postgres::Config>()
            .map_err(pg_error)?;
        cfg.target_session_attrs(TargetSessionAttrs::ReadWrite)
            .connect_timeout(Duration::from_secs(5));
        #[cfg(unix)]
        let local = !cfg.get_hosts().is_empty()
            && cfg
                .get_hosts()
                .iter()
                .all(|h| matches!(h, postgres::config::Host::Unix(_)));
        #[cfg(not(unix))]
        let local = false;
        let mut client = if local {
            cfg.ssl_mode(SslMode::Disable).connect(postgres::NoTls)
        } else {
            let tls = native_tls::TlsConnector::new()
                .map_err(|_| "database: TLS initialization failed")?;
            cfg.ssl_mode(SslMode::Require)
                .connect(postgres_native_tls::MakeTlsConnector::new(tls))
        }
        .map_err(pg_error)?;
        client
            .batch_execute(
                "BEGIN; SET LOCAL lock_timeout='10s'; SET LOCAL statement_timeout='30s';
            SET LOCAL idle_in_transaction_session_timeout='60s';
            SET LOCAL search_path=pg_catalog,perfit_rsi;
            SET LOCAL synchronous_commit=on;",
            )
            .map_err(pg_error)?;
        if create {
            client.batch_execute("SELECT pg_advisory_xact_lock(735115037);
                CREATE SCHEMA IF NOT EXISTS perfit_rsi;
                CREATE TABLE IF NOT EXISTS perfit_rsi.scopes(scope TEXT PRIMARY KEY,owner TEXT,host TEXT,reviewer TEXT,state TEXT);
                CREATE TABLE IF NOT EXISTS perfit_rsi.claims(scope TEXT,kind TEXT,id TEXT,hash TEXT,PRIMARY KEY(scope,kind,id));
                CREATE TABLE IF NOT EXISTS perfit_rsi.audit(seq BIGSERIAL PRIMARY KEY,scope TEXT,body TEXT);
                CREATE INDEX IF NOT EXISTS audit_by_scope ON perfit_rsi.audit(scope,seq);
                CREATE TABLE IF NOT EXISTS perfit_rsi.leases(scope TEXT PRIMARY KEY,holder TEXT,generation BIGINT,expires BIGINT);
                CREATE TABLE IF NOT EXISTS perfit_rsi.versions(scope TEXT,id TEXT,body TEXT, PRIMARY KEY(scope,id));
                CREATE TABLE IF NOT EXISTS perfit_rsi.credential_expiry(scope TEXT,role TEXT,expires BIGINT,PRIMARY KEY(scope,role));").map_err(pg_error)?;
        }
        if readonly {
            client
                .batch_execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                .map_err(pg_error)?;
        } else {
            // Acquire before reading the state or checking lease expiry. A new
            // READ COMMITTED statement sees the preceding holder's commit.
            client
                .query_one(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
                    &[&scope],
                )
                .map_err(pg_error)?;
        }
        Ok(Self::Shared(RefCell::new(client)))
    }

    pub(super) fn wall(&self) -> Result<u64> {
        match self {
            Database::Local(_) => SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_secs())
                .map_err(|e| e.to_string()),
            #[cfg(feature = "postgres-store")]
            Database::Shared(c) => Ok(c
                .borrow_mut()
                .query_one(
                    "SELECT floor(extract(epoch FROM clock_timestamp()))::bigint",
                    &[],
                )
                .map_err(pg_error)?
                .get::<_, i64>(0) as u64),
        }
    }

    pub(super) fn health(&self) -> Result<Value> {
        match self {
            Self::Local(db) => {
                store::integrity(db)?;
                Ok(json!({"storage":"sqlite","sqlite":"ok"}))
            }
            #[cfg(feature = "postgres-store")]
            Self::Shared(c) => {
                let r=c.borrow_mut().query_one("SELECT pg_is_in_recovery(),current_setting('synchronous_standby_names')<>''",&[]).map_err(pg_error)?;
                Ok(
                    json!({"storage":"postgres","in_recovery":r.get::<_,bool>(0),"sync_configured":r.get::<_,bool>(1)}),
                )
            }
        }
    }

    pub(super) fn commit(&self) -> Result<()> {
        match self {
            Database::Local(c) => c.execute_batch("COMMIT").map_err(db_error),
            #[cfg(feature = "postgres-store")]
            Database::Shared(c) => c.borrow_mut().batch_execute("COMMIT").map_err(pg_error),
        }
    }
}

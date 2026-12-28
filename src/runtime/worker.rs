use super::*;

/// A single adapter exchange is protected by an expiring scope lease.
/// Only the lease holder can reconcile or commit a receipt during the lease.
pub struct Worker<'a> {
    path: &'a str,
    credential: &'a str,
    scope: Value,
    restarting: bool,
    ttl: u64,
}

pub(super) struct Lease {
    holder: String,
    ttl: u64,
}

impl Ledger<'_> {
    pub(super) fn fence_worker(
        &self,
        op: &str,
        lease: Option<&Lease>,
        now: u64,
    ) -> Result<Option<u64>> {
        if !matches!(op, "tick" | "lookup" | "absent" | "receipt") {
            return Ok(None);
        }
        let row: Option<(String, u64, u64)> = self
            .conn
            .query_row(
                "SELECT holder,generation,expires FROM leases WHERE scope=?",
                [&self.scope],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()
            .map_err(db_error)?;
        let (holder, generation, expires) = row.unwrap_or_default();
        let Some(lease) = lease else {
            if expires > now {
                return Err("worker lease busy".into());
            }
            return Ok(None);
        };
        let next = if matches!(op, "tick" | "lookup") {
            if expires > now {
                return Err("worker lease busy".into());
            }
            generation + 1
        } else {
            if holder != lease.holder || expires <= now {
                return Err("worker lease expired or superseded".into());
            }
            generation
        };
        self.conn
            .execute(
                "INSERT OR REPLACE INTO leases VALUES(?,?,?,?)",
                params![self.scope, lease.holder, next, now + lease.ttl],
            )
            .map_err(db_error)?;
        Ok(Some(next))
    }
}

impl<'a> Worker<'a> {
    pub fn new(
        path: &'a str,
        credential: &'a str,
        tenant: &str,
        project: &str,
        profile: &str,
    ) -> Result<Self> {
        Self::create(
            path,
            credential,
            json!({"tenant":tenant,"project":project,"profile":profile}),
        )
    }

    pub fn legacy(path: &'a str, credential: &'a str, tenant: &str, profile: &str) -> Result<Self> {
        Self::create(path, credential, json!({"tenant":tenant,"profile":profile}))
    }

    fn create(path: &'a str, credential: &'a str, mut scope: Value) -> Result<Self> {
        scope["op"] = json!("status");
        let status = execute(path, &scope, credential, None)?;
        Ok(Self {
            path,
            credential,
            scope,
            restarting: !status["state"]["job"].is_null() && status["state"]["escalated"] != true,
            ttl: 30,
        })
    }

    pub fn set_lease_seconds(&mut self, ttl: u64) -> Result<()> {
        if !(2..=3600).contains(&ttl) {
            return Err("expected worker lease of 2..3600 seconds".into());
        }
        self.ttl = ttl;
        Ok(())
    }

    pub fn step(&mut self, mut host: impl FnMut(&Value) -> Result<Value>) -> Result<Value> {
        let lease = Lease {
            holder: store::random_id()?,
            ttl: self.ttl,
        };
        let send = |op: &str, mut doc: Value| {
            doc.as_object_mut()
                .unwrap()
                .extend(self.scope.as_object().unwrap().clone());
            doc["op"] = json!(op);
            execute_inner(self.path, &doc, self.credential, None, Some(&lease), None)
        };
        let op = if self.restarting { "lookup" } else { "tick" };
        let result = send(op, json!({}))?;
        self.restarting = false;
        let request = &result["dispatch"];
        if request.is_null() {
            return Ok(result);
        }
        let mut reply = host(request)?;
        if request["action"] == "lookup" && reply == json!({"absent":request["job_id"]}) {
            let retry = send(
                "absent",
                json!({"probe":request["probe"],"job_id":request["job_id"]}),
            )?;
            reply = host(&retry["dispatch"])?;
        }
        if reply["job_id"] != request["job_id"] {
            return Err("adapter returned a different job".into());
        }
        send("receipt", json!({"receipt":reply}))
    }
}

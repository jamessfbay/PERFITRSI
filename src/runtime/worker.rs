use super::*;

/// A host worker for one registered project. The caller controls the timer
/// and transport. The SQLite transaction is closed before the adapter runs.
pub struct Worker<'a> {
    path: &'a str,
    credential: &'a str,
    scope: Value,
    restarting: bool,
}

impl<'a> Worker<'a> {
    pub fn new(
        path: &'a str,
        credential: &'a str,
        tenant: &str,
        project: &str,
        profile: &str,
    ) -> Result<Self> {
        let scope = json!({"tenant":tenant,"project":project,"profile":profile});
        let mut worker = Self {
            path,
            credential,
            scope,
            restarting: false,
        };
        let status = worker.send("status", json!({}))?;
        worker.restarting = !status["state"]["job"].is_null();
        Ok(worker)
    }

    fn send(&self, op: &str, mut doc: Value) -> Result<Value> {
        for key in ["tenant", "project", "profile"] {
            doc[key] = self.scope[key].clone();
        }
        doc["op"] = json!(op);
        execute(self.path, &doc, self.credential, None)
    }

    /// Drive one durable step. On lookup, the adapter can prove absence with
    /// {"absent": job_id}. Return an error for pending or uncertain effects.
    pub fn step(&mut self, mut host: impl FnMut(&Value) -> Result<Value>) -> Result<Value> {
        let op = if self.restarting { "lookup" } else { "tick" };
        self.restarting = false;
        let result = self.send(op, json!({}))?;
        let request = &result["dispatch"];
        if request.is_null() {
            return Ok(result);
        }
        let mut reply = host(request)?;
        if request["action"] == "lookup" && reply == json!({"absent":request["job_id"]}) {
            let retry = self.send(
                "absent",
                json!({"probe":request["probe"],"job_id":request["job_id"]}),
            )?;
            reply = host(&retry["dispatch"])?;
        }
        if reply["job_id"] != request["job_id"] {
            return Err("adapter returned a different job".into());
        }
        self.send("receipt", json!({"receipt":reply}))
    }
}

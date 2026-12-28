"""Opt-in BI project advice bridge. Run as a JSON host executable or import HandoffHost in BI."""
import hashlib
import json
import os
import sys
import time
from contextlib import contextmanager

from runtime_adapters import bi_decision
from runtime_host import HostLedger


class HandoffHost(HostLedger):
    simulated = False

    def __init__(self, path, tenant):
        super().__init__(path, {"tenant": tenant, "profile": "bi-handoff/v1"})
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS panels(
                scope TEXT, version TEXT, panel TEXT, history TEXT, PRIMARY KEY(scope, panel));
            CREATE TABLE IF NOT EXISTS capture(
                scope TEXT PRIMARY KEY, request TEXT);
            CREATE TABLE IF NOT EXISTS decisions(
                scope TEXT, job_id TEXT, project TEXT, execution TEXT, predictions TEXT, label TEXT,
                PRIMARY KEY(scope,job_id,project), UNIQUE(scope,execution));
        """)

    @contextmanager
    def legacy_write(self, operation):
        """All legacy writers for this handoff must enter this transaction before committing."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.legacy_allowed(operation):
                raise ValueError("handoff writer transferred")
            yield

    def transfer(self, manifest):
        if (any(manifest[k] != v for k, v in self.scope.items())
                or manifest["simulated"] is not False or manifest["active"] != "A" or
                any(manifest[k] is not False for k in ("legacy_scan", "legacy_dispatch", "legacy_promotion"))
                or manifest["unsettled_jobs"] or any(not item["settled"] for item in manifest["inflight"])
                or not manifest["epoch"] or not manifest["observed_events"]):
            raise ValueError("incomplete legacy drain")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("INSERT OR IGNORE INTO bindings VALUES (?,?,'A',NULL,0)",
                            (self.key, json.dumps(manifest)))
            if self.binding()[0] != manifest:
                raise ValueError("conflicting writer manifest")
        return manifest

    def binding(self):
        manifest, actual = super().binding()
        if actual["canary"]:
            row = self.db.execute("SELECT request FROM capture WHERE scope=?", (self.key,)).fetchone()
            if not row or time.time() >= json.loads(row[0])["observe_after"] + 30:
                # Keep serving the champion on reads even while the worker is offline.
                self.db.execute("UPDATE bindings SET canary=NULL,percent=0 WHERE scope=?", (self.key,))
                self.db.execute("DELETE FROM capture WHERE scope=?", (self.key,))
                actual.update(canary=None, canary_percent=0)
        return manifest, actual

    def stage_history(self, version, panel, history):
        """Register immutable, redacted project snapshots with independently supplied references."""
        if not history or not panel:
            raise ValueError("missing history")
        with self.db:
            self.db.execute("INSERT INTO panels VALUES (?,?,?,?)",
                            (self.key, version, panel, json.dumps(history)))

    def freeze(self, request):
        panel = self.db.execute(
            """SELECT panel FROM panels WHERE scope=? AND version=? AND panel NOT IN
               (SELECT json_extract(receipt,'$.snapshot') FROM effects
                WHERE scope=? AND json_extract(receipt,'$.action')='freeze')
               ORDER BY rowid LIMIT 1""",
            (self.key, request["candidate"]["version"], self.key)).fetchone()
        if not panel:
            raise ValueError("awaiting fresh labeled BI history")
        return {"snapshot": panel[0]}

    def patch_for(self, version):
        if version == "A":
            return None
        row = self.db.execute(
            """SELECT request FROM effects WHERE scope=? AND json_extract(receipt,'$.version')=?
               AND json_extract(receipt,'$.action')='canary' LIMIT 1""", (self.key, version)).fetchone()
        if not row:
            raise ValueError("missing version artifact")
        return json.loads(row[0])["candidate"]["patch"]

    @staticmethod
    def predict(original, research, patch):
        if original["action"] == "View progress":
            return "wait"
        return bi_decision(original, research, patch) if patch else original["stage"]

    def advise(self, project, execution, original, research):
        """Apply to BI next_action output at the project boundary, before any human label."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.legacy_allowed("scan"):
                return original, "A"
            _, actual = self.binding()
            selected = actual["active"]
            slot = hashlib.sha256(json.dumps([self.key, project]).encode()).digest()
            if actual["canary"] and int.from_bytes(slot, "big") % 100 < actual["canary_percent"]:
                selected = actual["canary"]
            prediction = self.predict(original, research, self.patch_for(selected))
            row = self.db.execute("SELECT request FROM capture WHERE scope=?", (self.key,)).fetchone()
            if row:
                job = json.loads(row[0])
                if job["action"] == "shadow" or (
                    selected == job["candidate"]["version"] and int(time.time()) <= job["observe_after"]
                ):
                    predictions = [self.predict(original, research, self.patch_for(job["baseline"])),
                                   self.predict(original, research, job["candidate"]["patch"])]
                    self.db.execute("INSERT OR IGNORE INTO decisions VALUES (?,?,?,?,?,NULL)",
                                    (self.key, job["job_id"], project, execution, json.dumps(predictions)))
            if prediction == "research" and original["action"] == "Test with a customer":
                return dict(original, stage="research", action="Investigate a gap",
                            reason="Review the remaining public evidence before validation."), selected
            return original, selected

    def label(self, execution, expected, baseline_checks, candidate_checks):
        """Host-supplied independent judgment, measured costs and contract outcomes."""
        if expected not in ("research", "validation", "wait", "decide", "approvals"):
            raise ValueError("invalid reference")
        label = json.dumps([expected, baseline_checks, candidate_checks])
        with self.db:
            cursor = self.db.execute(
                "UPDATE decisions SET label=? WHERE scope=? AND execution=? AND (label IS NULL OR label=?)",
                (label, self.key, execution, label))
            if not cursor.rowcount:
                raise ValueError("unknown execution or conflicting label")

    def execute(self, request, scenario=None):
        # Keep capture open across polls. Never dispatch a second paid experiment.
        if request["action"] == "lookup" and request["original_action"] == "shadow":
            row = self.db.execute("SELECT request FROM capture WHERE scope=?", (self.key,)).fetchone()
            if row and json.loads(row[0])["job_id"] == request["job_id"]:
                saved = json.loads(row[0])
                if any(saved[k] != request[k] for k in ("epoch", "tenant", "profile", "simulated")):
                    raise ValueError("wrong capture scope")
                return super().execute(saved)
        if request["action"] == "shadow":
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                manifest, actual = self.binding()
                if (request["simulated"] is not False or request["epoch"] != manifest["epoch"]
                        or actual["active"] != request["baseline"] or actual["canary"]
                        or any(request[k] != v for k, v in self.scope.items())):
                    raise ValueError("stale shadow request")
                if not self.db.execute("SELECT 1 FROM effects WHERE scope=? AND job_id=?",
                                       (self.key, request["job_id"])).fetchone():
                    self.db.execute("INSERT OR IGNORE INTO capture VALUES (?,?)", (self.key, json.dumps(request)))
        return super().execute(request, scenario)

    def update_capture(self, request):
        action = request["action"]
        self.db.execute("DELETE FROM capture WHERE scope=?", (self.key,))
        if action == "canary":
            job = dict(request, action="observed", observe_after=int(time.time()) + request["window_seconds"])
            self.db.execute("INSERT INTO capture VALUES (?,?)", (self.key, json.dumps(job)))

    def pairs(self, request, frozen, scenario):
        action = request["action"]
        if action == "replay":
            data = self.db.execute("SELECT history FROM panels WHERE scope=? AND panel=?",
                                   (self.key, request["snapshot"])).fetchone()
            rows = []
            for item in json.loads(data[0]):
                predictions = [self.predict(item["original"], item["research"], patch)
                               for patch in (self.patch_for(request["baseline"]), request["candidate"]["patch"])]
                rows.append((item["project"], item["execution"], predictions, item["label"]))
        else:
            row = self.db.execute("SELECT request FROM capture WHERE scope=?", (self.key,)).fetchone()
            if not row:
                raise ValueError("no active capture")
            capture = json.loads(row[0])
            if (capture["action"] != action or capture["candidate"] != request["candidate"]
                    or capture["snapshot"] != request["snapshot"]):
                raise ValueError("wrong capture")
            records = self.db.execute(
                "SELECT project,execution,predictions,label FROM decisions WHERE scope=? AND job_id=? ORDER BY rowid",
                (self.key, capture["job_id"])).fetchall()
            if action == "shadow" and (len(records) < 30 or any(not r[3] for r in records)):
                raise ValueError("waiting for independent shadow labels")
            rows = [(p, e, json.loads(pred), json.loads(label) if label else [None, {}, {}])
                    for p, e, pred, label in records]
            if action == "shadow":
                self.update_capture(request)
        pairs = []
        for project, execution, predictions, label in rows:
            expected, *checks = label
            pair = dict(case_id=project, execution_id=execution, snapshot_id=request["snapshot"])
            for i, arm in enumerate(("baseline", "candidate")):
                prediction = predictions[i]
                pair[arm] = {k: checks[i].get(k) for k in ("cost", "contract_passed", "policy_violations")}
                pair[arm].update(strategy_version=request["baseline"] if i == 0 else request["candidate"]["version"],
                                 evidence_id=execution + "/" + arm,
                                 correct_handoff=prediction == expected if expected else None,
                                 missed_research=expected == "research" and prediction != expected if expected else None)
            pairs.append(pair)
        return pairs


if __name__ == "__main__":
    request = json.load(sys.stdin)
    host = HandoffHost(os.environ["BI_HANDOFF_DB"], os.environ["BI_WORKSPACE"])
    result = host.execute(request)
    print(json.dumps(result if result is not None else {"absent": request["job_id"]}))

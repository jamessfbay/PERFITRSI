"""Local host effect ledger and simulated execution adapter."""
import json
import secrets
import sqlite3
import subprocess
import os
import time
from pathlib import Path



def call(binary, database, scope, op, credential, **fields):
    env = dict(os.environ, RSI_TOKEN=credential)
    if op != "init":
        env.pop("RSI_HOST_TOKEN", None)
        env.pop("RSI_REVIEW_TOKEN", None)
    request = {**fields, **scope, "op": op}
    result = subprocess.run([str(Path(binary).resolve()), "runtime", str(database)],
                            input=json.dumps(request), text=True, capture_output=True, env=env)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return json.loads(result.stdout)


class HostLedger:
    def __init__(self, path, scope):
        self.scope = scope
        self.key = json.dumps(scope, sort_keys=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS worker_fences(
                scope TEXT PRIMARY KEY, generation INTEGER);
            CREATE TABLE IF NOT EXISTS bindings(
                scope TEXT PRIMARY KEY, manifest TEXT, active TEXT, canary TEXT, percent INTEGER);
            CREATE TABLE IF NOT EXISTS effects(
                scope TEXT, job_id TEXT, request TEXT, receipt TEXT, units INTEGER,
                PRIMARY KEY(scope,job_id));
        """)

    def register(self, active, epoch):
        """Register the effective version for a new independent host deployment."""
        manifest = {**self.scope, "active": active, "epoch": epoch, "simulated": self.simulated}
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO bindings VALUES (?,?,?,NULL,0)",
                            (self.key, json.dumps(manifest), active))
            if self.binding()[0] != manifest:
                raise ValueError("different host registration already exists")
        return manifest

    def binding(self):
        row = self.db.execute("SELECT manifest,active,canary,percent FROM bindings WHERE scope=?",
                              (self.key,)).fetchone()
        if not row:
            raise ValueError("host is still observing")
        return json.loads(row[0]), {"active": row[1], "canary": row[2], "canary_percent": row[3]}

    def legacy_allowed(self, operation):
        if operation not in ("scan", "dispatch", "promotion"):
            raise ValueError("unknown writer")
        return not self.db.execute("SELECT 1 FROM bindings WHERE scope=?", (self.key,)).fetchone()

    def paid(self):
        return self.db.execute("SELECT coalesce(sum(units),0) FROM effects WHERE scope=?",
                               (self.key,)).fetchone()[0]

    def update_capture(self, request):
        """Optionally persist the observation scope in the same transaction as deployment."""

    def propose(self, request):
        """Return a new project-specific rule when adapter generation is enabled."""
        raise ValueError("this adapter does not provide a generator")

    def execute(self, request, scenario="pass"):
        if (request["simulated"] is not self.simulated or request.get("project") != self.scope.get("project")
                or any(request[k] != v for k, v in self.scope.items())):
            raise ValueError("wrong execution mode, tenant or strategy")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            manifest, actual = self.binding()
            if request["epoch"] != manifest["epoch"] or manifest["simulated"] is not self.simulated:
                raise ValueError("stale writer epoch")
            # Fencing is transport metadata. The logical job stays immutable
            # across a lease takeover, including a confirmed-absent retry.
            request = request.copy()
            generation = request.pop("worker_fence", None)
            if generation is not None:
                prior = self.db.execute("SELECT generation FROM worker_fences WHERE scope=?",
                                        (self.key,)).fetchone()
                if prior and prior[0] > generation:
                    raise ValueError("stale worker fence")
                self.db.execute("INSERT OR REPLACE INTO worker_fences VALUES (?,?)",
                                (self.key, generation))
            key = request["job_id"]
            row = self.db.execute("SELECT request,receipt FROM effects WHERE scope=? AND job_id=?",
                                  (self.key, key)).fetchone()
            action = request["action"]
            if action == "lookup":
                if not row:
                    return None
                saved = json.loads(row[1])
                if saved["action"] in ("canary", "promote", "rollback"):
                    saved.update(actual)
                return saved
            if row:
                if json.loads(row[0]) != request:
                    raise ValueError("conflicting delivery")
                return json.loads(row[1])
            candidate = None if action == "propose" else request["candidate"]["version"]
            parent = request["baseline"]
            result = {k: request[k] for k in ("job_id", "tenant", "profile", "epoch", "round", "action", "simulated")}
            result.update(self.scope, version=candidate, units=request["reserved_units"])
            if actual["active"] != parent and not (action == "rollback" and actual["active"] == candidate):
                raise ValueError("host baseline drift")
            if action == "propose":
                result.update(parent=parent, rule=self.propose(request))
            elif action == "freeze":
                result.update(actual, **self.freeze(request))
            elif action in ("replay", "shadow", "observed"):
                freeze = self.db.execute(
                    """SELECT receipt FROM effects WHERE scope=? AND json_extract(receipt,'$.snapshot')=?
                       AND json_extract(receipt,'$.action')='freeze'""", (self.key, request["snapshot"])).fetchone()
                if not freeze:
                    raise ValueError("unknown snapshot")
                frozen = json.loads(freeze[0])
                if frozen["version"] != candidate:
                    raise ValueError("snapshot version mismatch")
                pairs = self.pairs(request, frozen, scenario)
                result.update(kind=action, snapshot=request["snapshot"], pairs=pairs)
                if action == "observed":
                    end = request["observe_after"]
                    if int(time.time()) < end or actual["canary"] != candidate:
                        raise ValueError("outside observation window")
                    result.update(actual, window_start=end-request["window_seconds"], window_end=end)
            elif action in ("canary", "promote", "rollback"):
                if action != "rollback" and request["approval"].get("decision") != "approve":
                    raise ValueError("release approval missing")
                if action == "canary" and actual["canary"] is None:
                    actual.update(canary=candidate, canary_percent=request["canary_percent"])
                elif action == "promote" and actual["canary"] in (candidate, None):
                    if actual["canary"] == candidate:
                        actual.update(active=candidate, canary=None, canary_percent=0)
                elif action == "rollback" and actual["canary"] in (candidate, None):
                    actual.update(active=parent, canary=None, canary_percent=0)
                else:
                    raise ValueError("stale release")
                self.db.execute("UPDATE bindings SET active=?,canary=?,percent=? WHERE scope=?",
                                (actual["active"], actual["canary"], actual["canary_percent"], self.key))
                self.update_capture(request)
                result.update(actual)
            else:
                raise ValueError("unsupported host action")
            self.db.execute("INSERT INTO effects VALUES (?,?,?,?,?)",
                            (self.key, key, json.dumps(request, sort_keys=True), json.dumps(result), result["units"]))
            return result


class SimulatedHost(HostLedger):
    simulated = True

    def __init__(self, path, scope, *, bi=None, cto=None):
        super().__init__(path, scope)
        self.bi = bi
        self.cto = cto

    def fence(self, observed_events, inflight=(), nox_ids=()):
        # In this host, ownership and all three legacy write paths share one atomic fence.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            manifest = {**self.scope, "epoch": secrets.token_hex(16), "active": "A", "simulated": True,
                        "legacy_scan": False, "legacy_dispatch": False, "legacy_promotion": False,
                        "observed_events": observed_events, "unsettled_jobs": 0,
                        "versions": {"A": {"host_id": "incumbent"}, "C": {"host_id": "replay-only"},
                                     "D": {"host_id": "experiment-only"}},
                        "nox_ids": list(nox_ids), "inflight": list(inflight)}
            self.db.execute("INSERT OR IGNORE INTO bindings VALUES (?,?,'A',NULL,0)",
                            (self.key, json.dumps(manifest)))
            return self.binding()[0]

    def freeze(self, request):
        from runtime_adapters import bi_archive, repair_config
        frozen = None
        if self.bi:
            frozen = bi_archive(self.bi, request["candidate"]["patch"])
        if self.cto:
            repair_config(self.cto, request["candidate"]["patch"])
        return dict(snapshot=secrets.token_hex(16), frozen_rows=frozen)

    def pairs(self, request, frozen, scenario):
        if frozen["frozen_rows"] and request["action"] != "replay":
            raise ValueError("archive is replay only")
        from runtime_adapters import simulated_pairs
        return simulated_pairs(request, scenario, frozen["frozen_rows"])


def drive_once(send, host, scenario="pass", reconcile=False):
    """Called by a timer or on restart. Never repeat a job unless lookup proves absence."""
    result = send("lookup" if reconcile else "tick")
    job = result["dispatch"]
    if not job:
        return result
    receipt = host.execute(job, scenario)
    if receipt is None:
        result = send("absent", job_id=job["job_id"], probe=job["probe"])
        receipt = host.execute(result["dispatch"], scenario)
    return send("receipt", receipt=receipt)

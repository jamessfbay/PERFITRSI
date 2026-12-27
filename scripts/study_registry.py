"""Reserve independent study units, record an approval to unblind, and score once.

Use one durable SQLite registry and stable identities across all related studies.
The host owns filesystem access, approval authority and the blinded data store.
"""
import argparse
from contextlib import closing
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from native_rsi import verified_native

IDENTIFIERS = ("case_id", "snapshot_id", "unit_id")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(raw):
    def reject(token):
        raise ValueError(f"invalid JSON number: {token}")

    return json.loads(raw, object_pairs_hook=unique, parse_float=Decimal, parse_constant=reject)


def digest(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def invoke(binary, command, raw, profiles=None):
    with tempfile.TemporaryDirectory() as tmp:
        args = [binary, command, "-"]
        if profiles is not None:
            manifest = Path(tmp) / "profiles.json"
            manifest.write_text(profiles, encoding="utf-8")
            args.extend(["--profiles", manifest])
        run = subprocess.run(args, input=raw, text=True, capture_output=True, encoding="utf-8")
    if run.returncode:
        raise ValueError(run.stderr.strip() or f"native {command} failed ({run.returncode})")
    return json.loads(run.stdout)


def init_registry(path):
    # Opening an already initialized or unrelated database must never reset it.
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            raise ValueError("registry path already contains a database")
        db.execute("""CREATE TABLE studies (
            id TEXT PRIMARY KEY, plan TEXT NOT NULL, profiles TEXT, selection TEXT NOT NULL,
            approved_at TEXT, confirmation_digest TEXT, final TEXT)""")
        db.execute("""CREATE TABLE identities (
            kind TEXT NOT NULL, value TEXT NOT NULL, role TEXT NOT NULL, owner TEXT NOT NULL,
            PRIMARY KEY (kind, value))""")
        db.execute("PRAGMA user_version=1")
    return {"workflow_state": "initialized"}, 0


def record(db, study_id):
    row = db.execute("SELECT * FROM studies WHERE id=?", (study_id,)).fetchone()
    if row is None:
        raise ValueError(f"unknown study: {study_id}")
    return row


def receipt(row):
    selection = json.loads(row["selection"])
    report = json.loads(row["final"]) if row["final"] else selection
    state = report["status"]
    if row["final"] is None and row["approved_at"] is not None:
        state = "approved_for_confirmation"
    return {"study_id": row["id"], "selection_sha256": selection["selection_sha256"],
            "approved_at_utc": row["approved_at"], "workflow_state": state, "report": report}


def reserve(db, rows, role, study_id):
    for kind, value in {(k, r[k]) for r in rows for k in IDENTIFIERS}:
        found = db.execute("SELECT role, owner FROM identities WHERE kind=? AND value=?",
                           (kind, value)).fetchone()
        if found:
            if role == found["role"] == "development":
                continue
            raise ValueError(f"{kind} {value!r} already registered as {found['role']} in {found['owner']}")
        db.execute("INSERT INTO identities VALUES (?,?,?,?)", (kind, value, role, study_id))


def prepare(db, args):
    binary = verified_native(args.binary)
    raw = args.plan.read_text(encoding="utf-8")
    plan = read_json(raw)
    if not isinstance(plan, dict) or plan.get("schema") != "perfit-rsi-study/v2":
        raise ValueError("expected a development-only perfit-rsi-study/v2 plan")
    if "confirmation" in plan or "selection_sha256" in plan:
        raise ValueError("prepare accepts only the development plan")
    roster_raw = args.roster.read_text(encoding="utf-8")
    roster = read_json(roster_raw)
    if (not isinstance(roster, list) or not roster or
            any(not isinstance(r, dict) or set(r) != set(IDENTIFIERS) for r in roster)):
        raise ValueError("provide a nonempty blinded roster of case_id, snapshot_id and unit_id only")
    roster_hash = invoke(binary, "roster", roster_raw)["confirmation_cases_sha256"]
    if roster_hash != plan.get("confirmation_cases_sha256"):
        raise ValueError("roster differs from the digest committed in the study plan")
    profiles = args.profiles.read_text(encoding="utf-8") if args.profiles else None
    result = invoke(binary, "study", raw, profiles)
    study_id = result["study_id"]
    existing = db.execute("SELECT * FROM studies WHERE id=?", (study_id,)).fetchone()
    if existing:
        selected = json.loads(existing["selection"])
        if selected["selection_sha256"] != result["selection_sha256"]:
            raise ValueError("study already has a different frozen selection")
        if existing["final"] is not None:
            final = json.loads(existing["final"])
            return final, 0 if final["status"] == "recommend_review" else 1
        return selected, 0 if selected["status"] == "awaiting_confirmation" else 1
    # The native preflight validates every development row and ensures all candidates
    # share the same units, cases and snapshots. A future holdout cannot use them.
    reserve(db, plan["development"][0]["pairs"], "development", study_id)
    if result["status"] == "awaiting_confirmation":
        reserve(db, roster, "confirmation", study_id)
    elif result["status"] != "no_eligible_candidate":
        raise ValueError("unexpected native selection status")
    db.execute("INSERT INTO studies (id,plan,profiles,selection) VALUES (?,?,?,?)",
               (study_id, raw, profiles, json.dumps(result)))
    return result, 0 if result["status"] == "awaiting_confirmation" else 1


def approve(db, args):
    row = record(db, args.study_id)
    selection = json.loads(row["selection"])
    if selection["status"] != "awaiting_confirmation" or selection["selection_sha256"] != args.selection_sha256:
        raise ValueError("approval requires the exact saved awaiting_confirmation selection")
    if row["final"] is not None:
        raise ValueError("study has already returned a confirmation result")
    db.execute("UPDATE studies SET approved_at=coalesce(approved_at,CURRENT_TIMESTAMP) WHERE id=?", (row["id"],))
    return receipt(record(db, row["id"])), 0


def confirm(db, args):
    row = record(db, args.study_id)
    if row["approved_at"] is None:
        raise ValueError("confirmation requires recorded approval of the frozen selection")
    binary = verified_native(args.binary)
    raw = args.confirmation.read_text(encoding="utf-8")
    input_digest = digest(raw)
    if row["final"] is not None:
        if input_digest != row["confirmation_digest"]:
            raise ValueError("study already scored a different confirmation input")
        report = json.loads(row["final"])
    else:
        if not isinstance(read_json(raw), dict):
            raise ValueError("expected a confirmation experiment object")
        # Preserve the native parser's exact decimal representations for both inputs.
        selection = json.loads(row["selection"])["selection_sha256"]
        doc = (row["plan"].rstrip()[:-1] + ',"selection_sha256":' + json.dumps(selection)
               + ',"confirmation":' + raw + '}')
        report = invoke(binary, "study", doc, row["profiles"])
        if report["selection_sha256"] != selection or report["confirmation"] is None:
            raise ValueError("native result differs from the approved selection")
        db.execute("UPDATE studies SET confirmation_digest=?,final=? WHERE id=?",
                   (input_digest, json.dumps(report), row["id"]))
    return report, 0 if report["status"] == "recommend_review" else 1


def run(args):
    if args.action == "init":
        return init_registry(args.registry)
    # mode=rw keeps a missing mount / typo from silently creating a new registry.
    uri = args.registry.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unrecognized registry, initialize it explicitly")
        if args.action == "show":
            return receipt(record(db, args.study_id)), 0
        # Commit identities, the approval or the scored result before returning it.
        # Serialize writers so competing invocations cannot score two outcomes.
        db.execute("BEGIN IMMEDIATE")
        return {"prepare": prepare, "approve": approve, "confirm": confirm}[args.action](db, args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("init", help="initialize a persistent registry once")
    selection = actions.add_parser("prepare", help="reserve identities and store the native selection report")
    selection.add_argument("--binary", type=Path, required=True)
    selection.add_argument("--profiles", type=Path)
    selection.add_argument("plan", type=Path)
    selection.add_argument("roster", type=Path)
    actions.add_parser("show", help="inspect the saved result").add_argument("study_id")
    approval = actions.add_parser("approve", help="authorize unblinding the exact selection")
    approval.add_argument("study_id")
    approval.add_argument("selection_sha256")
    final = actions.add_parser("confirm", help="score the approved selection on its frozen holdout")
    final.add_argument("--binary", type=Path, required=True)
    final.add_argument("study_id")
    final.add_argument("confirmation", type=Path)
    try:
        result, status = run(parser.parse_args())
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, allow_nan=False))
    return status


if __name__ == "__main__":
    sys.exit(main())

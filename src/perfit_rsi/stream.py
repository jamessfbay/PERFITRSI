"""One ordered stream of settled, paired shadow observations per SQLite file."""
from contextlib import closing
import json
import sqlite3

from .learning import _check, compare, fingerprint, learn


def _safe(result):
    return not (result["lost"] or result["cost_overruns"])


def _contract(config):
    if set(config) != {"domain", "revision", "actions", "baseline", "support", "window"}:
        raise ValueError("Expected a versioned feedback contract")
    actions = config["actions"]
    if (not isinstance(actions, list) or not 2 <= len(actions) <= 32
            or any(not isinstance(a, str) or not a.strip() for a in actions)
            or len(set(actions)) != len(actions) or config["baseline"] not in actions
            or any(not isinstance(config[k],str) or not config[k].strip()
                   for k in ("domain","revision"))
            or type(config["window"]) is not int or not 1 <= config["window"] <= 128
            or type(config["support"]) is not int or config["support"] < 2):
        raise ValueError("Invalid stream configuration")
    return dict(schema="rsi-shadow/v1", domain=config["domain"], actions=sorted(actions),
                baseline=config["baseline"], rules=[], production_authorized=False)


def _advance(config, base, previous, train, rows):
    champion = previous["champion"] if previous else base
    pending = previous["pending"] if previous else None
    result = dict(champion=champion, pending=None, production_authorized=False)
    if not train:
        return dict(result, status="collecting")
    # Observe the incumbent before considering any change. A rollback takes
    # priority over confirmation and suppresses new proposals in this batch.
    monitor = compare(rows, base, champion)
    result["monitor"] = monitor
    if not _safe(monitor):
        return dict(result, status="rolled_back", champion=base)
    if pending:
        check = compare(rows, champion, pending)
        result["confirmation"] = check
        if _safe(check) and check["gain"] > 0 and check["changed"] >= config["support"]:
            return dict(result, status="confirmed_shadow", champion=pending)
        return dict(result, status="confirmation_hold")

    run = learn(config["domain"],train,rows,actions=config["actions"],
                baseline=config["baseline"],support=config["support"])
    check = compare(rows,champion,run["policy"])
    result.update(search=run, challenge=check)
    if _safe(check) and check["gain"] > 0 and check["changed"] >= config["support"]:
        return dict(result, status="pending_confirmation", pending=run["policy"])
    return dict(result, status="hold")


def advance(path, *, config, batch_id, rows, parent):
    """Compare-and-append. The caller must submit fresh blocks in settlement order."""
    base = _contract(config)
    if not isinstance(batch_id,str) or not batch_id.strip() or not isinstance(rows,list):
        raise ValueError("Batch ID and rows required")
    _check(rows, config["actions"])
    contract = fingerprint(config)
    request = fingerprint([contract,batch_id,parent,rows])
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS batches (
            seq INTEGER PRIMARY KEY, batch TEXT UNIQUE, request TEXT,
            cohort TEXT, receipt TEXT, digest TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS consumed (key TEXT PRIMARY KEY)")
        old = db.execute("SELECT request,receipt,digest FROM batches WHERE batch=?", (batch_id,)).fetchone()
        if old:
            if old[0] != request or fingerprint(json.loads(old[1])) != old[2]:
                raise ValueError("Batch conflict")
            return dict(json.loads(old[1]), digest=old[2])
        window = db.execute("SELECT cohort,receipt,digest FROM batches ORDER BY seq DESC LIMIT ?",
                            (config["window"],)).fetchall()
        previous, training = None, []
        expected = parent
        for cohort, receipt, digest in window:
            record, samples = json.loads(receipt), json.loads(cohort)
            if (digest != expected or fingerprint(record) != digest or record["contract"] != contract
                    or record["observations"] != fingerprint(samples)):
                raise ValueError("Stale parent, contract drift or damaged checkpoint")
            expected = record["parent"]
            if previous is None:
                previous = record
            training.extend(samples)
        if not window and parent is not None:
            raise ValueError("Unknown parent")
        keys = [fingerprint(["id",r["id"]]) for r in rows]
        keys.extend(fingerprint(["block",b]) for b in sorted({r["block"] for r in rows}))
        try:
            db.executemany("INSERT INTO consumed VALUES (?)", ((k,) for k in keys))
        except sqlite3.IntegrityError as exc:
            raise ValueError("Reused observation or block") from exc
        outcome = _advance(config,base,previous,training,rows)
        record = dict(outcome,batch=batch_id,parent=parent,contract=contract,
                      observations=fingerprint(rows),n=len(rows))
        digest = fingerprint(record)
        db.execute("INSERT INTO batches(batch,request,cohort,receipt,digest) VALUES (?,?,?,?,?)",
                   (batch_id,request,json.dumps(rows),json.dumps(record),digest))
        return dict(record,digest=digest)


if __name__ == "__main__":
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    print(json.dumps(advance(parser.parse_args().database, **json.load(sys.stdin)),sort_keys=True))

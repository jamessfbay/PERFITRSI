"""Single-client, end-to-end session comparison. No external services or paid jobs."""
from contextlib import closing
import argparse
import json
import os
from pathlib import Path
import platform
import secrets
import sqlite3
import subprocess
import tempfile
from time import perf_counter

from native_rsi import session, verified_native

ROOT = Path(__file__).resolve().parents[1]


def latencies(times):
    times.sort()
    return {f"p{p}_ms": round(times[(len(times)*p-1)//100]*1000, 4) for p in (50, 95)}


def routing(binary, persistent):
    stages = ["first", "next", "last"]
    tasks = [f"task-{i}" for i in range(50)]
    doc = dict(schema="perfit-rsi-cascade/v1", mode="replay", session_id="demo",
               tasks=tasks, stages=stages, target_level=3, min_score_ppm=0,
               results=[dict(task=t, stage=s, evidence_id=t+s, level=3 if i % 3 == j else 1,
                             score_ppm=500000 if i % 3 == j else 100000, cost_micros=1)
                        for i, t in enumerate(tasks) for j, s in enumerate(stages)])
    raw = json.dumps(doc, separators=(",", ":")).encode()

    def once(payload):
        return json.loads(subprocess.check_output([binary, "cascade", "-"], input=payload, timeout=30))

    expected = once(raw)
    if expected["calls"] != 99 or expected["reached"] != 50:
        raise ValueError("unexpected policy result")

    def time_it(call):
        times = []
        for i in range(105):
            start = perf_counter()
            got = call(raw)
            elapsed = perf_counter() - start
            if expected != got:
                raise ValueError("session differs from one-shot CLI")
            if i >= 5:
                times.append(elapsed)
        return latencies(times)

    if persistent:
        with session(binary, "cascade-session") as send:
            return time_it(send)
    return time_it(once)


def storage(binary, persistent, width, folder, count):
    cfg = json.loads((ROOT / "examples/support-runtime.json").read_text())
    scope = {k: cfg[k] for k in ("tenant", "project", "profile")}
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))
    env = dict(os.environ, RSI_TOKEN=host)
    path = folder / "scope.db"
    args = [binary, "runtime", path]

    def once(raw):
        return json.loads(subprocess.check_output(args, input=raw, env=env, timeout=30))

    subprocess.check_output(args, input=json.dumps(cfg).encode(), timeout=30,
                            env=dict(env, RSI_TOKEN=owner, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer))
    once(json.dumps(dict(scope, op="bind", active=cfg["baseline"], epoch="test",
                         simulated=True, canary=None)).encode())
    events = []
    for i in range(count):
        event = dict(event_id=str(i), evidence_id=str(i), case_id=f"case-{i % 8}",
                     version=cfg["baseline"], kind="misrouted_ticket")
        events.append(event)
        if i % 32 == 0:
            events.append(event)
    chunks = [events[i:i+width] for i in range(0, len(events), width)]
    requests = [json.dumps(dict(scope, op="signal", signal=chunk[0]) if width == 1
                           else dict(scope, op="signals", signals=chunk)).encode() for chunk in chunks]

    def time_it(send):
        times = []
        begin = perf_counter()
        for raw in requests:
            start = perf_counter()
            state = send(raw)["state"]
            times.append(perf_counter()-start)
            if state["spent"] or state["project"] != scope["project"]:
                raise ValueError("wrong scope or unexpected reservation")
        return perf_counter()-begin, times

    if persistent:
        with session(binary, "runtime-session", path, env=env) as send:
            if send(json.dumps(dict(scope, op="status")).encode())["state"]["phase"] != "idle":
                raise ValueError("unexpected initial state")
            elapsed, times = time_it(send)
    else:
        elapsed, times = time_it(once)
    with closing(sqlite3.connect(path)) as db:
        recorded = db.execute("SELECT count(*) FROM claims WHERE kind='event'").fetchone()[0]
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        state = json.loads(db.execute("SELECT state FROM scopes").fetchone()[0])
    latest = {s["case_id"]: s["event_id"] for s in state["pending"].values()}
    if (integrity != "ok" or recorded != count or latest != {e["case_id"]: e["event_id"] for e in events}):
        raise ValueError("event identity, queue or integrity mismatch")
    return dict(unique=count, duplicates=len(events)-count, committed=recorded, integrity=integrity,
                requests=len(requests), elapsed_s=round(elapsed, 4),
                events_per_s=round(count/elapsed, 2), **latencies(times))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--count", type=int, default=2048)
    parser.add_argument("--large-batches", action="store_true",
                        help="also repeat three 131072-event tests with batches of 32")
    args = parser.parse_args()
    binary = verified_native(args.binary)
    if not 32 <= args.count <= 100000:
        parser.error("expected 32..100000 unique events")
    cases = [("cli", binary, False, 1), ("session", binary, True, 1), ("batch32", binary, True, 32)]
    if args.previous:
        previous = args.previous.resolve(strict=True)
        if subprocess.check_output([previous, "--version"], text=True).strip() != "rsi 0.14.0":
            raise ValueError("expected a 0.14.0 reference binary")
        cases.insert(0, ("previous_cli", previous, False, 1))
    result = dict(system=platform.system(), architecture=platform.machine(), cascade={}, sqlite={})
    for name, exe, persistent, width in cases:
        if width == 1:
            result["cascade"][name] = routing(exe, persistent)
        with tempfile.TemporaryDirectory() as folder:
            result["sqlite"][name] = storage(exe, persistent, width, Path(folder), args.count)
    if args.large_batches:
        result["batch_trials"] = []
        for _ in range(3):
            with tempfile.TemporaryDirectory() as folder:
                result["batch_trials"].append(storage(binary, True, 32, Path(folder), 131072))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

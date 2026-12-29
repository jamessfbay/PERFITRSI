"""Concurrent, time-bounded CLI soak using disposable SQLite scopes and no paid calls."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from native_rsi import session
import json
import os
from pathlib import Path
import secrets
import sqlite3
import statistics
import subprocess
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--session", action="store_true", help="reuse one local worker connection per client")
    args = parser.parse_args()
    if not 1 <= args.clients <= 64 or not 1 <= args.seconds <= 86400:
        parser.error("expected 1..64 clients and 1..86400 seconds")
    binary = args.binary.resolve(strict=True)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "examples/support-runtime.json").read_text())
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))
    with tempfile.TemporaryDirectory() as temp:
        database = Path(temp) / "soak.db"

        def send(scope, op, **fields):
            env = dict(os.environ, RSI_TOKEN=host)
            if op == "init":
                env.update(RSI_TOKEN=owner, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer)
            data = json.dumps(dict(fields, **scope, op=op))
            proc = subprocess.run([binary, "runtime", database], input=data, text=True,
                                  capture_output=True, env=env, timeout=30)
            if proc.returncode:
                raise RuntimeError(proc.stderr)
            return json.loads(proc.stdout)

        scopes = [dict(tenant=cfg["tenant"], profile=cfg["profile"], project=f"soak-{n}")
                  for n in range(max(1, args.clients // 2))]
        for scope in scopes:
            send(scope, "init", **{k: v for k, v in cfg.items() if k not in scope and k != "op"})
            send(scope, "bind", active=cfg["baseline"], canary=None, epoch="test", simulated=True)

        begin = time.monotonic()

        def client(index):
            if not args.session:
                return deliver(index, send)
            with session(binary, "runtime-session", database, env=dict(os.environ, RSI_TOKEN=host)) as exchange:
                def emit(scope, op, **fields):
                    response = exchange(json.dumps(dict(fields, **scope, op=op)).encode())
                    if "error" in response:
                        raise RuntimeError(response["error"])
                    return response
                return deliver(index, emit)

        def deliver(index, emit):
            scope = scopes[index % len(scopes)]
            samples = []
            count = 0
            while time.monotonic() - begin < args.seconds:
                identity = f"{index}-{count}"
                signal = dict(case_id=f"case-{index}", event_id=identity, evidence_id=identity,
                              version=cfg["baseline"], kind="misrouted_ticket")
                start = time.monotonic()
                state = emit(scope, "signal", signal=signal)["state"]
                if count % 32 == 0:
                    emit(scope, "signal", signal=signal)
                    samples.append((time.monotonic() - start) * 1000)
                if state["spent"] or state["project"] != scope["project"]:
                    raise RuntimeError("unexpected reservation or foreign state")
                count += 1
            return count, samples

        with ThreadPoolExecutor(max_workers=args.clients) as pool:
            runs = list(pool.map(client, range(args.clients)))
        elapsed = time.monotonic() - begin
        events = sum(count for count, _ in runs)
        samples = sorted(t for _, data in runs for t in data)
        with closing(sqlite3.connect(database)) as conn:
            claimed = conn.execute("SELECT count(*) FROM claims WHERE kind='event'").fetchone()[0]
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if claimed != events or integrity != "ok" or not events:
            raise RuntimeError("lost or duplicated claims, empty run or database damage")
        print(json.dumps(dict(elapsed_s=round(elapsed, 2), clients=args.clients, events=events, session=args.session,
                              duplicate_deliveries=len(samples), claims=claimed, integrity=integrity,
                              median_double_delivery_ms=round(statistics.median(samples), 2),
                              p99_double_delivery_ms=round(samples[int(.99 * len(samples))], 2),
                              db_bytes=database.stat().st_size)))


if __name__ == "__main__":
    main()

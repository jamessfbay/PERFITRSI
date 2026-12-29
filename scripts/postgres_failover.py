"""Run two disposable PostgreSQL instances. Requires server tools in PATH and a non-root account."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time


def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=60).strip()


def exercise(cfg, scope, send, switch):
    send("init", **{k: v for k, v in cfg.items() if k not in scope and k != "op"})
    send("bind", active=cfg["baseline"], canary=None, epoch="test", simulated=True)
    event = dict(event_id="a", case_id="urgent", evidence_id="b",
                 version=cfg["baseline"], kind="misrouted_ticket")
    if send("signals", signals=[event, event])["batch"] != {"accepted": 1, "ignored": 1}:
        raise RuntimeError("batch did not deduplicate")

    freeze = send("tick")["dispatch"]
    receipt = {k: freeze[k] for k in ("tenant", "project", "profile", "round", "action", "simulated", "epoch", "job_id")}
    receipt.update(snapshot="frozen", units=0, active=cfg["baseline"], canary=None,
                   version=freeze["candidate"]["version"])
    send("receipt", receipt=receipt)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [j for j in pool.map(lambda _: send("tick")["dispatch"], range(8)) if j]
    if len(jobs) != 1 or jobs[0]["action"] != "replay":
        raise RuntimeError("duplicate or missing paid dispatch")
    switch()
    restored = send("lookup")
    if restored["dispatch"]["job_id"] != jobs[0]["job_id"] or restored["state"]["spent"] != 1:
        raise RuntimeError("failover lost a reservation")
    if send("signals", signals=[event])["batch"]["accepted"] != 0:
        raise RuntimeError("failover lost the batch identity")
    if not send("audit")["events"] or send("health")["health"]["in_recovery"]:
        raise RuntimeError("new writer did not retain history")
    return {"writers": 8, "paid_dispatches": 1, "synchronous_replica": True,
            "promoted": True, "recovered_same_job": True, "reserved": 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "examples/support-runtime.json").read_text())
    scope = {k: cfg[k] for k in ("project", "tenant", "profile")}
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))
    with tempfile.TemporaryDirectory(prefix="rsi-", dir="/tmp") as root:
        primary = Path(root) / "primary"
        replica = Path(root) / "replica"
        port, other = "34251", "34252"
        env = dict(os.environ, RSI_DATABASE_URL=f"host={root},{root} port={port},{other} dbname=postgres user=rsi connect_timeout=3")

        def send(op, **fields):
            settings = dict(env, RSI_TOKEN=host)
            if op == "init":
                settings.update(RSI_TOKEN=owner, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer)
            proc = subprocess.run([binary, "runtime", "postgres"], input=json.dumps(dict(fields, **scope, op=op)),
                                  env=settings, capture_output=True, text=True, timeout=30)
            if proc.returncode:
                raise RuntimeError(proc.stderr)
            return json.loads(proc.stdout)

        def start(data, number):
            run("pg_ctl", "-D", data, "-l", data / "server.log", "-o",
                f"-p {number} -k {root} -c listen_addresses='' -c shared_buffers=16MB", "-w", "start")

        def stop(data):
            if (data / "postmaster.pid").exists():
                run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")

        try:
            run("initdb", "-D", primary, "--no-locale", "-U", "rsi", "-A", "trust")
            start(primary, port)
            run("pg_basebackup", "-h", root, "-p", port, "-U", "rsi", "-D", replica, "-R", "-X", "stream")
            start(replica, other)
            with (primary / "postgresql.conf").open("a") as stream:
                stream.write("\nsynchronous_standby_names = '*'\n")
            run("pg_ctl", "-D", primary, "reload")
            for _ in range(100):
                if run("psql", "-X", "-h", root, "-p", port, "-U", "rsi", "-d", "postgres", "-Atc",
                       "select count(*) from pg_stat_replication where sync_state='sync'") == "1":
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("no synchronous replica")
            def switch():
                stop(primary)
                run("pg_ctl", "-D", replica, "-w", "promote")

            print(json.dumps(exercise(cfg, scope, send, switch)))
        except subprocess.CalledProcessError as err:
            raise RuntimeError(err.output) from err
        finally:
            stop(primary)
            stop(replica)


if __name__ == "__main__":
    main()

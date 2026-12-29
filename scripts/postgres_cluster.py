"""Disposable, isolated PostgreSQL failover drill with two networked Linux clients."""
import argparse
from contextlib import ExitStack
from itertools import cycle
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import tempfile
import time

from postgres_failover import exercise


def docker(*args, data=None):
    p = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=75)
    if p.returncode:
        raise RuntimeError(p.stderr.decode() or p.stdout.decode())
    return p.stdout.decode().strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Linux binary with postgres-store for the Docker host architecture")
    parser.add_argument("--image", default="postgres:16", help="locally available Debian-based official image")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    cfg = json.loads((Path(__file__).resolve().parents[1] / "examples/support-runtime.json").read_text())
    scope = {k: cfg[k] for k in ("project", "tenant", "profile")}
    network = "rsi-drill-" + secrets.token_hex(8)
    password, owner, host, reviewer = (secrets.token_hex(32) for _ in range(4))

    with ExitStack() as cleanup:
        folder = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
        cert, key = folder / "public.crt", folder / "server.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=leader", "-addext", "subjectAltName=DNS:leader,DNS:standby",
                        "-keyout", key, "-out", cert], check=True, stderr=subprocess.DEVNULL)
        docker("network", "create", "--internal", network)
        cleanup.callback(docker, "network", "rm", network)

        def node(alias):
            cid = docker("run", "-d", "--rm", "--pull=never", "--network", network, "--network-alias", alias,
                         "--user", "postgres", "--tmpfs", "/tmp:rw,exec,size=320m", "--entrypoint",
                         "sleep", args.image, "1200")
            cleanup.callback(docker, "stop", "-t", "2", cid)
            return cid

        def shell(cid, command, data=None):
            return docker("exec", "-i", cid, "sh", "-ec", command, data=data)

        primary, replica = node("leader"), node("standby")
        clients = [node("client-a"), node("client-b")]
        for db in (primary, replica):
            shell(db, "umask 077; cat >/tmp/server.key", key.read_bytes())
            shell(db, "cat >/tmp/public.crt", cert.read_bytes())
            shell(db, "umask 077; cat >/tmp/pass", password.encode())
            shell(db, "umask 077; cat >/tmp/pgpass", f"*:5432:*:rsi:{password}\n".encode())
        shell(primary, "initdb -D /tmp/data --no-locale -U rsi --auth-host=scram-sha-256 "
                       "--auth-local=trust --pwfile=/tmp/pass >/dev/null")
        shell(primary, "cat >>/tmp/data/pg_hba.conf", b"hostssl all rsi all scram-sha-256\n"
                                                    b"hostssl replication rsi all scram-sha-256\n")
        start = ("export PGPASSFILE=/tmp/pgpass; pg_ctl -D /tmp/data -l /tmp/server.log -w start "
                 "-o \"-k /tmp -c listen_addresses='*' -c shared_buffers=16MB -c ssl=on "
                 "-c ssl_cert_file=/tmp/public.crt -c ssl_key_file=/tmp/server.key\"")
        shell(primary, start)
        shell(replica, "PGPASSFILE=/tmp/pgpass pg_basebackup -D /tmp/data -R -X stream "
                       "-d 'host=leader user=rsi sslmode=verify-full sslrootcert=/tmp/public.crt'")
        shell(replica, start)
        shell(primary, "echo \"synchronous_standby_names='*'\" >>/tmp/data/postgresql.conf; pg_ctl -D /tmp/data reload")
        for _ in range(30):
            if shell(primary, "psql -h /tmp -U rsi -d postgres -Atc \"select count(*) from pg_stat_replication "
                              "join pg_stat_ssl using(pid) where sync_state='sync' and ssl\"") == "1":
                break
            time.sleep(.3)
        else:
            raise RuntimeError("no synchronous TLS standby")

        for client in clients:
            shell(client, "cat >/tmp/rsi; chmod 700 /tmp/rsi; /tmp/rsi --version", binary.read_bytes())
            shell(client, "cat >/tmp/public.crt", cert.read_bytes())
            settings = (f"export RSI_DATABASE_URL='host=leader,standby dbname=postgres user=rsi password={password}'\n"
                        f"export SSL_CERT_FILE=/tmp/public.crt RSI_TOKEN={host}\n")
            shell(client, "umask 077; cat >/tmp/host", settings.encode())
        shell(clients[0], "umask 077; cat >/tmp/setup",
              f"export RSI_TOKEN={owner} RSI_HOST_TOKEN={host} RSI_REVIEW_TOKEN={reviewer}\n".encode())
        workers = cycle(clients)

        def send(op, **fields):
            request = json.dumps(dict(fields, **scope, op=op)).encode()
            command = ". /tmp/host; "
            if op == "init":
                command += ". /tmp/setup; "
            return json.loads(shell(next(workers), command + "exec /tmp/rsi runtime postgres", request))

        def switch():
            shell(primary, "pg_ctl -D /tmp/data -w stop -m immediate")
            shell(replica, "pg_ctl -D /tmp/data -w promote")

        result = exercise(cfg, scope, send, switch)
        # Simulate a lost lookup response after promotion. The next client may
        # contact the host only after the original lease has expired.
        def probe(client, expected):
            command = shlex.join(["/tmp/rsi", "worker", "--once", "postgres", scope["tenant"],
                                  scope["project"], scope["profile"], "/bin/sh", "-c",
                                  "cat >/tmp/probe; exit 1"])
            try:
                shell(client, ". /tmp/host; export RSI_ADAPTER_TIMEOUT=1; exec " + command)
            except RuntimeError as exc:
                if expected not in str(exc):
                    raise
            else:
                raise RuntimeError("worker unexpectedly completed")

        probe(clients[0], "host adapter exited unsuccessfully")
        first = json.loads(shell(clients[0], "cat /tmp/probe"))
        probe(clients[1], "lease_conflict")
        shell(clients[1], "test ! -e /tmp/probe")
        time.sleep(12)
        probe(clients[1], "host adapter exited unsuccessfully")
        second = json.loads(shell(clients[1], "cat /tmp/probe"))
        if (first["action"] != "lookup" or second["action"] != "lookup"
                or first["job_id"] != second["job_id"] or second["worker_fence"] <= first["worker_fence"]
                or send("status")["state"]["spent"] != 1):
            raise RuntimeError("lease takeover changed the job, reservation or fence incorrectly")
        print(json.dumps(dict(result, client_containers=2, database_containers=2, tls=True,
                              primary_stop="immediate", lease_conflict=True,
                              worker_fences=[first["worker_fence"], second["worker_fence"]])))


if __name__ == "__main__":
    main()

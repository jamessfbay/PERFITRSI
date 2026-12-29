"""Inject ENOSPC in a private disposable Linux tmpfs and verify atomic recovery."""
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    volume = Path("/dev/shm")
    if (not Path("/.dockerenv").exists() or os.environ.get("RSI_DISPOSABLE_SHM") != "yes"
            or " /dev/shm tmpfs " not in Path("/proc/mounts").read_text()
            or not volume.is_mount() or shutil.disk_usage(volume).total > 64 * 1024**2
            or any(volume.iterdir())):
        raise RuntimeError("requires a dedicated empty Docker /dev/shm up to 64 MiB and RSI_DISPOSABLE_SHM=yes")
    cfg = json.loads((Path(__file__).resolve().parents[1] / "examples/support-runtime.json").read_text())
    scope = {k: cfg[k] for k in ("tenant", "project", "profile")}
    owner, worker, reviewer = (secrets.token_hex(32) for _ in range(3))
    with tempfile.TemporaryDirectory(dir=volume) as directory:
        db = Path(directory) / "scope.db"

        def send(op, **fields):
            env = dict(os.environ, RSI_TOKEN=worker)
            if op == "init":
                env.update(RSI_TOKEN=owner, RSI_HOST_TOKEN=worker, RSI_REVIEW_TOKEN=reviewer)
            return subprocess.run([binary, "runtime", db], env=env, text=True, capture_output=True,
                                  input=json.dumps(dict(fields, **scope, op=op)), timeout=60)

        send("init", **{k: v for k, v in cfg.items() if k not in scope and k != "op"}).check_returncode()
        send("bind", active=cfg["baseline"], simulated=True, canary=None, epoch="test").check_returncode()
        send("signal", signal=dict(kind="misrouted_ticket", case_id="c", evidence_id="e",
                                    event_id="x", version=cfg["baseline"])).check_returncode()
        freeze = json.loads(send("tick").stdout)["dispatch"]
        receipt = {k: freeze[k] for k in ("tenant", "project", "profile", "epoch", "round", "simulated", "action", "job_id")}
        receipt.update(active=cfg["baseline"], snapshot="frozen", units=0, canary=None, version=freeze["candidate"]["version"])
        send("receipt", receipt=receipt).check_returncode()
        before = json.loads(send("status").stdout)["state"]
        # Keep the WAL index mapped before filling this isolated tmpfs.
        with sqlite3.connect(db) as connection:
            connection.execute("SELECT count(*) FROM claims").fetchone()
            with tempfile.TemporaryFile(dir=volume) as filler:
                os.posix_fallocate(filler.fileno(), 0, shutil.disk_usage(volume).free)
                failed = send("tick")
            if failed.returncode != 3 or failed.stdout or "full" not in failed.stderr.lower():
                raise RuntimeError(f"missing storage error {failed.returncode} {failed.stderr}")
            if json.loads(send("status").stdout)["state"] != before:
                raise RuntimeError("failed write changed the pending reservation")
            retry = json.loads(send("tick").stdout)
            if retry["state"]["spent"] != 1 or retry["dispatch"]["action"] != "replay":
                raise RuntimeError("retry lost the original reservation")
            if json.loads(send("tick").stdout)["dispatch"] is not None:
                raise RuntimeError("duplicate dispatch")
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("database damaged")
            print(json.dumps(dict(storage_error=json.loads(failed.stderr), changed_on_failure=False,
                                  successful_reservations=1, integrity="ok")))


if __name__ == "__main__":
    main()

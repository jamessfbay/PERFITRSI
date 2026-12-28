"""Run a durable, tenant-scoped scheduler against a host JSON executable."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from native_rsi import verified_native
from runtime_host import call, drive_once


class HostProcess:
    def __init__(self, program):
        if not program.is_absolute() or not program.is_file():
            raise ValueError("use an absolute host adapter executable path")
        self.program = program

    def execute(self, request, scenario=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ("RSI_TOKEN", "RSI_HOST_TOKEN", "RSI_REVIEW_TOKEN")}
        command = [sys.executable, self.program] if self.program.suffix == ".py" else [self.program]
        result = subprocess.run(command, input=json.dumps(request), text=True, env=env,
                                stdout=subprocess.PIPE, timeout=20, check=True)
        reply = json.loads(result.stdout)
        if request["action"] == "lookup" and reply == {"absent": request["job_id"]}:
            return None
        if not isinstance(reply, dict) or reply.get("job_id") != request["job_id"]:
            raise ValueError("host did not return a bound receipt")
        return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("tenant")
    parser.add_argument("profile")
    parser.add_argument("adapter", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    binary = verified_native(args.binary)
    scope = dict(tenant=args.tenant, profile=args.profile)
    host = HostProcess(args.adapter)

    def send(op, **fields):
        return call(binary, args.database, scope, op, os.environ["RSI_TOKEN"], **fields)

    reconcile = bool(send("status")["state"]["job"])
    while True:
        try:
            response = drive_once(send, host, reconcile=reconcile)
            state = response["state"]
            if args.once or state["phase"] == "stopped":
                print(json.dumps({"phase": state["phase"], "reason": state["reason"]}))
                return
            if state["job"]:
                time.sleep(max(1, min(5, state["job"]["check_at"] - time.time())))
            elif state["phase"] == "observe":
                time.sleep(max(0, min(5, state["due"] - time.time())))
            elif response["next"] != "tick":
                time.sleep(5)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if args.once:
                raise
            print(f"Host reconciliation pending: {error}", file=sys.stderr, flush=True)
            time.sleep(5)
        reconcile = False


if __name__ == "__main__":
    main()

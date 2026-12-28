"""Run a durable, tenant-scoped scheduler against a host JSON executable."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from native_rsi import verified_native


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
    adapter = args.adapter.resolve(strict=True)
    program = [sys.executable, adapter] if adapter.suffix == ".py" else [adapter]
    command = [binary, "worker"] + (["--once"] if args.once else [])
    command.extend([args.database, args.tenant, "--legacy", args.profile, *program])
    env = dict(os.environ)
    env.setdefault("RSI_ADAPTER_ENV", "BI_HANDOFF_DB,BI_WORKSPACE")
    raise SystemExit(subprocess.call(command, env=env))


if __name__ == "__main__":
    main()

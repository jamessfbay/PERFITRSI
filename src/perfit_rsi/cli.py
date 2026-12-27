import argparse
import json
import sys
from pathlib import Path

from . import evaluate, evaluate_study


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rsi")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("evaluate", "compare two strategies without executing either"),
        ("study", "evaluate a frozen study with separate development and confirmation cases"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("file", help="JSON file, or - for stdin")
        command.add_argument("--profiles", type=Path, help="host-owned JSON profile manifest")
    sub.add_parser("self-test", help="run the offline engine acceptance checks")
    args = parser.parse_args(argv)
    if args.command == "self-test":
        from .selftest import main as selftest_main
        return selftest_main()
    try:
        profiles = None
        if args.profiles is not None:
            profiles = json.loads(args.profiles.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
            if not isinstance(profiles, dict):
                raise ValueError("profile manifest must be an object")
        raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        document = json.loads(raw, object_pairs_hook=unique_keys)
        if args.command == "study":
            decision = evaluate_study(document, profiles=profiles)
        else:
            decision = evaluate(document, profiles=profiles)
        print(json.dumps(decision, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

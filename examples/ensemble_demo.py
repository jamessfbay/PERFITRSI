"""Fit three synthetic ticket routers and request only the answers needed for one new ticket."""
import json
from pathlib import Path
import subprocess
import sys


def ensemble(binary, doc):
    return json.loads(subprocess.check_output(
        [binary, "ensemble", "-"], input=json.dumps(doc), text=True))


def main(binary):
    fit = json.loads(Path(__file__).with_name("ensemble-fit.json").read_text())
    policy = ensemble(binary, fit)
    case = {"id": "held-ticket", "answers": {}}
    # A real host would invoke only the requested router at each step.
    archived = {"router-a": "returns", "router-b": "returns", "router-c": "billing"}
    while True:
        step = ensemble(binary, {"schema": "perfit-rsi-ensemble-next/v1",
                                 "policy": policy, "cases": [case]})["steps"][0]
        if step["status"] == "decided":
            print(json.dumps(step, indent=2))
            return
        member = step["next_member"]
        case["answers"][member] = archived[member]


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())

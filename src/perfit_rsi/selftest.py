"""Exercise the public CLI against deterministic, synthetic known-answer experiments."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

PRIMARY = {"bi": "correct_handoff", "cto": "accepted", "generic": "correct_route"}
PROFILES = {"bi": "bi-handoff/v1", "cto": "ctoloop-repair/v1", "generic": "support-routing/v1"}
ROUTING_MANIFEST = {
    "schema": "perfit-rsi-profiles/v1",
    "profiles": {"support-routing/v1": {"primary": "correct_route",
                                       "protected": {"transfer_count": "lower", "coverage": "higher"}}},
}


@dataclass
class Scenario:
    name: str
    document: dict
    expected: dict
    custom_profile: bool = False


def scenario(name, host, before, after, verdict, *, shared=None, n=30, mode="shadow", fields=None):
    """Construct a 2x2 contingency table from known totals and overlap."""
    shared = min(before, after) if shared is None else shared
    outcomes = ([(True, True)] * shared + [(True, False)] * (before - shared)
                + [(False, True)] * (after - shared) + [(False, False)] * (n - before - after + shared))
    assert len(outcomes) == n
    protected = {
        "bi": {"missed_research": False},
        "cto": {"elapsed_ms": 100, "repair_attempts": 1},
        "generic": {"transfer_count": 1, "coverage": 1.0},
    }[host]
    pairs = []
    for index, (old, new) in enumerate(outcomes):
        pair = {"case_id": f"case-{index}", "snapshot_id": f"snapshot-{index}"}
        for arm, success in (("baseline", old), ("candidate", new)):
            pair[arm] = {
                "strategy_version": arm, "evidence_id": f"{arm}-{index}", "cost": 1,
                "contract_passed": True, "policy_violations": 0, PRIMARY[host]: success, **protected,
            }
        pairs.append(pair)
    document = {
        "schema": "perfit-rsi/v1", "profile": PROFILES[host], "scope": "self-evaluation",
        "evidence_kind": mode, "baseline_version": "baseline", "candidate_version": "candidate", "pairs": pairs,
    }
    expected = {"verdict": verdict, "profile": PROFILES[host], "sample_size": n, **(fields or {})}
    return Scenario(name, document, expected, host == "generic")


def scenarios():
    for mode, verdict in (("synthetic", "test_further"), ("replay", "test_further"),
                          ("shadow", "recommend_review"), ("observed", "recommend_review")):
        yield scenario(f"bi-{mode}", "bi", 10, 20, verdict, mode=mode)

    yield scenario("cto-exact-five-percent", "cto", 20, 21, "recommend_review", fields={"decision.relative_gain": 0.05})
    yield scenario("cto-high-baseline-below-threshold", "cto", 29, 30, "reject")
    yield scenario("cto-zero-baseline-success", "cto", 0, 10, "recommend_review", fields={"decision.relative_gain": None})
    for name, shared in (("retained-old-successes", 12), ("lost-old-successes", 0)):
        yield scenario(name, "cto", 12, 18, "recommend_review", shared=shared, fields={
            "paired.both_passed": shared, "paired.improved": 18 - shared,
            "paired.regressed": 12 - shared, "paired.both_failed": shared,
        })

    for unit, positive_cost in (("dollars", 0.01), ("cents", 1)):
        case = scenario(f"zero-cost-to-paid-{unit}", "cto", 15, 16, "reject")
        for row in case.document["pairs"]:
            row["baseline"]["cost"] = 0
            row["candidate"]["cost"] = positive_cost
        yield case

    case = scenario("missing-observation", "cto", 12, 18, "insufficient_evidence")
    case.document["pairs"][0]["candidate"]["cost"] = None
    yield case
    case = scenario("contract-failure-even-with-missing-cost", "cto", 0, 1, "reject", n=1)
    case.document["pairs"][0]["candidate"].update(cost=None, contract_passed=False)
    yield case
    case = scenario("policy-violation", "bi", 10, 20, "reject")
    case.document["pairs"][0]["candidate"]["policy_violations"] = 1
    yield case

    yield scenario("custom-profile-passes", "generic", 10, 20, "test_further", mode="synthetic")
    for metric, value in (("coverage", 0.9), ("transfer_count", 2)):
        case = scenario(f"custom-guard-{metric}", "generic", 10, 20, "reject")
        for row in case.document["pairs"]:
            row["candidate"][metric] = value
        yield case


def invoke(action, document, profile_file=None):
    command = [sys.executable, "-m", "perfit_rsi.cli", action]
    if profile_file:
        command.extend(["--profiles", str(profile_file)])
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH")]))
    result = subprocess.run(command + ["-"], input=json.dumps(document), capture_output=True,
                            text=True, timeout=15, check=True, env=env)
    return json.loads(result.stdout)


def run_case(case, profile_file):
    record = {"name": case.name, "expected": case.expected}
    try:
        output = invoke("evaluate", case.document, profile_file if case.custom_profile else None)
        actual = {}
        for key in case.expected:
            value = output
            for part in key.split("."):
                value = value[part]
            actual[key] = value
        record.update(actual=actual, passed=(actual == case.expected))
    except subprocess.CalledProcessError as exc:
        record.update(passed=False, error=f"CLI exit {exc.returncode}: {exc.stderr.strip()}")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        record.update(passed=False, error=str(exc))
    return record


def confirm_study():
    """Submit a winning candidate, then check it on two distinct fresh outcomes."""
    development = scenario("dev", "cto", 0, 30, "test_further", mode="synthetic").document
    cases = sorted([[f"confirm-case-{index}", f"confirm-snapshot-{index}"] for index in range(30)])
    signature = hashlib.sha256(json.dumps(cases, separators=(",", ":")).encode()).hexdigest()
    study = {"schema": "perfit-rsi-study/v1", "study_id": "fixture", "budget_id": "equal",
             "cost_unit": "tokens", "acceptance_contract": "independent-check", "development": [development],
             "confirmation_cases_sha256": signature}
    expected = {"selected": "candidate", "selection": "awaiting_confirmation",
                "fresh_improvement": "recommend_review", "fresh_regression": "reject"}
    record = {"name": "study-independent-confirmation", "expected": expected}
    try:
        selection = invoke("study", study)
        actual = {"selected": selection["selected_version"], "selection": selection["status"]}
        study["selection_sha256"] = selection["selection_sha256"]
        for name, before, after in (("fresh_improvement", 0, 30), ("fresh_regression", 30, 0)):
            confirmation = scenario(name, "cto", before, after, expected[name]).document
            for row in confirmation["pairs"]:
                for key in ("case_id", "snapshot_id"):
                    row[key] = "confirm-" + row[key]
                for arm in ("baseline", "candidate"):
                    row[arm]["evidence_id"] = name + "-" + row[arm]["evidence_id"]
            study["confirmation"] = confirmation
            actual[name] = invoke("study", study)["status"]
        record.update(actual=actual, passed=(actual == expected))
    except subprocess.CalledProcessError as exc:
        record.update(passed=False, error=f"CLI exit {exc.returncode}: {exc.stderr.strip()}")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        record.update(passed=False, error=str(exc))
    return record


def main():
    with TemporaryDirectory(prefix="perfit-rsi-check-") as directory:
        profile_file = Path(directory) / "profiles.json"
        profile_file.write_text(json.dumps(ROUTING_MANIFEST), encoding="utf-8")
        checks = [run_case(case, profile_file) for case in scenarios()]
    checks.append(confirm_study())
    passed = sum(check["passed"] for check in checks)
    print(json.dumps({"schema": "perfit-rsi-self-evaluation/v1", "evidence": "synthetic",
                      "passed": passed, "total": len(checks), "checks": checks},
                     ensure_ascii=False, indent=2))
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

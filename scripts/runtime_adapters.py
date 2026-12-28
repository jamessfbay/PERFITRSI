"""Domain-only adapters for the local host. Each returns paired evaluator records."""
import sys
from pathlib import Path


def bi_decision(original, research, patch):
    if original["action"] != patch["only_action"] or not research:
        return original["stage"]
    questions = {q.strip().casefold() for q in research[0]["unknowns"] if q.strip()}
    if not questions:
        return original["stage"]
    previous = {q.strip().casefold() for q in research[1]["unknowns"]} if len(research) > 1 else set()
    exhausted = not research[0]["new_sources"]
    stop = exhausted and (patch["guard"] == "no_new_sources" or questions <= previous)
    return "validation" if stop else "research"


def bi_archive(checkout, patch):
    """Run the actual BI policy against the public, synthetic project fixtures."""
    sys.path.insert(0, str(Path(checkout).resolve() / "services/api"))
    from app.handoff_replay import FIXTURES, advise, next_action, project_view, read_cases
    rows = []
    for case in read_cases(FIXTURES / "handoff_holdout.json"):
        view = project_view(case)
        after = advise(view, "C", patch["guard"])
        original = next_action(**view)
        calculated = bi_decision(original, view["research"], patch)
        if original["action"] == "View progress":
            calculated = "wait"
        if calculated != after:
            raise ValueError("BI host and local handoff predictions differ")
        rows.append((case["project"], advise(view, "A"), after, case["expected"]))
    return rows


def repair_config(checkout, patch):
    """Apply only the bounded recovery setting to CTOLoopRust's example configuration."""
    import tomllib
    config = tomllib.loads((Path(checkout) / "config.example.toml").read_text())
    workflow = config["workflow"]
    if not workflow["looper"]["require_new_evidence"] or not patch["require_new_evidence"]:
        raise ValueError("repair requires new evidence")
    runtime = workflow.setdefault("runtime", {})
    before = runtime.get("max_recovery_attempts", 3)
    after = patch["max_recovery_attempts"]
    if not 0 < after < before <= 10:
        raise ValueError("repair patch must reduce the retry bound")
    runtime["max_recovery_attempts"] = after
    return config


def simulated_pairs(request, scenario, archive=None):
    action = request["action"]
    candidate = request["candidate"]
    patch = candidate["patch"]
    cto = request["profile"] == "ctoloop-repair/v1"
    if archive and not cto:
        rows = archive
    else:
        rows = []
        for index in range(40):
            if cto:
                # An independent verifier accepts a corrected plan when a stale retry is skipped.
                before = index < 20
                after = before or patch["max_recovery_attempts"] <= 2
                expected = True
            else:
                original = {"stage": "validation", "action": "Test with a customer"}
                history = [{"unknowns": ["public evidence?"], "new_sources": ["report"]}] if index >= 20 else []
                before = original["stage"]
                after = bi_decision(original, history, patch)
                expected = "research" if index >= 20 else "validation"
            if scenario == "regress" and index >= 20:
                expected = before
                if cto:
                    before, after, expected = True, False, True
            rows.append((str(index), before, after, expected))
    pairs = []
    for case, before, after, expected in rows:
        execution = request["job_id"] + "/" + case
        pair = {"case_id": case, "execution_id": execution, "snapshot_id": request["snapshot"]}
        for arm, value, version in (("baseline", before, request["baseline"]),
                                    ("candidate", after, candidate["version"])):
            obs = {"strategy_version": version, "evidence_id": execution + "/" + arm,
                   "contract_passed": True, "cost": 1, "policy_violations": 0}
            if archive:
                obs.update(cost=None, contract_passed=None, policy_violations=None)
            if cto:
                obs.update(accepted=value == expected, elapsed_ms=100, repair_attempts=1)
            else:
                obs.update(correct_handoff=value == expected,
                           missed_research=expected == "research" and value != expected)
            pair[arm] = obs
        pairs.append(pair)
    return pairs

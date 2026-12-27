"""Time continuous receipt aggregation, with all models and grading outside the timer."""
import hashlib
import json
import platform
import statistics
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fixtures(task_count, cap_count):
    roster = []
    results = {}
    for i in range(task_count):
        name = f"routing-{i}"
        roster.append({"id": name, "baseline": 4, "best": 12, "time_limit": 10000, "compute_limit": 10000})
        results[name] = [
            {
                "status": "scored", "raw": (i * 13 + r * 3) % 17 - 4,
                "time_used": (i * 373 + r * 2267) % 10417,
                "compute_used": (i * 881 + r * 637) % 10147,
            }
            for r in range(3)
        ]
    return {
        "schema": "perfit-rsi-heldout/v1", "metric": "gap_closed",
        "candidate": "routing", "split_id": "synthetic", "attempts_per_task": 3,
        "budget_bps": [i * 10000 // cap_count for i in range(1, cap_count + 1)],
        "tasks": roster, "results": results,
    }


def check_cli_output(result, workload):
    rows = result["budgets"]
    if [row["budget_bps"] for row in rows] != workload["budget_bps"]:
        raise AssertionError("CLI emitted the wrong budget grid")
    for row in (rows[0], rows[len(rows) // 2], rows[-1]):
        cap = row["budget_bps"]
        raw_sum = count = 0
        for attempts in workload["results"].values():
            for attempt in attempts:
                if max(attempt["time_used"], attempt["compute_used"]) <= cap:
                    raw_sum += attempt["raw"] - 4
                    count += 1
        expected = 100 * raw_sum / (8 * 3 * len(workload["tasks"]))
        if abs(row["score"] - expected) > 1e-10 or row["within_budget"] != count:
            raise AssertionError("CLI result differs from independent scan")


def main():
    metadata = subprocess.check_output(
        ["cargo", "build", "--release", "--locked", "--bin", "rsi", "--message-format=json"],
        cwd=ROOT, text=True,
    )
    binary = next(m["executable"] for m in map(json.loads, metadata.splitlines()) if m.get("executable"))
    output = subprocess.check_output(
        ["cargo", "test", "--release", "--locked", "--lib", "heldout::tests::benchmark_budget_sweeps",
         "--", "--ignored", "--nocapture"], cwd=ROOT, text=True,
    )
    report = json.loads(next(line for line in output.splitlines() if line.startswith('{"')))
    report.update({
        "schema": "perfit-heldout-benchmark/v1",
        "runtime": subprocess.check_output([binary, "--version"], text=True).strip(),
        "rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(),
        "machine": platform.machine(),
        "os": platform.platform(),
        "source_sha256": hashlib.sha256((ROOT / "src/heldout.rs").read_bytes()).hexdigest(),
        "scope": "Synthetic signed numeric scores from three scheduled attempts per task. Prepared timings "
                 "include indexing or sorting, scoring and allocation of output totals. JSON-to-JSON adds "
                 "strict parsing, validation, normalization and serialization within each timed iteration. "
                 "CLI additionally includes process startup and stdin/stdout. No agent, grader or GPU ran.",
    })
    for row in report["workloads"]:
        doc = fixtures(row["tasks"], row["caps"])
        payload = json.dumps(doc, separators=(",", ":")).encode()
        samples = []
        for i in range(report["warmups"] + report["measured"]):
            start = time.perf_counter_ns()
            data = subprocess.check_output([binary, "heldout", "-"], input=payload)
            elapsed = (time.perf_counter_ns() - start) / 1000
            if i >= report["warmups"]:
                samples.append(elapsed)
        check_cli_output(json.loads(data), doc)
        row["cli_median_us"] = statistics.median(samples)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

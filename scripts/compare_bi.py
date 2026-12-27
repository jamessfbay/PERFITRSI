"""Optional read-only parity check against the source BI rsi.py (no BI install)."""
import argparse
import importlib.util
import itertools
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from perfit_rsi.core import evaluate_candidate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, help="Trusted BI checkout's services/api/app/rsi.py")
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("bi_reference", args.source)
    original = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = original
    spec.loader.exec_module(original)
    baseline = dict(primary_metric=100, compute_cost=10, effective_results_per_cost=1)
    count = 0
    for n, gain, cost, latency, ok in itertools.product(
        (29, 30), (0, 4, 5, 10), (10, 12), (None, 0, 100, 104), (0, 1)
    ):
        candidate = dict(primary_metric=100 + gain, compute_cost=cost, effective_results_per_cost=1,
                         contract_pass_rate=ok, policy_violations=0, protected_metrics={"average_latency_seconds": latency})
        params = (baseline, candidate, {"average_latency_seconds": 100}, n)
        if asdict(original.evaluate_candidate(*params)) != asdict(evaluate_candidate(*params)):
            raise SystemExit(f"Parity mismatch at {params}")
        count += 1
    print(f"{count} aggregate decisions match BI (verdict, reasons and numeric deltas).")


if __name__ == "__main__":
    main()

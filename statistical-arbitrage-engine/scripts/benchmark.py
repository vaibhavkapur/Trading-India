"""Reproducible performance and numerical accuracy benchmark on synthetic fixtures."""

from __future__ import annotations

import argparse
import json
import platform
import time
from pathlib import Path

from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures
from stat_arb.config import ExecutionMode, RunConfig
from stat_arb.services.robustness import run_walk_forward_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark walk-forward runtime & beta accuracy")
    parser.add_argument("--fixture-dir", default="fixtures/synthetic_v1")
    parser.add_argument("--seed", type=int, default=20261128)
    args = parser.parse_args()

    fixture_dir = Path(args.fixture_dir)
    t_gen0 = time.perf_counter()
    manifest = generate_synthetic_fixtures(fixture_dir, seed=args.seed)
    gen_ms = round((time.perf_counter() - t_gen0) * 1000.0, 2)

    adapter = DuckDBFixtureAdapter(fixture_dir)
    try:
        cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=args.seed)
        t_run0 = time.perf_counter()
        result = run_walk_forward_pipeline(adapter, adapter, adapter, cfg)
        run_ms = round((time.perf_counter() - t_run0) * 1000.0, 2)
    finally:
        adapter.close()

    truth_betas = {
        item["pair_id"]: item["true_beta"]
        for item in manifest["ground_truth"]["cointegrated_pairs"]
    }
    accuracy_rows = []
    for fold_idx, fits in result.fits_by_fold.items():
        for fit in fits:
            if fit.pair_id in truth_betas:
                true_b = float(truth_betas[fit.pair_id])
                est_b = float(fit.hedge_ratio.beta)
                accuracy_rows.append(
                    {
                        "fold_index": fold_idx,
                        "pair_id": fit.pair_id,
                        "true_beta": true_b,
                        "estimated_beta": est_b,
                        "abs_beta_error": round(abs(est_b - true_b), 6),
                        "eg_pvalue": fit.eg_pvalue,
                        "adjusted_pvalue": fit.adjusted_pvalue,
                        "selected": fit.selected,
                    }
                )

    out = {
        "environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "workload": {
            "seed": args.seed,
            "trading_days": manifest["date_range"]["trading_days"],
            "folds": len(result.report.folds),
            "candidate_pairs_tested_total": result.report.observability["counts"].get(
                "candidate_pairs_tested", 0
            ),
        },
        "timings_ms": {
            "fixture_generation_ms": gen_ms,
            "walk_forward_pipeline_ms": run_ms,
            "stage_breakdown_ms": result.report.observability.get("timings_ms", {}),
        },
        "numerical_accuracy": accuracy_rows,
    }
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

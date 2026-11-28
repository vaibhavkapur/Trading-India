"""Generate machine-readable validation, numerical accuracy, and benchmark reports (`make report`)."""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from volatility_surface_engine.models import SVIParameters
from volatility_surface_engine.svi import svi_implied_vol

from india_vol_surface.config import EngineSettings
from india_vol_surface.domain.contracts import SCHEMA_VERSION, OptionRight
from india_vol_surface.domain.iv_solver import solve_single_iv
from india_vol_surface.domain.surface import VolatilitySurfaceModel
from india_vol_surface.errors import ExtrapolationRejectedError, InvalidPriceError
from india_vol_surface.services.engine import SurfaceEngineService


def run_validation_report(output_dir: Path, fixture_dir: Path) -> Dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    settings = EngineSettings(fixture_dir=fixture_dir, report_dir=output_dir)
    service = SurfaceEngineService(settings=settings)

    # 1. Known synthetic vol recovery check against ground_truth.json
    gt = json.loads((fixture_dir / "ground_truth.json").read_text(encoding="utf-8"))
    clean = service.build_from_fixture("clean")
    clean_bundle = service.export_bundle(clean.surface_id, output_dir, prefix="clean")
    clean_model = VolatilitySurfaceModel(clean)

    recovery_errors: List[float] = []
    heldout_errors: List[float] = []
    per_expiry_recovery: Dict[str, Any] = {}

    for fit in clean.fits:
        exp_key = fit.expiry_date.isoformat()
        gt_slice = gt["svi_by_expiry"][exp_key]
        gt_params = SVIParameters(
            a=gt_slice["a"],
            b=gt_slice["b"],
            rho=gt_slice["rho"],
            m=gt_slice["m"],
            sigma=gt_slice["sigma"],
        )
        t_y = fit.time_to_expiry_years
        # Check observed IV points
        slice_obs_errs = []
        for pt in fit.iv_points:
            true_iv = float(svi_implied_vol(np.array([pt.log_moneyness]), t_y, gt_params)[0])
            err = abs(pt.implied_vol - true_iv)
            slice_obs_errs.append(err)
            recovery_errors.append(err)
        # Check held-out interior log-moneyness grid
        heldout_k = np.linspace(fit.k_min + 0.005, fit.k_max - 0.005, 11)
        slice_hold_errs = []
        for k_val in heldout_k:
            true_iv = float(svi_implied_vol(np.array([float(k_val)]), t_y, gt_params)[0])
            q = clean_model.query(expiry_years=t_y, log_moneyness=float(k_val))
            err = abs(q.implied_vol - true_iv)
            slice_hold_errs.append(err)
            heldout_errors.append(err)
        per_expiry_recovery[exp_key] = {
            "max_iv_solve_error": max(slice_obs_errs),
            "max_heldout_fit_error": max(slice_hold_errs),
            "weighted_rmse_iv": fit.weighted_rmse_iv,
        }

    max_solve_err = max(recovery_errors)
    max_heldout_err = max(heldout_errors)
    vol_recovery_pass = max_solve_err < 5e-4 and max_heldout_err < 1e-3

    # 2. Invalid price rejection check
    invalid_price_rejected = False
    try:
        solve_single_iv(
            price=Decimal("5.00"),
            forward=Decimal("24500.00"),
            strike=Decimal("23300.00"),
            time_to_expiry=30.0 / 365.0,
            discount_factor=0.995,
            right=OptionRight.CE,
        )
    except InvalidPriceError:
        invalid_price_rejected = True

    # 3. No extrapolation without label check
    extrap_rejected_default = False
    try:
        clean_model.query(
            expiry_years=clean.fits[0].time_to_expiry_years,
            strike=Decimal("32000.00"),
            allow_extrapolation=False,
        )
    except ExtrapolationRejectedError:
        extrap_rejected_default = True

    extrap_labelled = clean_model.query(
        expiry_years=clean.fits[0].time_to_expiry_years,
        strike=Decimal("32000.00"),
        allow_extrapolation=True,
    )
    extrap_policy_pass = (
        extrap_rejected_default
        and extrap_labelled.extrapolated is True
        and "strike" in extrap_labelled.extrapolation_axes
        and extrap_labelled.extrapolation_warning is not None
    )

    # 4. Sparse expiry flagging check
    sparse = service.build_from_fixture("sparse")
    sparse_bundle = service.export_bundle(sparse.surface_id, output_dir, prefix="sparse")
    sparse_flagged_expiries = [
        sd.expiry_date.isoformat() for sd in sparse.sparse_diagnostics if sd.is_sparse
    ]
    sparse_pass = sparse.has_sparse_expiries and "2027-01-28" in sparse_flagged_expiries

    # 5. Arbitrage violations reported instead of hidden
    arb = service.build_from_fixture("arbitrage")
    arb_bundle = service.export_bundle(arb.surface_id, output_dir, prefix="arbitrage")
    arb_violations = [d for d in arb.arbitrage_diagnostics if d.severity == "violation"]
    arb_kinds = sorted({d.kind.value for d in arb_violations})
    arb_pass = (
        arb.has_arbitrage_violations
        and not arb.is_arbitrage_free
        and len(arb_violations) >= 2
        and arb.rejected_quotes >= 3
    )

    # 6. Reproducible local benchmark (observed fixture latency, no invented production SLAs)
    bench_runs = 5
    timings_ms: List[float] = []
    for _ in range(bench_runs):
        t0 = time.perf_counter()
        service.build_from_fixture("clean")
        timings_ms.append((time.perf_counter() - t0) * 1000.0)

    report: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "execution_mode": settings.trading_mode.value,
        "broker_verification_status": "unverified_offline_fixture_only",
        "seed": settings.random_seed,
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "numpy_version": np.__version__,
        },
        "assumptions": clean.assumptions,
        "required_scenarios": {
            "known_synthetic_vol_recovered_within_tolerance": {
                "passed": vol_recovery_pass,
                "max_iv_solve_error_vol": max_solve_err,
                "max_heldout_fit_error_vol": max_heldout_err,
                "tolerance_solve_vol": 5e-4,
                "tolerance_heldout_vol": 1e-3,
                "per_expiry": per_expiry_recovery,
            },
            "invalid_price_rejected": {
                "passed": invalid_price_rejected and arb.rejected_quotes >= 3,
                "direct_solver_rejected": invalid_price_rejected,
                "arbitrage_fixture_rejection_counts": arb.rejection_counts,
            },
            "no_extrapolation_without_label": {
                "passed": extrap_policy_pass,
                "default_rejected": extrap_rejected_default,
                "opt_in_extrapolated_flag": extrap_labelled.extrapolated,
                "opt_in_axes": extrap_labelled.extrapolation_axes,
            },
            "sparse_expiry_flagged": {
                "passed": sparse_pass,
                "flagged_expiries": sparse_flagged_expiries,
                "sparse_diagnostics": [
                    sd.model_dump(mode="json") for sd in sparse.sparse_diagnostics
                ],
            },
            "detected_arbitrage_violations_reported": {
                "passed": arb_pass,
                "is_arbitrage_free": arb.is_arbitrage_free,
                "violation_count": len(arb_violations),
                "violation_kinds": arb_kinds,
                "min_butterfly_density": arb.min_butterfly_density,
                "min_calendar_variance_diff": arb.min_calendar_variance_diff,
            },
        },
        "benchmark": {
            "workload": "build_from_fixture(clean): 3 NSE:NIFTY expiries, full M1-M4 pipeline",
            "runs": bench_runs,
            "units": "milliseconds",
            "median_ms": round(statistics.median(timings_ms), 3),
            "min_ms": round(min(timings_ms), 3),
            "max_ms": round(max(timings_ms), 3),
            "note": "Observed local fixture baseline only; not a production SLA.",
        },
        "bundles": {
            "clean": clean_bundle,
            "arbitrage": arb_bundle,
            "sparse": sparse_bundle,
        },
        "all_required_scenarios_passed": all(
            [
                vol_recovery_pass,
                invalid_price_rejected and arb.rejected_quotes >= 3,
                extrap_policy_pass,
                sparse_pass,
                arb_pass,
            ]
        ),
    }

    report_json_path = output_dir / "validation_report.json"
    report_json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    md_lines = [
        "# Indian Volatility Surface Engine — Validation Report",
        "",
        f"- **Schema Version:** `{SCHEMA_VERSION}`",
        f"- **Execution Mode:** `{settings.trading_mode.value}` (offline synthetic fixtures)",
        "- **Live Broker Tests:** Unverified (offline fixture MVP; no broker credentials used)",
        f"- **Environment:** Python {sys.version.split()[0]} / NumPy {np.__version__} / {platform.platform()}",
        f"- **Seed:** `{settings.random_seed}`",
        "",
        "## Required Scenarios",
        "",
        "| Scenario | Status | Evidence |",
        "|---|---|---|",
        f"| Known synthetic vol recovered | {'PASS' if vol_recovery_pass else 'FAIL'} | max solve err={max_solve_err * 10000:.2f} bps, max held-out fit err={max_heldout_err * 10000:.2f} bps |",
        f"| Invalid price rejected | {'PASS' if invalid_price_rejected and arb.rejected_quotes >= 3 else 'FAIL'} | solver rejected intrinsic violation; {arb.rejected_quotes} fixture rejections ({arb.rejection_counts}) |",
        f"| No extrapolation without label | {'PASS' if extrap_policy_pass else 'FAIL'} | default rejected={extrap_rejected_default}; opt-in labelled extrapolated={extrap_labelled.extrapolated} ({extrap_labelled.extrapolation_axes}) |",
        f"| Sparse expiry flagged | {'PASS' if sparse_pass else 'FAIL'} | flagged={sparse_flagged_expiries} |",
        f"| Arbitrage violations reported | {'PASS' if arb_pass else 'FAIL'} | {len(arb_violations)} violations reported ({arb_kinds}) |",
        "",
        "## Local Fixture Timing Baseline",
        "",
        f"- Workload: `clean` fixture (3 NSE:NIFTY expiries, {clean.total_input_quotes} quotes, full M1-M4 pipeline)",
        f"- Runs: {bench_runs} | Median: **{report['benchmark']['median_ms']} ms** (min {report['benchmark']['min_ms']} ms, max {report['benchmark']['max_ms']} ms)",
        "",
        "## Reproduction Bundles",
        "",
        f"- Clean: `{clean_bundle['bundle_path']}` (SHA-256 `{clean_bundle['payload_sha256'][:16]}...`)",
        f"- Arbitrage: `{arb_bundle['bundle_path']}` (SHA-256 `{arb_bundle['payload_sha256'][:16]}...`)",
        f"- Sparse: `{sparse_bundle['bundle_path']}` (SHA-256 `{sparse_bundle['payload_sha256'][:16]}...`)",
    ]
    (output_dir / "validation_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    if not math.isfinite(max_solve_err) or not report["all_required_scenarios_passed"]:
        raise SystemExit("Validation report failed one or more required scenarios.")

    print(f"Validation report written to {report_json_path}")
    print(f"All required scenarios passed: {report['all_required_scenarios_passed']}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate validation report and reproduction bundles"
    )
    parser.add_argument("--out", type=Path, default=Path("reports"))
    parser.add_argument("--fixtures", type=Path, default=Path("fixtures/v1"))
    args = parser.parse_args()
    run_validation_report(args.out, args.fixtures)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

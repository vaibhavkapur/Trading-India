"""Command-line interface for demos, reproduction bundle exports, and the FastAPI server."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

import uvicorn

from india_vol_surface.config import EngineSettings
from india_vol_surface.domain.contracts import SmileModel
from india_vol_surface.errors import ExtrapolationRejectedError
from india_vol_surface.services.api import create_app
from india_vol_surface.services.engine import SurfaceEngineService


def _run_demo(service: SurfaceEngineService, output_dir: Path) -> int:
    """Walk through clean, arbitrage-violation, and sparse scenarios on synthetic NSE:NIFTY fixtures."""
    print("=== Indian Volatility Surface Engine — Offline Fixture Demo ===")
    print(f"Mode: {service.settings.trading_mode.value} | Fixtures: {service.settings.fixture_dir}")

    # 1. Clean NIFTY surface
    clean = service.build_from_fixture("clean")
    clean_bundle = service.export_bundle(clean.surface_id, output_dir, prefix="clean")
    print(f"\n[1] Clean NSE:NIFTY Surface ({clean.surface_id})")
    print(
        f"    As-Of (IST): {clean.as_of_ist} | Spot: {clean.spot} INR | "
        f"Quotes: {clean.accepted_quotes}/{clean.total_input_quotes} accepted"
    )
    print(
        f"    Overall weighted IV RMSE: {clean.overall_weighted_rmse_iv * 10000:.2f} bps | "
        f"Arbitrage-free: {clean.is_arbitrage_free} | Sparse expiries: {clean.has_sparse_expiries}"
    )
    for fit in clean.fits:
        print(
            f"    - Expiry {fit.expiry_date.isoformat()} ({fit.time_to_expiry_years * 365:.1f}d): "
            f"F={fit.forward} INR, model={fit.model.value}, quotes={fit.quote_count}, "
            f"RMSE={fit.weighted_rmse_iv * 10000:.2f} bps, sparse={fit.is_sparse}"
        )

    # Interior query vs rejected extrapolation vs explicitly labelled extrapolation
    mid_fit = clean.fits[1] if len(clean.fits) > 1 else clean.fits[0]
    interior = service.query_surface(
        clean.surface_id,
        expiry_years=mid_fit.time_to_expiry_years,
        strike=Decimal("24500.00"),
    )
    print(
        f"    Interior Query (K=24500, T={mid_fit.time_to_expiry_years * 365:.1f}d): "
        f"IV={interior.implied_vol * 100:.2f}%, extrapolated={interior.extrapolated}"
    )
    try:
        service.query_surface(
            clean.surface_id,
            expiry_years=mid_fit.time_to_expiry_years,
            strike=Decimal("31000.00"),
            allow_extrapolation=False,
        )
    except ExtrapolationRejectedError as exc:
        print(f"    Extrapolation Gate (default): REJECTED ({exc.code.value})")

    labelled = service.query_surface(
        clean.surface_id,
        expiry_years=mid_fit.time_to_expiry_years,
        strike=Decimal("31000.00"),
        allow_extrapolation=True,
    )
    print(
        f"    Extrapolation Opt-In (K=31000): IV={labelled.implied_vol * 100:.2f}%, "
        f"extrapolated={labelled.extrapolated}, axes={labelled.extrapolation_axes}"
    )
    print(f"    Bundle exported: {clean_bundle['bundle_path']}")

    # 2. Arbitrage-violation + invalid-price failure scenario
    arb = service.build_from_fixture("arbitrage")
    arb_bundle = service.export_bundle(arb.surface_id, output_dir, prefix="arbitrage")
    viols = [d for d in arb.arbitrage_diagnostics if d.severity == "violation"]
    print(f"\n[2] Failure Scenario — Arbitrage & Invalid Prices ({arb.surface_id})")
    print(
        f"    Rejected quotes: {arb.rejected_quotes} ({arb.rejection_counts}) | "
        f"Arbitrage-free: {arb.is_arbitrage_free} | Violations reported: {len(viols)}"
    )
    for d in viols[:5]:
        print(f"    - [{d.stage}/{d.kind.value}] {d.detail}")
    print(f"    Bundle exported: {arb_bundle['bundle_path']}")

    # 3. Sparse-expiry scenario
    sparse = service.build_from_fixture("sparse")
    sparse_bundle = service.export_bundle(sparse.surface_id, output_dir, prefix="sparse")
    print(f"\n[3] Failure Scenario — Sparse Expiry & Uncertainty ({sparse.surface_id})")
    for sd in sparse.sparse_diagnostics:
        print(
            f"    - Expiry {sd.expiry_date.isoformat()}: quotes={sd.quote_count}, "
            f"sparse={sd.is_sparse}, uncertainty={sd.uncertainty_level}, "
            f"ci95_max={sd.bootstrap_iv_ci95_halfwidth_max}"
        )
    print(f"    Bundle exported: {sparse_bundle['bundle_path']}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="india-vse",
        description="Indian Volatility Surface Engine CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the offline synthetic NSE:NIFTY demo")
    p_demo.add_argument("--out", type=Path, default=Path("reports/demo"))

    p_build = sub.add_parser("build", help="Build and export a surface from a fixture scenario")
    p_build.add_argument("--scenario", default="clean", choices=["clean", "arbitrage", "sparse"])
    p_build.add_argument("--model", default="svi", choices=["svi", "pchip"])
    p_build.add_argument("--out", type=Path, default=Path("reports"))

    p_serve = sub.add_parser("serve", help="Run the read-only FastAPI server")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    args = parser.parse_args(argv)
    settings = EngineSettings.from_env()
    service = SurfaceEngineService(settings=settings)

    if args.command == "demo":
        return _run_demo(service, args.out)

    if args.command == "build":
        res = service.build_from_fixture(
            scenario=args.scenario,
            preferred_model=SmileModel(args.model),
        )
        exported = service.export_bundle(res.surface_id, args.out, prefix=args.scenario)
        print(json.dumps(exported, indent=2, sort_keys=True))
        return 0

    if args.command == "serve":
        app = create_app(settings=settings, service=service)
        uvicorn.run(
            app,
            host=args.host or settings.host,
            port=args.port or settings.port,
            log_level=settings.log_level.lower(),
        )
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

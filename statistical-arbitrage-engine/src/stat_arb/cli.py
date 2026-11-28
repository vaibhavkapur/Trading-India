"""Command-line interface for the Nifty Statistical Arbitrage Engine."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

from stat_arb import SCHEMA_VERSION, __version__
from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures
from stat_arb.config import (
    BacktestConfig,
    BorrowPolicy,
    CointegrationConfig,
    ExecutionMode,
    MultipleTestingMethod,
    RunConfig,
)
from stat_arb.errors import StatArbError
from stat_arb.services.reporting import (
    export_report_json,
    format_text_summary,
    persist_run_to_duckdb,
)
from stat_arb.services.robustness import run_walk_forward_pipeline


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stat-arb",
        description="Nifty Statistical Arbitrage Engine (offline synthetic research & paper simulation)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser(
        "generate-fixtures", help="Generate deterministic synthetic NSE fixtures"
    )
    p_gen.add_argument("--output-dir", default="fixtures/synthetic_v1")
    p_gen.add_argument("--seed", type=int, default=20261128)
    p_gen.add_argument("--trading-days", type=int, default=420)

    p_rep = sub.add_parser(
        "report", help="Run walk-forward pipeline and export JSON + DuckDB report"
    )
    p_rep.add_argument("--fixture-dir", default="fixtures/synthetic_v1")
    p_rep.add_argument("--output", default="reports/robustness_report.json")
    p_rep.add_argument("--duckdb-path", default="reports/stat_arb_runs.duckdb")
    p_rep.add_argument(
        "--borrow-policy", choices=["strict_block", "flag_hypothetical"], default="strict_block"
    )
    p_rep.add_argument(
        "--mt-method", choices=["benjamini_hochberg", "bonferroni"], default="benjamini_hochberg"
    )
    p_rep.add_argument("--alpha", type=float, default=0.05)
    p_rep.add_argument("--seed", type=int, default=20261128)

    p_health = sub.add_parser("health", help="Emit JSON health & fixture readiness status")
    p_health.add_argument("--fixture-dir", default="fixtures/synthetic_v1")

    return parser


def _cmd_generate_fixtures(args: argparse.Namespace) -> int:
    manifest = generate_synthetic_fixtures(
        output_dir=Path(args.output_dir),
        seed=args.seed,
        num_trading_days=args.trading_days,
    )
    print(
        json.dumps(
            {
                "status": "ok",
                "output_dir": args.output_dir,
                "seed": manifest["seed"],
                "date_range": manifest["date_range"],
                "files": manifest["files"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    mode_str = os.environ.get("TRADING_MODE", "fixture")
    mode = ExecutionMode(mode_str)
    cfg = RunConfig(
        mode=mode,
        seed=args.seed,
        cointegration=CointegrationConfig(
            alpha=args.alpha,
            multiple_testing=MultipleTestingMethod(args.mt_method),
        ),
        backtest=BacktestConfig(
            borrow_policy=BorrowPolicy(args.borrow_policy),
        ),
    )
    adapter = DuckDBFixtureAdapter(Path(args.fixture_dir))
    try:
        result = run_walk_forward_pipeline(adapter, adapter, adapter, cfg)
    finally:
        adapter.close()

    out_path = export_report_json(result, Path(args.output))
    if args.duckdb_path:
        persist_run_to_duckdb(result, Path(args.duckdb_path))
    print(format_text_summary(result, out_path))
    return 0


def _cmd_health(args: argparse.Namespace) -> int:
    fixture_dir = Path(args.fixture_dir)
    status = "healthy"
    details: dict[str, object] = {
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "trading_mode": os.environ.get("TRADING_MODE", "fixture"),
        "fixture_dir": str(fixture_dir),
    }
    try:
        adapter = DuckDBFixtureAdapter(fixture_dir)
        meta = adapter.get_source_metadata()
        adapter.close()
        details["fixture_ready"] = True
        details["date_range"] = meta.get("date_range", {})
    except StatArbError as exc:
        status = "degraded"
        details["fixture_ready"] = False
        details["error"] = exc.to_dict()

    print(json.dumps({"status": status, "details": details}, indent=2, sort_keys=True))
    return 0 if status == "healthy" else 1


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=os.environ.get("STAT_ARB_LOG_LEVEL", "WARNING"))
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "generate-fixtures":
            return _cmd_generate_fixtures(args)
        if args.command == "report":
            return _cmd_report(args)
        if args.command == "health":
            return _cmd_health(args)
        return 2
    except StatArbError as exc:
        print(json.dumps({"status": "error", "error": exc.to_dict()}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

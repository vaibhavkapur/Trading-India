"""Command-line entry point: ``python -m factor_engine <command>``.

Commands: ``generate-fixtures``, ``health``, ``demo``, ``report``, ``status``, ``assumptions``.
Exit codes: 0 success; 2 a scenario check or failure scenario did not hold; 3 no status
recorded; 4 last run did not succeed; 10-20 an ``EngineError`` category (see ``errors.py``);
1 an unexpected failure; 130 cancelled.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import sys
import time
import traceback
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import duckdb
import numpy as np
import polars as pl

from factor_engine import __version__
from factor_engine.adapters.fixture_generator import FixtureSpec, generate_tables, write_fixtures
from factor_engine.adapters.fixture_io import canonical_sha256
from factor_engine.adapters.fixture_provider import load_manifest
from factor_engine.assumptions import render_markdown as render_assumptions
from factor_engine.config import EngineConfig, Settings
from factor_engine.domain.money import paise_to_inr
from factor_engine.errors import EngineError
from factor_engine.observability import (
    STATE_CANCELLED,
    STATE_FAILED,
    STATE_SUCCEEDED,
    Deadline,
    JobStatus,
    Metrics,
    configure_logging,
    log_event,
)
from factor_engine.services.failure_scenarios import run_failure_scenarios
from factor_engine.services.pipeline import build_context, resolve_fixtures_dir, run_variants
from factor_engine.services.reporting import METADATA_FILE, build_report, write_outputs
from factor_engine.services.walkforward import BASELINE

EXIT_OK = 0
EXIT_UNEXPECTED = 1
EXIT_CHECK_FAILED = 2
EXIT_NO_STATUS = 3
EXIT_LAST_RUN_NOT_OK = 4
EXIT_CANCELLED = 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factor-engine", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", help="path to the TOML configuration (env FACTOR_ENGINE_CONFIG)")
        p.add_argument("--fixtures-dir", help="fixture directory (env FACTOR_ENGINE_FIXTURES_DIR)")
        p.add_argument("--output-dir", help="report directory (env FACTOR_ENGINE_OUTPUT_DIR)")

    gen = sub.add_parser("generate-fixtures", help="write the synthetic dataset")
    gen.add_argument("--out", default="fixtures/synthetic_v1")
    gen.add_argument(
        "--check",
        action="store_true",
        help="regenerate in memory and compare with the manifest instead of writing",
    )
    common(sub.add_parser("health", help="validate settings, configuration and inputs"))
    for name, text in (
        ("demo", "run the pipeline and print a milestone walk-through"),
        ("report", "run the pipeline and export machine-readable results"),
    ):
        run = sub.add_parser(name, help=text)
        common(run)
        run.add_argument("--deadline-seconds", type=float, help="stop cleanly after this long")
    common(sub.add_parser("status", help="show the status of the last report run"))
    doc = sub.add_parser("assumptions", help="print, write or check docs/assumptions.md")
    doc.add_argument("--write", metavar="PATH")
    doc.add_argument("--check", metavar="PATH")
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env(os.environ)
    overrides = {
        "config_path": getattr(args, "config", None),
        "fixtures_dir": getattr(args, "fixtures_dir", None),
        "output_dir": getattr(args, "output_dir", None),
    }
    return replace(settings, **{k: v for k, v in overrides.items() if v})


def _emit(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _environment() -> Dict[str, str]:
    return {
        "engine": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "numpy": np.__version__,
        "polars": pl.__version__,
        "duckdb": duckdb.__version__,
    }


# --- commands ----------------------------------------------------------------------------------


def cmd_generate_fixtures(args: argparse.Namespace) -> int:
    out = Path(args.out)
    if not args.check:
        manifest = write_fixtures(out)
        _emit({"written": str(out), "dataset_id": manifest["dataset_id"], **manifest["coverage"]})
        return EXIT_OK
    manifest = load_manifest(out)
    tables, _ = generate_tables(FixtureSpec(seed=manifest["generator"]["seed"]))
    mismatched = sorted(
        name
        for name, frame in tables.items()
        if canonical_sha256(name, frame) != manifest["tables"][name]["content_sha256"]
    )
    _emit(
        {"dataset_id": manifest["dataset_id"], "reproduced": not mismatched, "differs": mismatched}
    )
    return EXIT_OK if not mismatched else EXIT_CHECK_FAILED


def cmd_health(args: argparse.Namespace) -> int:
    settings = _settings(args)
    config = EngineConfig.from_file(Path(settings.config_path))
    context = build_context(settings, config)
    _emit(
        {
            "status": "ok",
            "trading_mode": settings.trading_mode,
            "config_path": settings.config_path,
            "config_sha256": config.sha256(),
            "fixtures_dir": str(resolve_fixtures_dir(settings, config)),
            "dataset_id": context.provider.dataset_id,
            "capabilities": sorted(c.value for c in context.provider.capabilities()),
            "data_quality": context.data_quality,
            "network_access": "none (fixture mode)",
        }
    )
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    settings = _settings(args)
    status = JobStatus.read(Path(settings.output_dir))
    if status is None:
        _emit({"state": "unknown", "detail": f"no status file in {settings.output_dir}"})
        return EXIT_NO_STATUS
    _emit(status)
    return EXIT_OK if status.get("state") == STATE_SUCCEEDED else EXIT_LAST_RUN_NOT_OK


def cmd_assumptions(args: argparse.Namespace) -> int:
    text = render_assumptions()
    if args.write:
        Path(args.write).write_text(text, encoding="utf-8")
        return EXIT_OK
    if args.check:
        current = Path(args.check).read_text(encoding="utf-8") if Path(args.check).is_file() else ""
        if current != text:
            print(f"{args.check} is out of date; run `make assumptions`", file=sys.stderr)
            return EXIT_CHECK_FAILED
        return EXIT_OK
    print(text, end="")
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    """Shared body of ``demo`` (prints) and ``report`` (exports)."""
    exporting = args.command == "report"
    run_id = uuid.uuid4().hex[:12]
    started_at = datetime.now(timezone.utc)
    clock = time.perf_counter()
    try:
        settings = _settings(args)
    except EngineError as error:
        # Refused before anything ran (for example an unimplemented TRADING_MODE). Record
        # it, so `status` does not keep showing an earlier success.
        if exporting:
            hint = args.output_dir or os.environ.get("FACTOR_ENGINE_OUTPUT_DIR")
            JobStatus(Path(hint or Settings.output_dir), run_id, args.command).fail(error.to_dict())
        raise
    configure_logging(settings.log_level, run_id)
    output_dir = Path(settings.output_dir)
    status = JobStatus(output_dir, run_id, args.command) if exporting else None
    metrics = Metrics()
    log_event("run_started", command=args.command, trading_mode=settings.trading_mode)
    try:
        config = EngineConfig.from_file(Path(settings.config_path))
        deadline = Deadline(args.deadline_seconds)
        context = build_context(settings, config, metrics)
        runs = run_variants(context, deadline)
        with metrics.timer("stage.failure_scenarios"):
            failures = run_failure_scenarios(context)
        with metrics.timer("stage.report"):
            report = build_report(context, runs, failures)
        failed = [c["id"] for c in report["scenario_checks"] if not c["passed"]]
        failed += [f["scenario"] for f in failures if not f["passed"]]
        metrics.count("checks.failed", len(failed))
        metrics.count("checks.total", len(report["scenario_checks"]) + len(failures))
        if exporting:
            metadata = {
                "run_id": run_id,
                "command": args.command,
                "started_at": started_at.isoformat(timespec="seconds"),
                "duration_seconds": round(time.perf_counter() - clock, 3),
                "environment": _environment(),
                "workload": {
                    "dataset_id": context.provider.dataset_id,
                    "seed": context.provider.manifest["generator"]["seed"],
                    "simulations": len(runs),
                    **context.data_quality,
                },
                "metrics": metrics.to_dict(),
                "failed_checks": failed,
            }
            files = write_outputs(output_dir, context, runs, report, metadata)
            assert status is not None  # noqa: S101 - set whenever exporting
            if failed:
                status.fail(
                    {
                        "code": "CHECKS_FAILED",
                        "message": "outputs were written but a scenario check did not hold",
                        "details": {"failed_checks": failed, "outputs": files},
                    }
                )
            else:
                status.succeed(files)
            _emit(
                {
                    "state": STATE_SUCCEEDED if not failed else STATE_FAILED,
                    "output_dir": str(output_dir),
                    "files": files,
                    "report_id": report["report_id"],
                    "summary": report["summary"],
                    "failed_checks": failed,
                    "run_metadata": str(output_dir / METADATA_FILE),
                }
            )
        else:
            print(render_demo(report))
        log_event("run_finished", failed_checks=len(failed))
        return EXIT_OK if not failed else EXIT_CHECK_FAILED
    except EngineError as error:
        metrics.count(f"failures.{error.code.value}")
        log_event("run_failed", level=logging.ERROR, **error.to_dict())
        if status is not None:
            status.fail(error.to_dict())
        print(json.dumps({"error": error.to_dict()}, indent=2, sort_keys=True), file=sys.stderr)
        return error.exit_code
    except KeyboardInterrupt:
        if status is not None:
            status.fail({"code": "CANCELLED", "message": "interrupted"}, STATE_CANCELLED)
        return EXIT_CANCELLED
    except Exception as error:
        log_event("run_failed", level=logging.ERROR, code="INTERNAL_ERROR")
        if status is not None:
            status.fail({"code": "INTERNAL_ERROR", "message": type(error).__name__})
        traceback.print_exc()
        return EXIT_UNEXPECTED


# --- demo text ---------------------------------------------------------------------------------


def _pct(value: Optional[float], digits: int = 2) -> str:
    return "n/a" if value is None else f"{value * 100:.{digits}f}%"


def _ppm(value: int) -> str:
    return f"{value / 10_000:.2f}%"


def render_demo(report: Dict[str, Any]) -> str:
    milestones = report["milestones"]
    m1 = milestones["M1_factor_formulas_lags_eligibility"]
    m2 = milestones["M2_winsorisation_missing_values_sector_ranking"]
    m3 = milestones["M3_constrained_portfolio_turnover_control"]
    m4 = milestones["M4_rebalance_costs_benchmarks"]
    perf, summary = report["performance"], report["summary"]
    out: List[str] = [
        "Indian factor investing engine - fixture demo",
        "=" * 46,
        report["disclaimer"],
        "",
        f"Dataset {report['dataset']['dataset_id']} (synthetic, seed "
        f"{report['dataset']['generator']['seed']}), "
        f"{report['data_quality']['instruments']} instruments, "
        f"{report['data_quality']['sessions']} sessions.",
        f"Simulated {summary['period']['start']} to {summary['period']['end']}: "
        f"{summary['rebalances']} monthly rebalances.",
        "",
        f"[M1] Factor formulas, publication lags, eligibility - signal date {m1['signal_date']}",
        f"  Baseline: {m1['baseline']}.",
        f"  Eligible: {m1['universe']['eligible']} of {m1['universe']['instruments']}; "
        f"excluded by reason: {m1['universe']['excluded_by_reason']}",
    ]
    for factor_id, cover in m1["observation_coverage"].items():
        out.append(
            f"  {factor_id:<18} ok={cover['ok']:<3} missing={cover['missing_by_reason'] or '{}'}"
        )
    withheld = m1["fundamentals_withheld_by_point_in_time_rule"]
    ey = m1["earnings_yield_vs_baseline"]
    out += [
        f"  Point-in-time rule withheld {withheld['not_yet_released']} unreleased fundamentals "
        f"rows and {withheld['restatements_without_release_time']} undatable restatements; "
        f"{withheld['release_time_estimated']} rows used the fallback lag.",
        f"  Earnings yield differs from the look-ahead baseline for "
        f"{ey['instruments_with_a_different_value']} instruments, e.g.:",
    ]
    for row in ey["largest_differences"][:3]:
        pit, naive = row["point_in_time"], row["lookahead_baseline"]
        out.append(
            f"    {row['instrument_id']}: point-in-time "
            f"{'missing' if pit is None else f'{pit:.4f}'} vs look-ahead "
            f"{'missing' if naive is None else f'{naive:.4f}'}"
        )
    policy = m2["missing_value_policy"]
    out += [
        "",
        f"[M2] Winsorisation, missing values, sector-aware ranking - {m2['signal_date']}",
        f"  Baseline: {m2['baseline']}.",
        f"  Top {m2['top_n']} overlap with baseline: {m2['top_n_overlap']}; rank correlation "
        f"{m2['rank_correlation_with_baseline']:.3f}.",
        f"  Top-{m2['top_n']} sector counts, baseline:  {m2['top_n_sector_counts']['baseline']}",
        f"  Top-{m2['top_n']} sector counts, this stage: "
        f"{m2['top_n_sector_counts']['this_milestone']}",
        f"  Ranked {policy['ranked']} ({policy['ranked_with_an_imputed_group']} with an imputed "
        f"group); unranked for insufficient coverage: {policy['unranked_insufficient_coverage']}.",
    ]
    before, after = m3["baseline_portfolio"], m3["this_milestone_portfolio"]
    across = m3["across_all_rebalances"]
    out += [
        "",
        f"[M3] Long-only caps and turnover control - {m3['signal_date']}",
        f"  Baseline: {m3['baseline']}.",
        f"  Max name weight:   baseline {_ppm(before['max_name_weight_ppm'])} -> "
        f"{_ppm(after['max_name_weight_ppm'])} (cap {_ppm(m3['constraints']['name_cap_ppm'])})",
        f"  Max sector weight: baseline {_ppm(before['max_sector_weight_ppm'])} -> "
        f"{_ppm(after['max_sector_weight_ppm'])} (cap {_ppm(m3['constraints']['sector_cap_ppm'])})",
        f"  Planned turnover:  baseline {_pct(before['planned_turnover'])} -> "
        f"{_pct(after['planned_turnover'])} (cap {_ppm(m3['constraints']['turnover_cap_ppm'])})",
        f"  Weights + cash = {after['total_ppm']} ppm.",
        f"  Over {across['rebalances']} rebalances: name cap binding in "
        f"{across['with_a_name_at_cap']}, sector cap in {across['with_a_sector_at_cap']}, "
        f"turnover cap in {across['turnover_cap_binding']} "
        f"(relaxed for hard caps in {across['turnover_cap_relaxed_for_hard_caps']}).",
    ]
    costs = m4["costs"]
    out += [
        "",
        "[M4] Rebalance simulation with costs and benchmarks",
        f"  Baseline: {m4['baseline']}.",
        f"  Total return: gross {_pct(m4['total_return']['gross_of_costs'])} -> net "
        f"{_pct(m4['total_return']['net_of_costs'])} "
        f"(given up to costs: {_pct(m4['return_given_up_to_costs'])} of initial capital).",
        f"  Costs INR {paise_to_inr(costs['total_cost_paise'])} on {costs['trades']} trades; "
        f"mean one-way turnover {_pct(costs['mean_one_way_turnover_after_funding'])}.",
        f"  Benchmark {perf['benchmark']['benchmark_id']} (synthetic): "
        f"{_pct(perf['benchmark']['total_return'])}; equal-weight universe (gross): "
        f"{_pct(perf['equal_weight_universe_gross']['total_return'])}.",
        f"  Net vs benchmark: active {_pct(perf['relative_to_benchmark']['active_total_return'])}, "
        f"max drawdown {_pct(perf['strategy_net_of_costs']['max_drawdown']['depth'])} vs "
        f"{_pct(perf['benchmark']['max_drawdown']['depth'])}.",
        "",
        "[M5] Exposure, drawdown and sensitivity across walk-forward windows",
    ]
    for fold in report["walk_forward"]["folds"]:
        base = fold["test"][BASELINE]
        chosen = fold["test"][fold["selected_variant"]]
        out.append(
            f"  Fold {fold['fold']} test {fold['test_window']['start']}.."
            f"{fold['test_window']['end']}: "
            f"baseline {_pct(base['net_return'])} (benchmark {_pct(base['benchmark_return'])}, "
            f"max DD {_pct(base['max_drawdown'])}); selected in training "
            f"'{fold['selected_variant']}' -> {_pct(chosen['net_return'])}, rank "
            f"{fold['selected_rank_in_test']}/{fold['variants_compared']} in test"
        )
    exposure = report["exposure"]["full_period"]["active_factor_score"]
    out.append(
        "  Mean active factor exposure: "
        + ", ".join(f"{g} {row['mean']:+.2f}" for g, row in exposure.items())
    )
    out.append("  Sensitivity (full period, total return / max drawdown / mean turnover):")
    for name, row in report["sensitivity"].items():
        out.append(
            f"    {name:<20} {_pct(row['total_return']):>9} {_pct(row['max_drawdown']):>9} "
            f"{_pct(row['mean_one_way_turnover']):>8}"
        )
    out += ["", "Scenario checks"]
    for check in report["scenario_checks"]:
        out.append(f"  [{'PASS' if check['passed'] else 'FAIL'}] {check['requirement']}")
    out += ["", "Failure scenarios (each must be refused)"]
    for failure in report["failure_scenarios"]:
        out.append(
            f"  [{'PASS' if failure['passed'] else 'FAIL'}] {failure['scenario']} -> "
            f"{failure['observed_code']}"
        )
    out += ["", "Run `make report` for machine-readable results and assumptions."]
    return "\n".join(out)


COMMANDS = {
    "generate-fixtures": cmd_generate_fixtures,
    "health": cmd_health,
    "demo": cmd_run,
    "report": cmd_run,
    "status": cmd_status,
    "assumptions": cmd_assumptions,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except EngineError as error:
        print(json.dumps({"error": error.to_dict()}, indent=2, sort_keys=True), file=sys.stderr)
        return error.exit_code


if __name__ == "__main__":
    sys.exit(main())

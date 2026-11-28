"""Report assembly and export.

``report.json`` is deterministic: the same fixture, configuration and environment produce the
same bytes, so two runs can be compared with a checksum. Anything that varies between runs
(timestamps, durations, the correlation ID) goes to ``run_metadata.json`` instead.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import polars as pl

from factor_engine import __version__
from factor_engine.adapters.fixture_io import write_json_atomic
from factor_engine.assumptions import as_records
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import CONTRACT_SCHEMA_VERSION
from factor_engine.domain.costs import COST_COMPONENTS
from factor_engine.domain.money import paise_to_inr, stable_id
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services import evidence
from factor_engine.services.analytics import (
    exposure_snapshot,
    performance_stats,
    relative_stats,
    summarise_exposures,
)
from factor_engine.services.pipeline import (
    GROSS,
    Context,
    equal_weight_universe_nav,
    performance_series,
)
from factor_engine.services.simulation import SimulationResult
from factor_engine.services.walkforward import BASELINE, evaluate

REPORT_SCHEMA_VERSION = "1.0.0"
REPORT_FILE = "report.json"
SUMMARY_FILE = "report.md"
METADATA_FILE = "run_metadata.json"
DISCLAIMER = (
    "Research output on a synthetic dataset with planted factor premia. Simulated fills only; "
    "no orders were placed and no broker was contacted. Not investment advice and not evidence "
    "of profitability."
)


def build_report(
    context: Context,
    runs: Mapping[str, SimulationResult],
    failure_scenarios: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    config = context.config
    baseline = runs[BASELINE]
    levels = context.benchmark_levels
    dates, nav, benchmark = performance_series(baseline, levels)
    equal_weight = equal_weight_universe_nav(context, baseline)
    index = evidence.demo_index(baseline, config.report.demo_date)

    variant_navs: Dict[str, np.ndarray] = {}
    for name, run in runs.items():
        if name == GROSS:
            continue
        variant_dates, variant_nav, _ = performance_series(run, levels)
        if variant_dates != dates:
            raise EngineError(
                ErrorCode.CONFIG_INVALID,
                "sensitivity variants must keep the baseline's simulation calendar "
                "(do not override lags, factor windows or simulation dates)",
                {"variant": name},
            )
        variant_navs[name] = variant_nav
    walk_forward = evaluate(dates, variant_navs, benchmark, config.walk_forward)

    exposures = [exposure_snapshot(s, p) for s, p in zip(baseline.signals, baseline.portfolios)]
    execution_dates = [r.execution_date for r in baseline.rebalances]
    exposure_by_window = []
    for fold in walk_forward["folds"]:
        window = fold["test_window"]
        start, end = date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
        inside = [e for e, d in zip(exposures, execution_dates) if start <= d <= end]
        exposure_by_window.append(
            {"fold": fold["fold"], "test_window": window, **summarise_exposures(inside)}
        )

    overrides = {v.name: v.overrides for v in config.variants}
    sensitivity = {}
    for name in [BASELINE, *sorted(n for n in variant_navs if n != BASELINE)]:
        costs = evidence.cost_totals(runs[name])
        stats = performance_stats(variant_navs[name], dates)
        relative = relative_stats(variant_navs[name], benchmark)
        sensitivity[name] = {
            "overrides": overrides.get(name, {}),
            "total_return": stats["total_return"],
            "annualised_return": stats["annualised_return"],
            "annualised_volatility": stats["annualised_volatility"],
            "max_drawdown": stats["max_drawdown"]["depth"],
            "active_total_return": relative["active_total_return"],
            "information_ratio": relative["information_ratio"],
            "tracking_error": relative["tracking_error"],
            "mean_one_way_turnover": costs["mean_one_way_turnover_after_funding"],
            "total_cost_paise": costs["total_cost_paise"],
        }

    gross_dates, gross_nav, _ = performance_series(runs[GROSS], levels)
    benchmark_stats = performance_stats(benchmark, dates)
    strategy_stats = performance_stats(nav, dates)
    checks = evidence.scenario_checks(context, baseline, index)
    final_nav = baseline.nav["nav_paise"][-1]

    report: Dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "report_id": stable_id("rpt", context.provider.dataset_id, config.sha256(), __version__),
        "engine_version": __version__,
        "trading_mode": context.settings.trading_mode,
        "disclaimer": DISCLAIMER,
        "dataset": context.provider.describe(),
        "data_quality": context.data_quality,
        "config_sha256": config.sha256(),
        "config": config.to_dict(),
        "factor_definitions": [d.to_dict() for d in fd.DEFINITIONS],
        "assumptions": as_records(),
        "summary": {
            "period": {"start": dates[0].isoformat(), "end": dates[-1].isoformat()},
            "rebalances": len(baseline.rebalances),
            "initial_capital_inr": paise_to_inr(baseline.initial_capital_paise),
            "final_nav_inr": paise_to_inr(final_nav),
            "strategy_net_total_return": strategy_stats["total_return"],
            "benchmark_total_return": benchmark_stats["total_return"],
            "scenario_checks_passed": sum(1 for c in checks if c["passed"]),
            "scenario_checks_total": len(checks),
        },
        "milestones": {
            "M1_factor_formulas_lags_eligibility": evidence.m1_factors_and_eligibility(
                context, baseline.signals[index]
            ),
            "M2_winsorisation_missing_values_sector_ranking": evidence.m2_ranking(
                context, baseline.signals[index]
            ),
            "M3_constrained_portfolio_turnover_control": evidence.m3_portfolio(
                context, baseline, index
            ),
            "M4_rebalance_costs_benchmarks": evidence.m4_costs(runs),
            "M5_exposure_drawdown_sensitivity_walk_forward": {
                "baseline": "M4 full-period result, re-examined per walk-forward window and "
                "per configuration variant",
                "see": ["exposure", "drawdown", "walk_forward", "sensitivity"],
            },
        },
        "performance": {
            "strategy_net_of_costs": strategy_stats,
            "strategy_gross_of_costs": performance_stats(gross_nav, gross_dates),
            "benchmark": {"benchmark_id": config.data.benchmark_id, **benchmark_stats},
            "equal_weight_universe_gross": performance_stats(equal_weight, dates),
            "relative_to_benchmark": relative_stats(nav, benchmark),
            "relative_to_equal_weight_universe": relative_stats(nav, equal_weight),
        },
        "costs_and_turnover": evidence.cost_totals(baseline),
        "exposure": {
            "definition": "active = weight-averaged group score of holdings minus the "
            "equal-weighted universe mean; sector active = portfolio sector weight minus the "
            "sector's share of eligible names",
            "full_period": summarise_exposures(exposures),
            "by_test_window": exposure_by_window,
            "at_demo_date": exposures[index],
        },
        "drawdown": {
            "strategy_net_of_costs": strategy_stats["max_drawdown"],
            "benchmark": benchmark_stats["max_drawdown"],
            "by_test_window": [
                {
                    "fold": fold["fold"],
                    "test_window": fold["test_window"],
                    "strategy_max_drawdown": fold["test"][BASELINE]["max_drawdown"],
                }
                for fold in walk_forward["folds"]
            ],
        },
        "walk_forward": walk_forward,
        "sensitivity": sensitivity,
        "scenario_checks": checks,
        "failure_scenarios": failure_scenarios or [],
    }
    # Round-trip through JSON so the in-memory report is exactly what gets written, and so a
    # NaN or infinity anywhere fails here rather than producing an invalid document.
    document: Dict[str, Any] = json.loads(_dumps(report))
    return document


def _default(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _dumps(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, allow_nan=False, default=_default)


# --- tabular exports ---------------------------------------------------------------------------


def nav_table(context: Context, result: SimulationResult) -> pl.DataFrame:
    levels = context.benchmark_levels
    return result.nav.with_columns(
        pl.Series("benchmark_level", [levels[d] for d in result.nav["trade_date"].to_list()])
    )


def weights_table(result: SimulationResult) -> pl.DataFrame:
    rows = [
        (
            signal.signal_date,
            rebalance.execution_date,
            portfolio.portfolio_id,
            instrument,
            portfolio.sectors[instrument],
            weight,
        )
        for signal, portfolio, rebalance in zip(
            result.signals, result.portfolios, result.rebalances
        )
        for instrument, weight in portfolio.weights_ppm.items()
    ]
    return pl.DataFrame(
        rows,
        schema={
            "signal_date": pl.Date,
            "execution_date": pl.Date,
            "portfolio_id": pl.String,
            "instrument_id": pl.String,
            "sector": pl.String,
            "weight_ppm": pl.Int64,
        },
        orient="row",
    )


def trades_table(result: SimulationResult) -> pl.DataFrame:
    rows = [
        (
            rebalance.rebalance_id,
            rebalance.signal_date,
            rebalance.execution_date,
            trade.instrument_id,
            trade.side,
            trade.quantity,
            trade.price_paise,
            trade.notional_paise,
            *(trade.costs_paise[c] for c in COST_COMPONENTS),
            trade.total_cost_paise,
        )
        for rebalance in result.rebalances
        for trade in rebalance.trades
    ]
    schema: Dict[str, Any] = {
        "rebalance_id": pl.String,
        "signal_date": pl.Date,
        "execution_date": pl.Date,
        "instrument_id": pl.String,
        "side": pl.String,
        "quantity": pl.Int64,
        "price_paise": pl.Int64,
        "notional_paise": pl.Int64,
    }
    schema.update({f"{c}_paise": pl.Int64 for c in COST_COMPONENTS})
    schema["total_cost_paise"] = pl.Int64
    return pl.DataFrame(rows, schema=schema, orient="row")


def attribution_table(result: SimulationResult) -> pl.DataFrame:
    rows = [
        (
            a.attribution_id,
            a.period_start,
            a.period_end,
            sector,
            pnl,
            a.nav_start_paise,
            a.nav_end_paise,
            a.cost_paise,
            a.benchmark_return,
        )
        for a in result.attributions
        for sector, pnl in sorted(a.pnl_by_sector_paise.items())
    ]
    return pl.DataFrame(
        rows,
        schema={
            "attribution_id": pl.String,
            "period_start": pl.Date,
            "period_end": pl.Date,
            "sector": pl.String,
            "price_pnl_paise": pl.Int64,
            "nav_start_paise": pl.Int64,
            "nav_end_paise": pl.Int64,
            "opening_cost_paise": pl.Int64,
            "benchmark_return": pl.Float64,
        },
        orient="row",
    )


def observations_table(result: SimulationResult) -> pl.DataFrame:
    return pl.concat([s.observations.frame for s in result.signals])


def rankings_table(result: SimulationResult) -> pl.DataFrame:
    return pl.concat(
        [
            s.ranking.frame.with_columns(pl.lit(s.signal_date).alias("signal_date"))
            for s in result.signals
        ]
    )


def write_outputs(
    output_dir: Path,
    context: Context,
    runs: Mapping[str, SimulationResult],
    report: Dict[str, Any],
    metadata: Dict[str, Any],
) -> List[str]:
    """Write the report, its tables and the run metadata. Returns the file names written."""
    output_dir.mkdir(parents=True, exist_ok=True)
    baseline = runs[BASELINE]
    tables = {
        "nav.parquet": nav_table(context, baseline),
        "weights.parquet": weights_table(baseline),
        "trades.parquet": trades_table(baseline),
        "attribution.parquet": attribution_table(baseline),
        "factor_observations.parquet": observations_table(baseline),
        "rankings.parquet": rankings_table(baseline),
    }
    for name, frame in tables.items():
        frame.write_parquet(output_dir / name, compression="zstd")
    report_text = _dumps(report) + "\n"
    (output_dir / REPORT_FILE).write_text(report_text, encoding="utf-8")
    (output_dir / SUMMARY_FILE).write_text(render_markdown(report), encoding="utf-8")
    write_json_atomic(
        output_dir / METADATA_FILE,
        {
            **metadata,
            "report_sha256": hashlib.sha256(report_text.encode("utf-8")).hexdigest(),
            "table_rows": {name: frame.height for name, frame in tables.items()},
        },
    )
    return [REPORT_FILE, SUMMARY_FILE, METADATA_FILE, *tables]


# --- human-readable summary --------------------------------------------------------------------


def _pct(value: Optional[float], digits: int = 2) -> str:
    return "n/a" if value is None else f"{value * 100:.{digits}f}%"


def _num(value: Optional[float], digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_markdown(report: Dict[str, Any]) -> str:
    summary, perf = report["summary"], report["performance"]
    net, gross = perf["strategy_net_of_costs"], perf["strategy_gross_of_costs"]
    bench, equal = perf["benchmark"], perf["equal_weight_universe_gross"]
    rel = perf["relative_to_benchmark"]
    costs = report["costs_and_turnover"]
    lines = [
        "# Factor engine report",
        "",
        f"> {report['disclaimer']}",
        "",
        f"- Report ID: `{report['report_id']}` (schema {report['schema_version']})",
        f"- Dataset: `{report['dataset']['dataset_id']}` (synthetic, seed "
        f"{report['dataset']['generator']['seed']})",
        f"- Configuration SHA-256: `{report['config_sha256']}`",
        f"- Period: {summary['period']['start']} to {summary['period']['end']}, "
        f"{summary['rebalances']} monthly rebalances",
        f"- Capital: INR {summary['initial_capital_inr']} -> INR {summary['final_nav_inr']}",
        f"- Scenario checks passed: {summary['scenario_checks_passed']} of "
        f"{summary['scenario_checks_total']}",
        "",
        "## Performance",
        "",
        "| Series | Total return | Annualised | Volatility | Max drawdown |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, stats in (
        ("Strategy, net of costs", net),
        ("Strategy, gross of costs", gross),
        (f"Benchmark {bench['benchmark_id']} (synthetic)", bench),
        ("Equal-weight eligible universe, gross", equal),
    ):
        lines.append(
            f"| {label} | {_pct(stats['total_return'])} | {_pct(stats['annualised_return'])} | "
            f"{_pct(stats['annualised_volatility'])} | {_pct(stats['max_drawdown']['depth'])} |"
        )
    lines += [
        "",
        f"Against the benchmark: active total return {_pct(rel['active_total_return'])}, "
        f"tracking error {_pct(rel['tracking_error'])}, information ratio "
        f"{_num(rel['information_ratio'])}, beta {_num(rel['beta'])}.",
        "",
        "## Costs and turnover",
        "",
        f"- Total cost: INR {paise_to_inr(costs['total_cost_paise'])} over {costs['trades']} "
        f"simulated trades ({_num(costs['cost_bps_of_traded_notional'], 1)} bps of traded "
        "notional)",
        f"- Mean one-way turnover per rebalance after funding: "
        f"{_pct(costs['mean_one_way_turnover_after_funding'])}",
        "",
        "## Scenario checks",
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    lines += [
        f"| {c['requirement']} | {'PASS' if c['passed'] else 'FAIL'} |"
        for c in report["scenario_checks"]
    ]
    wf = report["walk_forward"]
    lines += [
        "",
        "## Walk-forward",
        "",
        f"Selection metric: `{wf['selection_metric']}`; train {wf['train_months']} months, "
        f"test {wf['test_months']} months.",
        "",
        "| Fold | Test window | Selected variant | Rank in test | Selected net | Baseline net "
        "| Benchmark | Baseline max DD |",
        "|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for fold in wf["folds"]:
        selected = fold["test"][fold["selected_variant"]]
        base = fold["test"][BASELINE]
        lines.append(
            f"| {fold['fold']} | {fold['test_window']['start']} to "
            f"{fold['test_window']['end']} | "
            f"`{fold['selected_variant']}` | {fold['selected_rank_in_test']} of "
            f"{fold['variants_compared']} | {_pct(selected['net_return'])} | "
            f"{_pct(base['net_return'])} | {_pct(base['benchmark_return'])} | "
            f"{_pct(base['max_drawdown'])} |"
        )
    stitched = wf["stitched_out_of_sample_return"]
    lines += [
        "",
        f"Stitched out-of-sample return: selected {_pct(stitched['selected'])}, baseline "
        f"{_pct(stitched[BASELINE])}, benchmark {_pct(stitched['benchmark'])}.",
        "",
        "## Sensitivity (full period)",
        "",
        "| Variant | Total return | Active vs benchmark | Info ratio | Max drawdown | "
        "Mean turnover | Cost (INR) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in report["sensitivity"].items():
        lines.append(
            f"| `{name}` | {_pct(row['total_return'])} | {_pct(row['active_total_return'])} | "
            f"{_num(row['information_ratio'])} | {_pct(row['max_drawdown'])} | "
            f"{_pct(row['mean_one_way_turnover'])} | {paise_to_inr(row['total_cost_paise'])} |"
        )
    exposure = report["exposure"]["full_period"]["active_factor_score"]
    lines += [
        "",
        "## Mean active factor exposure (group score units)",
        "",
        "| Factor group | Mean | Min | Max |",
        "|---|---:|---:|---:|",
    ]
    lines += [
        f"| {group} | {_num(row['mean'])} | {_num(row['min'])} | {_num(row['max'])} |"
        for group, row in exposure.items()
    ]
    if report["failure_scenarios"]:
        lines += [
            "",
            "## Failure scenarios",
            "",
            "| Scenario | Expected | Observed |",
            "|---|---|---|",
        ]
        lines += [
            f"| {s['scenario']} | `{s['expected_code']}` | `{s['observed_code']}` |"
            for s in report["failure_scenarios"]
        ]
    lines += ["", "Full detail, assumptions and factor definitions are in `report.json`.", ""]
    return "\n".join(lines)

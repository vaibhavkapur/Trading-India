"""Wiring: settings + configuration -> provider -> simulations.

This is the only module that chooses an adapter. Core services receive ports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import polars as pl

from factor_engine.adapters.cost_schedule import load_cost_schedule
from factor_engine.adapters.fixture_io import file_sha256
from factor_engine.adapters.fixture_provider import FixtureDataProvider
from factor_engine.config import MODE_FIXTURE, EngineConfig, Settings
from factor_engine.domain.costs import CostModel
from factor_engine.domain.ports import Capability, require_capabilities
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.observability import Deadline, Metrics, log_event
from factor_engine.services.market_data import PriceMatrix, TradingCalendar
from factor_engine.services.signals import SignalEngine
from factor_engine.services.simulation import SimulationResult, run_simulation
from factor_engine.services.walkforward import BASELINE

GROSS = "gross_of_costs"
REQUIRED_CAPABILITIES = (
    Capability.INSTRUMENTS,
    Capability.SESSIONS,
    Capability.DAILY_PRICES,
    Capability.PIT_FUNDAMENTALS,
    Capability.BENCHMARK_LEVELS,
)


@dataclass
class Context:
    """Validated inputs shared by every simulation in a run."""

    settings: Settings
    config: EngineConfig
    fixtures_dir: Path
    provider: FixtureDataProvider
    calendar: TradingCalendar
    prices: PriceMatrix
    instruments: pl.DataFrame
    benchmark_levels: Dict[date, float]
    cost_model: CostModel
    metrics: Metrics
    data_quality: Dict[str, Any]
    signal_cache: Dict[Any, Any] = field(default_factory=dict)


def resolve_fixtures_dir(settings: Settings, config: EngineConfig) -> Path:
    return Path(settings.fixtures_dir or config.data.fixtures_dir)


def build_context(
    settings: Settings, config: EngineConfig, metrics: Optional[Metrics] = None
) -> Context:
    metrics = metrics or Metrics()
    settings.validate()
    if settings.trading_mode != MODE_FIXTURE:  # validate() already fails closed; belt and braces
        raise EngineError(ErrorCode.MISSING_CAPABILITY, "only fixture mode is implemented")
    fixtures_dir = resolve_fixtures_dir(settings, config)

    with metrics.timer("stage.load_and_validate_inputs"):
        provider = FixtureDataProvider(fixtures_dir)
        require_capabilities(provider, REQUIRED_CAPABILITIES)
        instruments = provider.instruments()
        calendar = TradingCalendar(provider.sessions())
        price_frame = provider.prices()
        prices = PriceMatrix.build(price_frame, calendar, instruments["instrument_id"].to_list())
        benchmark = provider.benchmark_levels(config.data.benchmark_id)
        cost_path = fixtures_dir / config.data.cost_schedule_file
        cost_model = load_cost_schedule(cost_path)
        declared = provider.manifest.get("cost_schedule") or {}
        if declared.get("file") == config.data.cost_schedule_file and file_sha256(
            cost_path
        ) != declared.get("file_sha256"):
            raise EngineError(
                ErrorCode.INVALID_INPUT,
                "cost schedule does not match the hash recorded in the dataset manifest",
                {"path": str(cost_path)},
            )

    last_session = calendar.session(len(calendar) - 1)
    last_price: Optional[date] = max(price_frame["trade_date"].to_list(), default=None)
    last_benchmark: Optional[date] = max(benchmark["trade_date"].to_list(), default=None)
    for name, last in (("prices", last_price), ("benchmark", last_benchmark)):
        if last is None or last < last_session:
            raise EngineError(
                ErrorCode.STALE_INPUT,
                f"{name} end before the exchange calendar does",
                {"source": name, "last_date": str(last), "last_session": last_session.isoformat()},
            )
    levels = dict(zip(benchmark["trade_date"].to_list(), benchmark["level"].to_list()))
    missing_levels = [d for d in calendar.sessions if d not in levels]
    if missing_levels:
        raise EngineError(
            ErrorCode.INVALID_INPUT,
            "benchmark has no level on some exchange sessions",
            {"missing_sessions": len(missing_levels), "first": missing_levels[0].isoformat()},
        )

    coverage = price_frame.height / (len(calendar) * len(prices.instruments))
    data_quality: Dict[str, Any] = {
        "sessions": len(calendar),
        "instruments": len(prices.instruments),
        "price_rows": price_frame.height,
        "price_cell_coverage": coverage,
        "last_session": last_session.isoformat(),
        "last_price_date": str(last_price),
        "last_benchmark_date": str(last_benchmark),
    }
    metrics.gauge("source.price_cell_coverage", coverage)
    metrics.gauge("source.sessions", float(len(calendar)))
    log_event("inputs_validated", dataset_id=provider.dataset_id, **data_quality)
    return Context(
        settings=settings,
        config=config,
        fixtures_dir=fixtures_dir,
        provider=provider,
        calendar=calendar,
        prices=prices,
        instruments=instruments,
        benchmark_levels=levels,
        cost_model=cost_model,
        metrics=metrics,
        data_quality=data_quality,
    )


def signal_engine(context: Context, config: EngineConfig) -> SignalEngine:
    return SignalEngine(
        provider=context.provider,
        prices=context.prices,
        instruments=context.instruments,
        config=config,
        metrics=context.metrics,
        cache=context.signal_cache,
    )


def simulate(
    context: Context, config: EngineConfig, deadline: Optional[Deadline] = None
) -> SimulationResult:
    with context.metrics.timer("stage.simulation_total"):
        result = run_simulation(
            config=config,
            signal_engine=signal_engine(context, config),
            prices=context.prices,
            instruments=context.instruments,
            cost_model=context.cost_model.with_multiplier(
                config.simulation.cost_multiplier_decimal
            ),
            benchmark_levels=context.benchmark_levels,
            metrics=context.metrics,
            deadline=deadline,
        )
    context.metrics.count("simulations.completed")
    return result


def run_variants(
    context: Context, deadline: Optional[Deadline] = None, include_sensitivity: bool = True
) -> Dict[str, SimulationResult]:
    """Baseline, the gross-of-costs reference and (optionally) every sensitivity variant."""
    config = context.config
    runs: Dict[str, SimulationResult] = {BASELINE: simulate(context, config, deadline)}
    log_event("simulation_completed", variant=BASELINE)
    plan: List[Tuple[str, Dict[str, Any]]] = [(GROSS, {"simulation.cost_multiplier": "0"})]
    if include_sensitivity:
        plan += [(variant.name, variant.overrides) for variant in config.variants]
    for name, overrides in plan:
        if name in runs:
            raise EngineError(ErrorCode.CONFIG_INVALID, f"variant name '{name}' is reserved")
        runs[name] = simulate(context, config.with_overrides(overrides), deadline)
        log_event("simulation_completed", variant=name)
    return runs


def performance_series(
    result: SimulationResult, benchmark_levels: Dict[date, float]
) -> Tuple[List[date], np.ndarray, np.ndarray]:
    """NAV and benchmark from the first execution date, both starting before any cost.

    The first point is the pre-trade NAV on the first execution date (the initial capital),
    so the cost of the initial investment shows up in the first return.
    """
    frame = result.nav.filter(pl.col("trade_date") >= result.first_execution_date)
    dates: List[date] = frame["trade_date"].to_list()
    nav = frame["nav_paise"].to_numpy().astype(float)
    nav[0] = float(result.rebalances[0].nav_pre_paise)
    benchmark = np.array([benchmark_levels[d] for d in dates], dtype=float)
    return dates, nav, benchmark


def equal_weight_universe_nav(context: Context, result: SimulationResult) -> np.ndarray:
    """Gross, zero-cost reference: equal-weight the eligible universe at each execution date
    and hold to the next. Aligned with ``performance_series`` dates; starts at 1.0."""
    calendar, prices = context.calendar, context.prices
    column_of = {inst: col for col, inst in enumerate(prices.instruments)}
    start = calendar.index_of(result.first_execution_date)
    end = calendar.index_of(result.nav["trade_date"][-1])
    boundaries = [calendar.index_of(r.execution_date) for r in result.rebalances] + [end]
    series = np.ones(end - start + 1)
    level = 1.0
    for k, signal in enumerate(result.signals):
        lo, hi = boundaries[k], boundaries[k + 1]
        cols = [
            column_of[m]
            for m in signal.universe.members
            if prices.last_close_paise[lo, column_of[m]]
        ]
        if not cols or hi <= lo:
            series[lo - start : hi - start + 1] = level
            continue
        base = prices.last_close_paise[lo, cols].astype(float)
        growth = (prices.last_close_paise[lo : hi + 1][:, cols] / base).mean(axis=1)
        series[lo - start : hi - start + 1] = level * growth
        level *= float(growth[-1])
    return series

"""Failure scenarios shown in the demo: each must be refused with a specific error code.

These run against the real fixture set (or a tampered temporary copy of it), so the demo shows
the engine failing closed rather than just asserting that it would.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import polars as pl

from factor_engine.adapters.fixture_io import MANIFEST_FILE, TABLE_FILES
from factor_engine.adapters.fixture_provider import FixtureDataProvider
from factor_engine.config import Settings
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.pipeline import Context, signal_engine


def _decision_before_close(context: Context) -> None:
    config = context.config.with_overrides({"lags.decision_time_ist": "09:15"})
    signal_engine(context, config).signal(context.config.report.demo_date)


def _too_few_names_for_caps(context: Context) -> None:
    context.config.with_overrides({"portfolio.top_n": 10, "portfolio.buffer_rank": 15})


def _unimplemented_mode(context: Context) -> None:
    Settings(trading_mode="live_read_only").validate()


def _with_copy(context: Context, mutate: Callable[[Path], None]) -> None:
    with tempfile.TemporaryDirectory(prefix="factor-engine-failure-") as tmp:
        copy = Path(tmp) / "fixtures"
        shutil.copytree(context.fixtures_dir, copy)
        mutate(copy)
        FixtureDataProvider(copy)


def _not_declared_synthetic(context: Context) -> None:
    def mutate(directory: Path) -> None:
        path = directory / MANIFEST_FILE
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["synthetic"] = False
        path.write_text(json.dumps(manifest), encoding="utf-8")

    _with_copy(context, mutate)


def _prices_altered(context: Context) -> None:
    def mutate(directory: Path) -> None:
        path = directory / TABLE_FILES["prices"]
        prices = pl.read_parquet(path)
        bumped = prices.with_columns(
            pl.when(pl.int_range(pl.len()) == 0)
            .then(pl.col("close_paise") + 5)
            .otherwise(pl.col("close_paise"))
            .alias("close_paise")
        )
        bumped.write_parquet(path)

    _with_copy(context, mutate)


SCENARIOS: Tuple[Tuple[str, ErrorCode, Callable[[Context], None]], ...] = (
    (
        "Decision time moved to 09:15 IST, before the close whose price the signal reads",
        ErrorCode.LOOKAHEAD_VIOLATION,
        _decision_before_close,
    ),
    (
        "Ten names under an 8% name cap cannot be fully invested",
        ErrorCode.INFEASIBLE_CONSTRAINTS,
        _too_few_names_for_caps,
    ),
    (
        "TRADING_MODE=live_read_only requested (not implemented)",
        ErrorCode.MISSING_CAPABILITY,
        _unimplemented_mode,
    ),
    (
        "Dataset manifest does not declare the data synthetic",
        ErrorCode.PERMISSION_DENIED,
        _not_declared_synthetic,
    ),
    (
        "One closing price altered after the manifest was written",
        ErrorCode.INVALID_INPUT,
        _prices_altered,
    ),
)


def run_failure_scenarios(context: Context) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for scenario, expected, action in SCENARIOS:
        observed, message = None, "no error was raised"
        try:
            action(context)
        except EngineError as error:
            observed, message = error.code.value, error.message
        context.metrics.count(f"failure_scenarios.{'refused' if observed else 'not_refused'}")
        results.append(
            {
                "scenario": scenario,
                "expected_code": expected.value,
                "observed_code": observed,
                "message": message,
                "passed": observed == expected.value,
            }
        )
    return results

"""Measure report generation time on documented synthetic workloads.

Workloads
---------
``fixture-baseline``
    The shipped ``baseline`` scenario: 3 accounts, 12 positions. Timed twice,
    once including file reading and validation (``load+run``) and once on
    already-loaded inputs (``run``).

``synthetic-N``
    A generated book of about N broker input lines spread evenly over 3
    accounts: 60% cash equity holdings, 25% single-stock futures (lot 100)
    and 15% index options (lot 50, strikes around spot). A quarter of the
    holdings also carry a pledged quantity, which the engine reports as a
    separate position, so the consolidated book has more positions than
    input lines; both counts are reported. Every underlying has 261 daily
    closes, so the historical metrics run as well. Prices and quantities
    come from ``random.Random(SEED)``. Timed on in-memory inputs (``run``),
    so file parsing is excluded.

Each workload is run ``REPEATS`` times after one untimed warm-up; the
median, minimum and maximum wall-clock times are reported in milliseconds.

These are observations from one machine, not service-level targets.
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import platform
import random
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import numpy
import polars as pl
import pydantic

from cross_broker_risk import __version__
from cross_broker_risk.adapters.fixture_provider import RiskInputs
from cross_broker_risk.adapters.history import PriceHistory
from cross_broker_risk.domain.models import (
    AccountInput,
    AccountRef,
    BrokerSnapshot,
    HoldingLine,
    Instrument,
    InstrumentType,
    NetPositionLine,
    OptionRight,
    QuantityUnit,
    Quote,
    Section,
    TradingMode,
)
from cross_broker_risk.services.cli import build_engine
from cross_broker_risk.services.config import load_settings
from cross_broker_risk.services.observability import LOGGER_NAME

SEED = 20261127
REPEATS = 7
SIZES = (1_000, 5_000)
ACCOUNTS = ("bench-a", "bench-b", "bench-c")
VALUATION_TIME = datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)
EXPIRY = date(2026, 12, 29)
HISTORY_DAYS = 261


def _paise(value: float) -> Decimal:
    return Decimal(f"{value:.2f}")


def synthetic_inputs(lines: int) -> RiskInputs:
    """Build an in-memory book of ``lines`` position lines (see module docstring)."""
    # Seeded on purpose: the workload must be reproducible, not unpredictable.
    rng = random.Random(SEED)  # nosec B311
    per_account = lines // len(ACCOUNTS)
    holdings_n = per_account * 60 // 100
    futures_n = per_account * 25 // 100
    options_n = per_account - holdings_n - futures_n

    instruments: dict[str, Instrument] = {}
    quotes: dict[str, Quote] = {}
    sectors: dict[str, str] = {}
    quote_time = VALUATION_TIME - timedelta(seconds=5)

    def add_quote(instrument_id: str, price: float) -> None:
        last = _paise(price)
        quotes[instrument_id] = Quote(
            instrument_id,
            last,
            last - Decimal("0.05"),
            last + Decimal("0.05"),
            quote_time,
            quote_time,
            "benchmark:synthetic",
        )

    sector_names = ("FINANCIALS", "ENERGY", "IT", "PHARMA", "AUTO", "METALS", "FMCG", "INFRA")
    equity_ids: list[str] = []
    future_ids: list[str] = []
    spot: dict[str, float] = {}
    for index in range(holdings_n):
        symbol = f"BM{index:05d}"
        equity_id = f"NSE:EQ:{symbol}"
        equity = Instrument(
            equity_id,
            "NSE",
            "NSE_EQ",
            InstrumentType.EQUITY,
            symbol,
            1,
            isin=f"INE0B{index:05d}01",
        )
        instruments[equity_id] = equity
        equity_ids.append(equity_id)
        spot[equity_id] = rng.uniform(100.0, 5000.0)
        add_quote(equity_id, spot[equity_id])
        sectors[equity.economic_key] = sector_names[index % len(sector_names)]
        if index < futures_n:
            future_id = f"NSE:FUT:{symbol}:{EXPIRY.isoformat()}"
            instruments[future_id] = Instrument(
                future_id,
                "NSE",
                "NSE_FO",
                InstrumentType.FUTURE,
                symbol,
                100,
                underlying_id=equity_id,
                expiry=EXPIRY,
            )
            future_ids.append(future_id)
            add_quote(future_id, spot[equity_id] * 1.004)

    index_id = "NSE:IDX:BMIDX"
    instruments[index_id] = Instrument(
        index_id, "NSE", "NSE_INDEX", InstrumentType.INDEX, "BMIDX", 1
    )
    index_spot = 24000.0
    add_quote(index_id, index_spot)
    sectors["IDX:BMIDX"] = "INDEX"

    option_ids: list[str] = []
    for index in range(options_n):
        right = OptionRight.CALL if index % 2 == 0 else OptionRight.PUT
        # Strikes step out from the money on the out-of-the-money side.
        step = 50 * (1 + index // 2)
        strike = index_spot + step if right is OptionRight.CALL else index_spot - step
        option_id = f"NSE:OPT:BMIDX:{EXPIRY.isoformat()}:{int(strike)}:{right.value}"
        instruments[option_id] = Instrument(
            option_id,
            "NSE",
            "NSE_FO",
            InstrumentType.OPTION,
            "BMIDX",
            50,
            underlying_id=index_id,
            expiry=EXPIRY,
            strike=Decimal(int(strike)),
            right=right,
        )
        option_ids.append(option_id)
        # Premium from a rough at-the-money approximation, decaying with distance,
        # floored so every option keeps a solvable implied volatility.
        premium = max(5.0, 0.4 * index_spot * 0.15 * math.sqrt(32 / 365) - 0.35 * step)
        add_quote(option_id, premium)

    accounts = []
    for alias in ACCOUNTS:
        account = AccountRef("benchmark", alias)
        snapshot = BrokerSnapshot(
            snapshot_id=f"benchmark-{alias}",
            account=account,
            source="benchmark:synthetic",
            mode=TradingMode.FIXTURE,
            as_of=VALUATION_TIME - timedelta(seconds=30),
            ingested_at=VALUATION_TIME - timedelta(seconds=28),
            available=True,
            error_code=None,
            scope=frozenset({Section.HOLDINGS, Section.POSITIONS}),
            partial=False,
            holdings=tuple(
                HoldingLine(i, rng.randint(1, 500), rng.choice((0, 0, 0, 50))) for i in equity_ids
            ),
            positions=tuple(
                NetPositionLine(i, rng.choice((-3, -2, -1, 1, 2, 3)), QuantityUnit.LOTS)
                for i in (*future_ids, *option_ids)
            ),
        )
        accounts.append(AccountInput(account, snapshot=snapshot))

    return RiskInputs(
        scenario_id=f"synthetic-{lines}",
        description="benchmark workload",
        mode=TradingMode.FIXTURE,
        valuation_time=VALUATION_TIME,
        accounts=tuple(accounts),
        instruments=instruments,
        quotes=quotes,
        sectors=sectors,
        history=_synthetic_history(rng, [instruments[i].economic_key for i in equity_ids], spot),
        documents=(),
    )


def _synthetic_history(
    rng: random.Random, equity_keys: list[str], spot: dict[str, float]
) -> PriceHistory:
    days: list[date] = []
    cursor = date(2026, 11, 26)
    while len(days) < HISTORY_DAYS:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()

    dates: list[date] = []
    keys: list[str] = []
    closes: list[float] = []
    levels = [*spot.values(), 24000.0]
    for key, level in zip([*equity_keys, "IDX:BMIDX"], levels):
        price = level
        for day in days:
            price *= 1.0 + rng.gauss(0.0, 0.012)
            dates.append(day)
            keys.append(key)
            closes.append(price)
    return PriceHistory(pl.DataFrame({"date": dates, "economic_key": keys, "close": closes}))


def _input_lines(inputs: RiskInputs) -> int:
    return sum(
        len(a.snapshot.holdings) + len(a.snapshot.positions)
        for a in inputs.accounts
        if a.snapshot is not None
    )


def timed(action: Callable[[], Any]) -> dict[str, float]:
    action()  # warm-up, not timed
    samples = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        action()
        samples.append((time.perf_counter() - started) * 1000.0)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "min_ms": round(min(samples), 3),
        "max_ms": round(max(samples), 3),
    }


def run_benchmark() -> dict[str, Any]:
    import logging

    logging.getLogger(LOGGER_NAME).setLevel(logging.ERROR)  # keep timing output readable
    engine, provider = build_engine(load_settings({}))
    results: list[dict[str, Any]] = []

    baseline = provider.load("baseline")
    report = engine.run(baseline)
    for label, action in (
        ("load+run", lambda: engine.run(provider.load("baseline"))),
        ("run", lambda: engine.run(baseline)),
    ):
        results.append(
            {
                "workload": "fixture-baseline",
                "measured": label,
                "input_lines": _input_lines(baseline),
                "positions": len(report["positions"]),
                "options": sum(p["kind"] == "OPTION" for p in report["positions"]),
                "underlyings": len(report["exposure"]["by_underlying"]),
                "historical_status": report["historical_risk"]["status"],
                **timed(action),
            }
        )

    for size in SIZES:
        inputs = synthetic_inputs(size)
        report = engine.run(inputs)
        timing = timed(functools.partial(engine.run, inputs))
        results.append(
            {
                "workload": f"synthetic-{size}",
                "measured": "run",
                "input_lines": _input_lines(inputs),
                "positions": len(report["positions"]),
                "options": sum(p["kind"] == "OPTION" for p in report["positions"]),
                "underlyings": len(report["exposure"]["by_underlying"]),
                "unvalued_positions": report["exposure"]["unvalued_positions"],
                "historical_status": report["historical_risk"]["status"],
                **timing,
                "positions_per_second": round(
                    len(report["positions"]) / (timing["median_ms"] / 1000.0)
                ),
            }
        )

    return {
        "schema_version": "cbpr.benchmark.v1",
        "engine_version": __version__,
        "seed": SEED,
        "repeats": REPEATS,
        "unit": "milliseconds of wall-clock time per report, single process, single thread",
        "environment": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "system": platform.system(),
            "machine": platform.machine(),
            "numpy": numpy.__version__,
            "polars": pl.__version__,
            "pydantic": pydantic.__version__,
        },
        "results": results,
        "notes": [
            "Observed on one developer machine; not a service-level target.",
            "Synthetic workloads are timed on in-memory inputs and exclude file parsing.",
            "Option valuation dominates: each option needs an implied-volatility "
            "bisection and one full revaluation per stress scenario.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=None, help="write the JSON result to this file")
    args = parser.parse_args()
    result = run_benchmark()
    text = json.dumps(result, indent=2) + "\n"
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for row in result["results"]:
        print(
            f"{row['workload']:<18} {row['measured']:<9} {row['input_lines']:>5} lines "
            f"{row['positions']:>5} positions "
            f"{row['options']:>4} options  median {row['median_ms']:>9.3f} ms "
            f"(min {row['min_ms']:.3f}, max {row['max_ms']:.3f})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

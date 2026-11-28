"""Deterministic synthetic Indian cash-equity dataset.

Nothing here is real market data. Instruments, prices, fundamentals, holidays and the
benchmark are generated from a seed, shaped like NSE cash equities (INR, 5-paise ticks,
quarterly results with publication lags and restatements). Returns contain deliberately
planted factor premia so the demo has something to measure; any "outperformance" on this
dataset is a property of the generator, not evidence about real markets.

The dataset also plants the awkward cases the engine must handle: late listings, a suspension,
a penny stock, an illiquid stock, negative book equity, missing and gappy fundamentals,
missing publication timestamps, null inputs, restatements and a result released after the
close on a rebalance day.
"""

from __future__ import annotations

import hashlib
import platform
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import polars as pl

from factor_engine.adapters.fixture_io import (
    MANIFEST_FILE,
    MANIFEST_SCHEMA_VERSION,
    TABLE_FILES,
    canonical_sha256,
    file_sha256,
    write_json_atomic,
)
from factor_engine.domain.schemas import INPUT_SCHEMA_VERSION, TABLE_SCHEMAS, check_schema

GENERATOR_VERSION = "1.0.0"
BENCHMARK_ID = "SYNCAP_TR"
EXCHANGE = "NSE"
SOURCE = "synthetic-generator"
COST_SCHEDULE_FILE = "cost_schedule.json"
N_INSTRUMENTS = 80
SECTORS: Tuple[str, ...] = (
    "FINANCIALS",
    "IT",
    "ENERGY",
    "FMCG",
    "PHARMA",
    "AUTO",
    "METALS",
    "INFRA",
)

# 1-based instrument numbers of the planted special cases.
RESTATED = 1  # large restatement of the March-2021 quarter, released 2021-09-20
LATE_RELEASE = 2  # March-2021 quarter released after the close on the June-2021 month-end
IPOS = {61: date(2020, 9, 15), 62: date(2021, 6, 10), 63: date(2022, 11, 21), 64: date(2024, 3, 11)}
NULL_DEBT = 58
NULL_PUBLISHED = (59, 80)
NON_EQ_SERIES = 73
SUSPENDED = 74
SUSPENSION = (date(2022, 3, 1), date(2022, 5, 13))
PENNY = 75
ILLIQUID = 76
NEGATIVE_BOOK = 77
NO_FUNDAMENTALS = 78
FUNDAMENTALS_GAP = 79
GAP_QUARTER = date(2021, 9, 30)

_RELEASE_TIMES_UTC = (time(6, 30), time(9, 0), time(10, 30), time(12, 30), time(14, 0))


@dataclass(frozen=True)
class FixtureSpec:
    seed: int = 20261128
    # Starting mid-December 2018 puts the first signal on the last session of 2019, so the
    # simulation covers the calendar years 2020-2024 exactly.
    start: date = date(2018, 12, 17)
    end: date = date(2024, 12, 31)


def instrument_id(number: int) -> str:
    return f"SYN-EQ-{number:04d}"


def _rng(spec: FixtureSpec, stream: int) -> np.random.Generator:
    return np.random.default_rng([spec.seed, stream])


def _sessions(spec: FixtureSpec) -> List[date]:
    """Weekdays minus three fixed-date national holidays and seeded synthetic ones each year.

    The synthetic closures are not the real exchange holiday calendar.
    """
    rng = _rng(spec, 1)
    days = [
        spec.start + timedelta(days=offset)
        for offset in range((spec.end - spec.start).days + 1)
        if (spec.start + timedelta(days=offset)).weekday() < 5
    ]
    holidays = set()
    for year in range(spec.start.year, spec.end.year + 1):
        fixed = {date(year, 1, 26), date(year, 8, 15), date(year, 10, 2)}
        candidates = [d for d in days if d.year == year and d not in fixed]
        # Nine in a full year; proportionally fewer (possibly none) in a partial year.
        picks = rng.choice(len(candidates), size=min(9, len(candidates) // 25), replace=False)
        holidays |= fixed | {candidates[int(i)] for i in picks}
    return [d for d in days if d not in holidays]


def _quarter_ends(spec: FixtureSpec) -> List[date]:
    ends: List[date] = []
    for year in range(spec.start.year - 1, spec.end.year + 1):
        ends += [date(year, 3, 31), date(year, 6, 30), date(year, 9, 30), date(year, 12, 31)]
    return ends


def _month_end_session(sessions: List[date], year: int, month: int) -> date:
    return max(d for d in sessions if d.year == year and d.month == month)


def generate_tables(spec: FixtureSpec) -> Tuple[Dict[str, pl.DataFrame], Dict[str, Any]]:
    """Build every fixture table in memory. Returns ``(tables, special_cases)``."""
    sessions = _sessions(spec)
    quarters = _quarter_ends(spec)
    n, n_sessions, n_quarters = N_INSTRUMENTS, len(sessions), len(quarters)
    numbers = np.arange(1, n + 1)
    sector_idx = (numbers - 1) % len(SECTORS)

    # --- latent characteristics -------------------------------------------------------------
    traits = _rng(spec, 2)
    quality = traits.standard_normal(n)
    vol_trait = traits.standard_normal(n)
    beta = np.clip(traits.normal(1.0, 0.25, n), 0.4, 1.8)
    sigma = 0.012 * np.exp(0.35 * vol_trait)
    book0 = np.clip(np.exp(traits.normal(np.log(4e10), 1.2, n)), 3e9, 2e12)
    price_to_book = np.exp(0.6 + 0.35 * quality + 0.2 * traits.standard_normal(n))
    base_roe = 0.14 + 0.05 * quality
    leverage = np.exp(-0.5 - 0.5 * quality + 0.5 * traits.standard_normal(n))
    leverage[sector_idx == 0] *= 5.0  # financials run structurally higher balance-sheet leverage
    target_price = np.clip(np.exp(traits.normal(np.log(700.0), 0.8, n)), 80.0, 8000.0)
    target_price[PENNY - 1] = 6.0
    base_turnover = np.exp(traits.normal(np.log(0.0015), 0.5, n))
    base_turnover[ILLIQUID - 1] = 2e-6

    # --- quarterly fundamentals (INR, floats until stored) ----------------------------------
    fund = _rng(spec, 3)
    book = np.empty((n_quarters + 1, n))
    profit = np.empty((n_quarters, n))
    debt = np.empty((n_quarters, n))
    book[0] = book0
    for q in range(n_quarters):
        roe_q = base_roe / 4.0 + fund.normal(0.0, 0.010, n)
        profit[q] = book[q] * roe_q
        if quarters[q] >= date(2020, 3, 31):
            profit[q, NEGATIVE_BOOK - 1] = -0.09 * book0[NEGATIVE_BOOK - 1]
        retained = np.where(profit[q] > 0, 0.7 * profit[q], profit[q])
        book[q + 1] = book[q] + retained
        debt[q] = (
            leverage * np.maximum(book[q + 1], 0.2 * book0) * np.exp(fund.normal(0.0, 0.05, n))
        )

    # --- daily market-cap paths ---------------------------------------------------------------
    mkt = _rng(spec, 4)
    market = mkt.normal(0.00045, 0.0095, n_sessions)
    for t, day in enumerate(sessions):
        if date(2020, 2, 20) <= day <= date(2020, 3, 23):
            market[t] = mkt.normal(-0.014, 0.028)
        elif date(2020, 3, 24) <= day <= date(2020, 6, 30):
            market[t] = mkt.normal(0.0035, 0.018)
    sector_shock = mkt.normal(0.0, 0.004, (n_sessions, len(SECTORS)))
    idio = mkt.standard_normal((n_sessions, n))

    months = sorted({(d.year, d.month) for d in sessions})
    month_idx = np.array([months.index((d.year, d.month)) for d in sessions])
    persistence, innovation = 0.92, 0.00012
    drift = np.empty((len(months), n))
    drift[0] = mkt.normal(0.0, innovation / np.sqrt(1 - persistence**2), n)
    for m in range(1, len(months)):
        drift[m] = persistence * drift[m - 1] + mkt.normal(0.0, innovation, n)

    quarters_done = np.array([sum(1 for q in quarters if q <= d) for d in sessions])
    fair = np.maximum(book[quarters_done], 0.15 * book0) * price_to_book
    premium = 0.00008 * quality - 0.00006 * vol_trait
    reversion = 0.003
    log_cap = np.empty((n_sessions, n))
    log_cap[0] = np.log(fair[0]) + mkt.normal(0.0, 0.25, n)
    for t in range(1, n_sessions):
        log_cap[t] = (
            log_cap[t - 1]
            + beta * market[t]
            + sector_shock[t, sector_idx]
            + drift[month_idx[t]]
            + reversion * (np.log(fair[t]) - log_cap[t - 1])
            + premium
            + sigma * idio[t]
        )
    cap = np.exp(log_cap)

    shares = np.maximum(np.round(cap[0] / target_price), 1.0).astype(np.int64)
    close_paise = np.maximum(np.round(cap / shares * 20.0), 1.0).astype(np.int64) * 5

    vol_rng = _rng(spec, 5)
    turnover = base_turnover * np.exp(vol_rng.normal(0.0, 0.6, (n_sessions, n)))
    volume = np.maximum(np.floor(cap * turnover * 100.0 / close_paise), 1.0).astype(np.int64)

    # --- listing, suspension ------------------------------------------------------------------
    session_arr = np.array(sessions, dtype="datetime64[D]")
    listing: List[date] = []
    has_price = np.ones((n_sessions, n), dtype=bool)
    for number in numbers:
        if int(number) in IPOS:
            first = min(d for d in sessions if d >= IPOS[int(number)])
            listing.append(first)
            has_price[session_arr < np.datetime64(first), number - 1] = False
        else:
            listing.append(date(2005 + int(number) % 10, 1 + int(number) % 12, 15))
    suspended = (session_arr >= np.datetime64(SUSPENSION[0])) & (
        session_arr <= np.datetime64(SUSPENSION[1])
    )
    has_price[suspended, SUSPENDED - 1] = False

    ids = np.array([instrument_id(int(k)) for k in numbers])
    series = ["BE" if int(k) == NON_EQ_SERIES else "EQ" for k in numbers]
    sector_counter: Dict[str, int] = {}
    symbols = []
    for k in numbers:
        sector = SECTORS[sector_idx[k - 1]]
        sector_counter[sector] = sector_counter.get(sector, 0) + 1
        symbols.append(f"SYN{sector[:3]}{sector_counter[sector]:02d}")

    instruments = pl.DataFrame(
        {
            "instrument_id": ids,
            "exchange": [EXCHANGE] * n,
            "symbol": symbols,
            "isin": [f"ZZSYN{int(k):06d}0" for k in numbers],
            "series": series,
            "sector": [SECTORS[i] for i in sector_idx],
            "listing_date": listing,
            "tick_size_paise": [5] * n,
            "lot_size": [1] * n,
            "currency": ["INR"] * n,
        },
        schema=TABLE_SCHEMAS["instruments"],
    )

    sessions_frame = pl.DataFrame(
        {"exchange": [EXCHANGE] * n_sessions, "trade_date": sessions},
        schema=TABLE_SCHEMAS["sessions"],
    )

    inst_pos, sess_pos = np.nonzero(has_price.T)
    prices = pl.DataFrame(
        {
            "instrument_id": ids[inst_pos],
            "trade_date": session_arr[sess_pos],
            "close_paise": close_paise[sess_pos, inst_pos],
            "volume": volume[sess_pos, inst_pos],
            "traded_value_paise": volume[sess_pos, inst_pos] * close_paise[sess_pos, inst_pos],
        },
        schema=TABLE_SCHEMAS["prices"],
    )

    # --- benchmark: cap-weighted total-return index over EQ-series instruments ----------------
    is_eq = np.array([s == "EQ" for s in series])
    level = np.empty(n_sessions)
    level[0] = 1000.0
    for t in range(1, n_sessions):
        valid = has_price[t] & has_price[t - 1] & is_eq
        weights = (close_paise[t - 1, valid] * shares[valid]).astype(float)
        returns = close_paise[t, valid] / close_paise[t - 1, valid] - 1.0
        level[t] = level[t - 1] * (1.0 + float(np.dot(weights, returns) / weights.sum()))
    benchmarks = pl.DataFrame(
        {
            "benchmark_id": [BENCHMARK_ID] * n_sessions,
            "trade_date": sessions,
            "level": np.round(level, 6),
        },
        schema=TABLE_SCHEMAS["benchmarks"],
    )

    # --- fundamentals rows with publication lags and restatements ----------------------------
    pub = _rng(spec, 6)
    june_2021_month_end = _month_end_session(sessions, 2021, 6)
    cutoff = datetime.combine(spec.end, time(23, 59, 59))
    rows: List[Dict[str, Any]] = []

    def add_row(
        number: int,
        period: date,
        revision: int,
        published: Optional[datetime],
        ingested: datetime,
        net_profit: float,
        book_equity: float,
        total_debt: Optional[float],
    ) -> None:
        rows.append(
            {
                "instrument_id": instrument_id(number),
                "fiscal_period_end": period,
                "period_type": "Q",
                "revision": revision,
                "published_at_utc": published,
                "ingested_at_utc": ingested,
                "net_profit_paise": round(net_profit * 100),
                "book_equity_paise": round(book_equity * 100),
                "total_debt_paise": None if total_debt is None else round(total_debt * 100),
                "shares_outstanding": int(shares[number - 1]),
                "currency": "INR",
                "unit": "paise",
                "source": SOURCE,
            }
        )

    for number in (int(k) for k in numbers):
        for q, period in enumerate(quarters):
            # Draw unconditionally so that one instrument's special case never shifts another's.
            lag_days = int(pub.integers(35, 61) if period.month == 3 else pub.integers(18, 46))
            release_time = _RELEASE_TIMES_UTC[int(pub.integers(0, len(_RELEASE_TIMES_UTC)))]
            restate = bool(pub.random() < 0.05)
            restate_frac = float(pub.uniform(0.05, 0.30)) * (1.0 if pub.random() < 0.5 else -1.0)
            restate_lag = int(pub.integers(70, 241))

            if number == NO_FUNDAMENTALS or (number == FUNDAMENTALS_GAP and period == GAP_QUARTER):
                continue
            published = datetime.combine(period + timedelta(days=lag_days), release_time)
            if period == date(2021, 3, 31):
                if number == RESTATED:
                    published = datetime(2021, 5, 20, 12, 30)
                    restate, restate_frac = True, 0.25
                    restate_lag = (date(2021, 9, 20) - published.date()).days
                elif number == LATE_RELEASE:
                    published = datetime.combine(june_2021_month_end, time(10, 30))
                    restate = False
            if published > cutoff:
                continue
            p0, b0 = float(profit[q, number - 1]), float(book[q + 1, number - 1])
            d0 = None if number == NULL_DEBT else float(debt[q, number - 1])
            unknown_release = number in NULL_PUBLISHED
            add_row(
                number,
                period,
                0,
                None if unknown_release else published,
                datetime.combine(period + timedelta(days=50), time(0, 0))
                if unknown_release
                else published + timedelta(hours=6),
                p0,
                b0,
                d0,
            )
            if restate:
                republished = datetime.combine(
                    published.date() + timedelta(days=restate_lag), time(12, 30)
                )
                if republished <= cutoff:
                    p1 = p0 + abs(p0) * restate_frac
                    add_row(
                        number,
                        period,
                        1,
                        None if unknown_release else republished,
                        republished + timedelta(hours=6),
                        p1,
                        b0 + (p1 - p0),
                        d0,
                    )
    fundamentals = pl.DataFrame(rows, schema=TABLE_SCHEMAS["fundamentals"])

    tables = {
        "instruments": instruments,
        "sessions": sessions_frame,
        "prices": prices,
        "fundamentals": fundamentals,
        "benchmarks": benchmarks,
    }
    for name, frame in tables.items():
        check_schema(name, frame, TABLE_SCHEMAS[name])

    special_cases = {
        "restated_march_2021_released_2021_09_20": instrument_id(RESTATED),
        "march_2021_released_after_close_on": {
            "instrument_id": instrument_id(LATE_RELEASE),
            "session": june_2021_month_end.isoformat(),
            "released_at_utc": f"{june_2021_month_end.isoformat()}T10:30:00Z",
        },
        "late_listings": {instrument_id(k): v.isoformat() for k, v in sorted(IPOS.items())},
        "null_total_debt": instrument_id(NULL_DEBT),
        "null_published_at": [instrument_id(k) for k in NULL_PUBLISHED],
        "non_eq_series": instrument_id(NON_EQ_SERIES),
        "suspended": {
            "instrument_id": instrument_id(SUSPENDED),
            "from": SUSPENSION[0].isoformat(),
            "to": SUSPENSION[1].isoformat(),
        },
        "penny_stock": instrument_id(PENNY),
        "illiquid": instrument_id(ILLIQUID),
        "negative_book_equity": instrument_id(NEGATIVE_BOOK),
        "no_fundamentals": instrument_id(NO_FUNDAMENTALS),
        "fundamentals_gap": {
            "instrument_id": instrument_id(FUNDAMENTALS_GAP),
            "missing_quarter": GAP_QUARTER.isoformat(),
        },
    }
    return tables, special_cases


def cost_schedule() -> Dict[str, Any]:
    """Effective-dated cost schedule used by the simulator.

    The component structure follows the publicly described shape of Indian delivery-equity
    charges, but the rates are illustrative fixture values and have not been verified against
    current broker, exchange or statutory schedules. Replace through the cost-model port.
    """
    common = {
        "brokerage": "0.0003",
        "stt_buy": "0.001",
        "stt_sell": "0.001",
        "sebi_fee": "0.000001",
        "gst_on_fees": "0.18",
        "slippage": "0.001",
    }
    return {
        "schema_version": "1.0.0",
        "schedule_id": "synthetic-delivery-equity-v1",
        "synthetic": True,
        "currency": "INR",
        "notes": (
            "Illustrative rates for fixture runs only; not a statutory or broker reference. "
            "Rates are fractions of traded notional except gst_on_fees, which applies to "
            "brokerage + exchange_txn + sebi_fee. slippage is a modelled impact cost."
        ),
        "entries": [
            {
                "effective_from": "2018-01-01",
                "effective_to": "2020-06-30",
                "exchange_txn": "0.0000325",
                "stamp_duty_buy": "0.0001",
                **common,
            },
            {
                "effective_from": "2020-07-01",
                "effective_to": None,
                "exchange_txn": "0.00003",
                "stamp_duty_buy": "0.00015",
                **common,
            },
        ],
    }


def write_fixtures(out_dir: Path, spec: Optional[FixtureSpec] = None) -> Dict[str, Any]:
    """Generate the dataset and write Parquet tables, the cost schedule and the manifest."""
    spec = spec or FixtureSpec()
    tables, special_cases = generate_tables(spec)
    return write_dataset(out_dir, tables, special_cases=special_cases, seed=spec.seed)


def write_dataset(
    out_dir: Path,
    tables: Dict[str, pl.DataFrame],
    *,
    special_cases: Optional[Dict[str, Any]] = None,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Write a synthetic dataset (tables, cost schedule, manifest) in the fixture layout.

    Also used by tests to build small hand-made datasets with a consistent manifest.
    """
    for name in TABLE_FILES:
        check_schema(name, tables[name], TABLE_SCHEMAS[name])
    out_dir.mkdir(parents=True, exist_ok=True)

    table_entries: Dict[str, Any] = {}
    for name, frame in tables.items():
        frame.write_parquet(out_dir / TABLE_FILES[name], compression="zstd")
        table_entries[name] = {
            "file": TABLE_FILES[name],
            "rows": frame.height,
            "content_sha256": canonical_sha256(name, frame),
            "schema": {col: str(dtype) for col, dtype in frame.schema.items()},
        }
    write_json_atomic(out_dir / COST_SCHEDULE_FILE, cost_schedule())

    sessions: List[date] = tables["sessions"]["trade_date"].sort().to_list()
    fingerprint = "|".join(table_entries[name]["content_sha256"] for name in sorted(table_entries))
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "input_schema_version": INPUT_SCHEMA_VERSION,
        "dataset_id": "syn-in-eq-" + hashlib.sha256(fingerprint.encode()).hexdigest()[:12],
        "synthetic": True,
        "data_rights": (
            "Generated by factor_engine.adapters.fixture_generator from a seed. Contains no "
            "exchange, broker or vendor data and no real instruments."
        ),
        "market": {"country": "IN", "exchange": EXCHANGE, "segment": "cash-equity"},
        "generator": {
            "version": GENERATOR_VERSION,
            "seed": seed,
            "python": platform.python_version(),
            "numpy": np.__version__,
            "polars": pl.__version__,
        },
        "coverage": {
            "first_session": sessions[0].isoformat(),
            "last_session": sessions[-1].isoformat(),
            "sessions": len(sessions),
            "instruments": tables["instruments"].height,
        },
        "benchmarks": {
            BENCHMARK_ID: (
                "Synthetic cap-weighted total-return index over the fixture's EQ-series "
                "instruments. Not affiliated with, or a proxy for, any licensed index."
            )
        },
        "cost_schedule": {
            "file": COST_SCHEDULE_FILE,
            "file_sha256": file_sha256(out_dir / COST_SCHEDULE_FILE),
        },
        "tables": table_entries,
        "special_cases": special_cases or {},
    }
    write_json_atomic(out_dir / MANIFEST_FILE, manifest)
    return manifest

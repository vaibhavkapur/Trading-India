"""Deterministic synthetic Indian equity fixture generator (offline only).

Generates synthetic NSE/BSE cash-equity instruments, daily OHLCV bars, and
SLBM short-borrow availability datasets with controlled ground truth:
- True cointegrated within-sector pairs (known hedge ratios and OU half-lives)
- Unrelated random-walk pairs (for false-discovery control verification)
- Missing-borrow and excessive-borrow-cost cointegrated pairs (for M4 verification)
- Illiquid, missing-data, delisted, late-IPO, and non-cash-segment instruments (for M1)
- Distinct low-volatility, high-volatility, and trending market regimes (for M5)
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import polars as pl

from stat_arb import SCHEMA_VERSION
from stat_arb.domain.contracts import IST_SESSION_LABEL

# Illustrative Indian exchange holidays within 2024-2026 (synthetic calendar)
_SYNTHETIC_HOLIDAYS = {
    date(2024, 4, 11),
    date(2024, 5, 1),
    date(2024, 8, 15),
    date(2024, 10, 2),
    date(2024, 11, 1),
    date(2024, 12, 25),
    date(2025, 1, 26),
    date(2025, 3, 14),
    date(2025, 4, 14),
    date(2025, 5, 1),
    date(2025, 8, 15),
    date(2025, 10, 2),
    date(2025, 10, 21),
    date(2025, 12, 25),
}


@dataclass(frozen=True)
class SyntheticGroundTruth:
    cointegrated_pairs: Tuple[Dict[str, Any], ...]
    unrelated_symbols: Tuple[str, ...]
    missing_borrow_symbols: Tuple[str, ...]
    excessive_borrow_symbols: Tuple[str, ...]
    excluded_universe_symbols: Dict[str, str]


def _generate_trading_calendar(start: date, count: int) -> List[date]:
    days: List[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5 and cur not in _SYNTHETIC_HOLIDAYS:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _round_tick(price: float, tick: float = 0.05) -> float:
    return round(round(price / tick) * tick, 2)


def _simulate_gbm(
    rng: np.random.Generator,
    n: int,
    start_price: float,
    regime_vol: np.ndarray,
    regime_drift: np.ndarray,
    market_factor: np.ndarray,
    market_beta: float,
) -> np.ndarray:
    prices = np.empty(n, dtype=np.float64)
    prices[0] = start_price
    idio = rng.normal(0.0, 1.0, size=n)
    for t in range(1, n):
        ret = regime_drift[t] + market_beta * market_factor[t] + regime_vol[t] * idio[t]
        prices[t] = max(10.0, prices[t - 1] * math.exp(ret))
    return prices


def _simulate_ou_spread(
    rng: np.random.Generator,
    n: int,
    half_life_days: float,
    sigma_daily: float,
    regime_vol_mult: np.ndarray,
) -> np.ndarray:
    theta = math.log(2.0) / half_life_days
    phi = math.exp(-theta)
    spread = np.zeros(n, dtype=np.float64)
    eps = rng.normal(0.0, 1.0, size=n)
    for t in range(1, n):
        spread[t] = phi * spread[t - 1] + sigma_daily * regime_vol_mult[t] * eps[t]
    return spread


def generate_synthetic_fixtures(
    output_dir: Path,
    seed: int = 20261128,
    num_trading_days: int = 420,
    start_date: date = date(2024, 4, 1),
) -> Dict[str, Any]:
    """Write deterministic synthetic instruments, OHLCV bars, borrow table, and manifest."""
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    trading_days = _generate_trading_calendar(start_date, num_trading_days)
    as_of_date = trading_days[-1]
    ingested_utc = datetime(2026, 11, 28, 8, 30, 0, tzinfo=timezone.utc)

    # Construct 3 market regimes across the timeline for M5 sensitivity testing:
    # [0, 180): calm / range-bound; [180, 300): elevated volatility; [300, N): trending
    regime_vol = np.full(num_trading_days, 0.011, dtype=np.float64)
    regime_drift = np.full(num_trading_days, 0.0002, dtype=np.float64)
    regime_vol_mult = np.full(num_trading_days, 1.0, dtype=np.float64)

    mid1 = min(180, num_trading_days)
    mid2 = min(300, num_trading_days)
    regime_vol[mid1:mid2] = 0.022
    regime_drift[mid1:mid2] = -0.0004
    regime_vol_mult[mid1:mid2] = 1.35
    regime_vol[mid2:] = 0.014
    regime_drift[mid2:] = 0.0009
    regime_vol_mult[mid2:] = 1.05

    market_factor = rng.normal(0.0, 1.0, size=num_trading_days) * (regime_vol * 0.65)

    # Instrument specs
    specs: List[Dict[str, Any]] = [
        # BANKING: true cointegrated pair (liquid, SLBM available)
        {
            "instrument_id": "NSE_EQ:IN0000010001",
            "isin": "IN0000010001",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "BANK_ALPHA",
            "sector": "BANKING",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 260_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "220.0",
            "max_short_qty": 150_000,
            "recall_risk": "LOW",
        },
        {
            "instrument_id": "NSE_EQ:IN0000010002",
            "isin": "IN0000010002",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "BANK_BETA",
            "sector": "BANKING",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 240_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "220.0",
            "max_short_qty": 150_000,
            "recall_risk": "LOW",
        },
        # BANKING: unrelated random walk
        {
            "instrument_id": "NSE_EQ:IN0000010003",
            "isin": "IN0000010003",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "BANK_GAMMA",
            "sector": "BANKING",
            "listing_date": date(2019, 6, 1),
            "delisting_date": None,
            "adv_target": 180_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "280.0",
            "max_short_qty": 100_000,
            "recall_risk": "LOW",
        },
        # BANKING: cointegrated pair with MISSING borrow assumption on BANK_NOBORR
        {
            "instrument_id": "NSE_EQ:IN0000010004",
            "isin": "IN0000010004",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "BANK_NOBORR",
            "sector": "BANKING",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 190_000_000.0,
            "slbm_eligible": None,
            "borrow_available": None,
            "borrow_fee_bps": None,
            "max_short_qty": None,
            "recall_risk": "UNKNOWN",
        },
        {
            "instrument_id": "NSE_EQ:IN0000010005",
            "isin": "IN0000010005",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "BANK_NOBORR_X",
            "sector": "BANKING",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 175_000_000.0,
            "slbm_eligible": None,
            "borrow_available": None,
            "borrow_fee_bps": None,
            "max_short_qty": None,
            "recall_risk": "UNKNOWN",
        },
        # IT: true cointegrated pair (liquid, SLBM available)
        {
            "instrument_id": "NSE_EQ:IN0000020001",
            "isin": "IN0000020001",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "IT_ALPHA",
            "sector": "IT",
            "listing_date": date(2017, 1, 1),
            "delisting_date": None,
            "adv_target": 300_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "260.0",
            "max_short_qty": 120_000,
            "recall_risk": "LOW",
        },
        {
            "instrument_id": "NSE_EQ:IN0000020002",
            "isin": "IN0000020002",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "IT_BETA",
            "sector": "IT",
            "listing_date": date(2017, 1, 1),
            "delisting_date": None,
            "adv_target": 280_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "260.0",
            "max_short_qty": 120_000,
            "recall_risk": "LOW",
        },
        # IT: unrelated random walk
        {
            "instrument_id": "NSE_EQ:IN0000020003",
            "isin": "IN0000020003",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "IT_GAMMA",
            "sector": "IT",
            "listing_date": date(2018, 5, 1),
            "delisting_date": None,
            "adv_target": 160_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "310.0",
            "max_short_qty": 90_000,
            "recall_risk": "MEDIUM",
        },
        # IT: cointegrated pair with EXCESSIVE borrow fee (infeasible under conservative cost cap)
        {
            "instrument_id": "NSE_EQ:IN0000020004",
            "isin": "IN0000020004",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "IT_EXPENSIVE",
            "sector": "IT",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 140_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "1650.0",
            "max_short_qty": 25_000,
            "recall_risk": "HIGH",
        },
        {
            "instrument_id": "NSE_EQ:IN0000020005",
            "isin": "IN0000020005",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "IT_EXPENSIVE_X",
            "sector": "IT",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 135_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "1650.0",
            "max_short_qty": 25_000,
            "recall_risk": "HIGH",
        },
        # PHARMA: 3 unrelated random walks (negative control)
        {
            "instrument_id": "NSE_EQ:IN0000030001",
            "isin": "IN0000030001",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "PHARMA_A",
            "sector": "PHARMA",
            "listing_date": date(2016, 1, 1),
            "delisting_date": None,
            "adv_target": 170_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "290.0",
            "max_short_qty": 80_000,
            "recall_risk": "LOW",
        },
        {
            "instrument_id": "NSE_EQ:IN0000030002",
            "isin": "IN0000030002",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "PHARMA_B",
            "sector": "PHARMA",
            "listing_date": date(2016, 1, 1),
            "delisting_date": None,
            "adv_target": 165_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "290.0",
            "max_short_qty": 80_000,
            "recall_risk": "LOW",
        },
        {
            "instrument_id": "NSE_EQ:IN0000030003",
            "isin": "IN0000030003",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "PHARMA_C",
            "sector": "PHARMA",
            "listing_date": date(2016, 1, 1),
            "delisting_date": None,
            "adv_target": 150_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "300.0",
            "max_short_qty": 75_000,
            "recall_risk": "LOW",
        },
        # ENERGY: M1 filter edge cases
        {
            "instrument_id": "NSE_EQ:IN0000040001",
            "isin": "IN0000040001",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "ENERGY_ILLIQ",
            "sector": "ENERGY",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 4_500_000.0,  # Below 5 Cr threshold
            "slbm_eligible": False,
            "borrow_available": False,
            "borrow_fee_bps": None,
            "max_short_qty": 0,
            "recall_risk": "HIGH",
        },
        {
            "instrument_id": "NSE_EQ:IN0000040002",
            "isin": "IN0000040002",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "ENERGY_MISSING",
            "sector": "ENERGY",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 150_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "300.0",
            "max_short_qty": 60_000,
            "recall_risk": "MEDIUM",
            "missing_prob": 0.16,  # Exceeds 5% missing-data threshold
        },
        {
            "instrument_id": "NSE_EQ:IN0000040003",
            "isin": "IN0000040003",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "ENERGY_DELIST",
            "sector": "ENERGY",
            "listing_date": date(2018, 1, 1),
            "delisting_date": trading_days[min(260, num_trading_days - 1)],
            "adv_target": 130_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "350.0",
            "max_short_qty": 50_000,
            "recall_risk": "HIGH",
        },
        {
            "instrument_id": "NSE_EQ:IN0000040004",
            "isin": "IN0000040004",
            "exchange": "NSE",
            "segment": "NSE_EQ",
            "trading_symbol": "ENERGY_NEWIPO",
            "sector": "ENERGY",
            "listing_date": trading_days[min(340, num_trading_days - 1)],
            "delisting_date": None,
            "adv_target": 200_000_000.0,
            "slbm_eligible": True,
            "borrow_available": True,
            "borrow_fee_bps": "300.0",
            "max_short_qty": 80_000,
            "recall_risk": "LOW",
        },
        {
            "instrument_id": "NSE_FO:IN0000040005",
            "isin": "IN0000040005",
            "exchange": "NSE",
            "segment": "NSE_FO",  # Non-cash segment; excluded in cash-equity MVP
            "trading_symbol": "ENERGY_FO_ONLY",
            "sector": "ENERGY",
            "listing_date": date(2018, 1, 1),
            "delisting_date": None,
            "adv_target": 300_000_000.0,
            "slbm_eligible": False,
            "borrow_available": False,
            "borrow_fee_bps": None,
            "max_short_qty": 0,
            "recall_risk": "LOW",
        },
    ]

    # Generate underlying price paths
    prices_by_symbol: Dict[str, np.ndarray] = {}

    # 1. BANK_BETA (common factor) + BANK_ALPHA (cointegrated: Y = 220 + 1.25 * X + OU)
    bank_beta_p = _simulate_gbm(
        rng, num_trading_days, 1200.0, regime_vol, regime_drift, market_factor, 1.05
    )
    bank_spread = _simulate_ou_spread(
        rng, num_trading_days, half_life_days=3.8, sigma_daily=24.0, regime_vol_mult=regime_vol_mult
    )
    bank_alpha_p = np.maximum(50.0, 220.0 + 1.25 * bank_beta_p + bank_spread)
    prices_by_symbol["BANK_BETA"] = bank_beta_p
    prices_by_symbol["BANK_ALPHA"] = bank_alpha_p

    # Unrelated banking stock
    prices_by_symbol["BANK_GAMMA"] = _simulate_gbm(
        rng, num_trading_days, 950.0, regime_vol * 1.15, regime_drift * 0.5, market_factor, 0.35
    )

    # BANK_NOBORR pair (cointegrated: Y = 150 + 1.10 * X + OU)
    bank_nb_x = _simulate_gbm(
        rng, num_trading_days, 850.0, regime_vol, regime_drift, market_factor, 0.90
    )
    bank_nb_spread = _simulate_ou_spread(
        rng, num_trading_days, half_life_days=4.0, sigma_daily=20.0, regime_vol_mult=regime_vol_mult
    )
    prices_by_symbol["BANK_NOBORR_X"] = bank_nb_x
    prices_by_symbol["BANK_NOBORR"] = np.maximum(50.0, 150.0 + 1.10 * bank_nb_x + bank_nb_spread)

    # 2. IT_BETA + IT_ALPHA (cointegrated: Y = 180 + 0.85 * X + OU)
    it_beta_p = _simulate_gbm(
        rng, num_trading_days, 1600.0, regime_vol * 0.95, regime_drift * 1.1, market_factor, 0.85
    )
    it_spread = _simulate_ou_spread(
        rng, num_trading_days, half_life_days=4.0, sigma_daily=26.0, regime_vol_mult=regime_vol_mult
    )
    prices_by_symbol["IT_BETA"] = it_beta_p
    prices_by_symbol["IT_ALPHA"] = np.maximum(50.0, 180.0 + 0.85 * it_beta_p + it_spread)

    prices_by_symbol["IT_GAMMA"] = _simulate_gbm(
        rng, num_trading_days, 1100.0, regime_vol * 1.25, -regime_drift * 0.3, market_factor, 0.25
    )

    # IT_EXPENSIVE pair (cointegrated: Y = 100 + 1.00 * X + OU)
    it_exp_x = _simulate_gbm(
        rng, num_trading_days, 1050.0, regime_vol, regime_drift, market_factor, 0.80
    )
    it_exp_spread = _simulate_ou_spread(
        rng, num_trading_days, half_life_days=4.2, sigma_daily=22.0, regime_vol_mult=regime_vol_mult
    )
    prices_by_symbol["IT_EXPENSIVE_X"] = it_exp_x
    prices_by_symbol["IT_EXPENSIVE"] = np.maximum(50.0, 100.0 + 1.00 * it_exp_x + it_exp_spread)

    # 3. PHARMA: independent random walks (distinct drifts, low shared factor)
    prices_by_symbol["PHARMA_A"] = _simulate_gbm(
        rng, num_trading_days, 720.0, regime_vol * 1.2, regime_drift + 0.0004, market_factor, 0.20
    )
    prices_by_symbol["PHARMA_B"] = _simulate_gbm(
        rng, num_trading_days, 1340.0, regime_vol * 1.3, regime_drift - 0.0005, market_factor, 0.15
    )
    prices_by_symbol["PHARMA_C"] = _simulate_gbm(
        rng, num_trading_days, 540.0, regime_vol * 1.1, regime_drift * 0.0, market_factor, 0.10
    )

    # 4. ENERGY edge-case names
    for sym, p0 in [
        ("ENERGY_ILLIQ", 310.0),
        ("ENERGY_MISSING", 620.0),
        ("ENERGY_DELIST", 480.0),
        ("ENERGY_NEWIPO", 790.0),
        ("ENERGY_FO_ONLY", 910.0),
    ]:
        prices_by_symbol[sym] = _simulate_gbm(
            rng, num_trading_days, p0, regime_vol, regime_drift, market_factor, 0.70
        )

    # Build tables
    instrument_rows: List[Dict[str, Any]] = []
    borrow_rows: List[Dict[str, Any]] = []
    bar_rows: List[Dict[str, Any]] = []

    for spec in specs:
        instrument_rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "instrument_id": spec["instrument_id"],
                "isin": spec["isin"],
                "exchange": spec["exchange"],
                "segment": spec["segment"],
                "trading_symbol": spec["trading_symbol"],
                "sector": spec["sector"],
                "tick_size_inr": "0.05",
                "lot_size": 1,
                "listing_date": spec["listing_date"].isoformat(),
                "delisting_date": spec["delisting_date"].isoformat()
                if spec["delisting_date"]
                else None,
                "effective_date": as_of_date.isoformat(),
                "source": "synthetic_fixture_v1",
                "observation_time_utc": datetime(
                    as_of_date.year, as_of_date.month, as_of_date.day, 3, 0, 0, tzinfo=timezone.utc
                ).isoformat(),
                "ingestion_time_utc": ingested_utc.isoformat(),
            }
        )

        # Effective-dated borrow rows (snapshot at start and mid-series)
        for eff_idx in (0, min(180, num_trading_days - 1)):
            eff_d = trading_days[eff_idx]
            borrow_rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "instrument_id": spec["instrument_id"],
                    "effective_date": eff_d.isoformat(),
                    "slbm_eligible": spec["slbm_eligible"],
                    "borrow_available": spec["borrow_available"],
                    "borrow_fee_bps_annual": spec["borrow_fee_bps"],
                    "max_short_qty": spec["max_short_qty"],
                    "recall_risk": spec["recall_risk"],
                    "source": "synthetic_slbm_fixture_v1",
                    "observation_time_utc": datetime(
                        eff_d.year, eff_d.month, eff_d.day, 3, 15, 0, tzinfo=timezone.utc
                    ).isoformat(),
                    "ingestion_time_utc": ingested_utc.isoformat(),
                }
            )

        series = prices_by_symbol[spec["trading_symbol"]]
        missing_prob = float(spec.get("missing_prob", 0.0))
        listing_d: date = spec["listing_date"]
        delist_d: Optional[date] = spec["delisting_date"]
        adv_target = float(spec["adv_target"])

        for idx, trade_d in enumerate(trading_days):
            if trade_d < listing_d:
                continue
            if delist_d is not None and trade_d > delist_d:
                continue

            obs_utc = datetime(
                trade_d.year, trade_d.month, trade_d.day, 10, 0, 0, tzinfo=timezone.utc
            ).isoformat()

            if missing_prob > 0.0 and rng.random() < missing_prob:
                # Explicitly preserve missing values as None (never coerce to 0)
                bar_rows.append(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "instrument_id": spec["instrument_id"],
                        "trade_date": trade_d.isoformat(),
                        "open_inr": None,
                        "high_inr": None,
                        "low_inr": None,
                        "close_inr": None,
                        "adj_close_inr": None,
                        "volume": None,
                        "turnover_inr": None,
                        "is_suspended": False,
                        "source": "synthetic_eod_fixture_v1",
                        "observation_time_utc": obs_utc,
                        "ingestion_time_utc": ingested_utc.isoformat(),
                        "session_label_ist": IST_SESSION_LABEL,
                    }
                )
                continue

            close_val = _round_tick(float(series[idx]))
            open_val = _round_tick(close_val * float(rng.uniform(0.994, 1.006)))
            high_val = _round_tick(max(open_val, close_val) * float(rng.uniform(1.001, 1.012)))
            low_val = _round_tick(min(open_val, close_val) * float(rng.uniform(0.988, 0.999)))
            low_val = max(0.05, low_val)
            turnover = adv_target * float(rng.uniform(0.75, 1.25))
            volume = max(1, int(turnover / close_val))
            exact_turnover = (Decimal(str(close_val)) * Decimal(volume)).quantize(Decimal("0.01"))

            bar_rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "instrument_id": spec["instrument_id"],
                    "trade_date": trade_d.isoformat(),
                    "open_inr": f"{open_val:.2f}",
                    "high_inr": f"{high_val:.2f}",
                    "low_inr": f"{low_val:.2f}",
                    "close_inr": f"{close_val:.2f}",
                    "adj_close_inr": f"{close_val:.2f}",
                    "volume": volume,
                    "turnover_inr": str(exact_turnover),
                    "is_suspended": False,
                    "source": "synthetic_eod_fixture_v1",
                    "observation_time_utc": obs_utc,
                    "ingestion_time_utc": ingested_utc.isoformat(),
                    "session_label_ist": IST_SESSION_LABEL,
                }
            )

    instruments_path = output_dir / "instruments.parquet"
    bars_path = output_dir / "bars.parquet"
    borrow_path = output_dir / "borrow.parquet"

    pl.DataFrame(instrument_rows).write_parquet(instruments_path)
    pl.DataFrame(bar_rows).write_parquet(bars_path)
    pl.DataFrame(borrow_rows).write_parquet(borrow_path)

    ground_truth = {
        "cointegrated_pairs": [
            {
                "pair_id": "BANK_ALPHA__BANK_BETA",
                "true_beta": 1.25,
                "true_intercept": 220.0,
                "true_half_life_days": 3.8,
                "expected_feasible": True,
            },
            {
                "pair_id": "IT_ALPHA__IT_BETA",
                "true_beta": 0.85,
                "true_intercept": 180.0,
                "true_half_life_days": 4.0,
                "expected_feasible": True,
            },
            {
                "pair_id": "BANK_NOBORR__BANK_NOBORR_X",
                "true_beta": 1.10,
                "true_intercept": 150.0,
                "true_half_life_days": 4.0,
                "expected_feasible": False,
                "infeasible_reason": "MISSING_BORROW_ASSUMPTION",
            },
            {
                "pair_id": "IT_EXPENSIVE__IT_EXPENSIVE_X",
                "true_beta": 1.00,
                "true_intercept": 100.0,
                "true_half_life_days": 4.2,
                "expected_feasible": False,
                "infeasible_reason": "BORROW_COST_EXCESSIVE",
            },
        ],
        "unrelated_symbols": ["BANK_GAMMA", "IT_GAMMA", "PHARMA_A", "PHARMA_B", "PHARMA_C"],
        "excluded_universe_cases": {
            "ENERGY_ILLIQ": "LOW_LIQUIDITY_ADV",
            "ENERGY_MISSING": "MISSING_DATA_EXCEEDED",
            "ENERGY_DELIST": "DELISTED_MID_SAMPLE",
            "ENERGY_NEWIPO": "NOT_YET_LISTED_OR_SHORT_HISTORY",
            "ENERGY_FO_ONLY": "UNSUPPORTED_SEGMENT",
        },
    }

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "mode": "fixture",
        "source": "synthetic_fixture_v1",
        "seed": seed,
        "generated_at_utc": ingested_utc.isoformat(),
        "date_range": {
            "start_date": trading_days[0].isoformat(),
            "end_date": trading_days[-1].isoformat(),
            "trading_days": len(trading_days),
        },
        "files": {
            "instruments.parquet": {
                "rows": len(instrument_rows),
                "sha256": _sha256_file(instruments_path),
            },
            "bars.parquet": {
                "rows": len(bar_rows),
                "sha256": _sha256_file(bars_path),
            },
            "borrow.parquet": {
                "rows": len(borrow_rows),
                "sha256": _sha256_file(borrow_path),
            },
        },
        "ground_truth": ground_truth,
    }

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest

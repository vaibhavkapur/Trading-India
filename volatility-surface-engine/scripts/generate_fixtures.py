"""Deterministically generate synthetic Indian NSE:NIFTY option chain fixtures."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from volatility_surface_engine.black76 import black76_price
from volatility_surface_engine.models import SVIParameters
from volatility_surface_engine.svi import svi_implied_vol

from india_vol_surface.domain.contracts import SCHEMA_VERSION
from india_vol_surface.domain.conventions import compute_time_to_expiry_act365f

AS_OF_UTC = datetime(2026, 11, 27, 6, 0, 0, tzinfo=timezone.utc)  # 11:30 IST
INGESTION_UTC = datetime(2026, 11, 27, 6, 0, 1, tzinfo=timezone.utc)
EFFECTIVE_DATE = date(2026, 11, 27)
SPOT = Decimal("24500.00")
RATE = Decimal("0.0650")
DIV_YIELD = Decimal("0.0120")
TICK = Decimal("0.05")
LOT_SIZE = 75

# Three realistic NSE:NIFTY Thursday expiries (~6d, ~34d, ~62d from 2026-11-27 11:30 IST)
EXPIRIES: List[date] = [
    date(2026, 12, 3),
    date(2026, 12, 31),
    date(2027, 1, 28),
]

STRIKES: List[Decimal] = [Decimal(f"{k}.00") for k in range(22900, 26300, 200)]

# Arbitrage-free synthetic ground-truth SVI parameters (negative Indian index skew)
# Verified: total variance w(k, T) strictly increases with T and g(k) > 0 everywhere.
GROUND_TRUTH_SVI: Dict[date, SVIParameters] = {
    date(2026, 12, 3): SVIParameters(a=0.00028, b=0.018, rho=-0.52, m=0.008, sigma=0.040),
    date(2026, 12, 31): SVIParameters(a=0.00175, b=0.042, rho=-0.55, m=0.012, sigma=0.065),
    date(2027, 1, 28): SVIParameters(a=0.00360, b=0.065, rho=-0.58, m=0.015, sigma=0.085),
}


def _round_tick(val: float) -> Decimal:
    ticks = max(1, int(round(val / 0.05)))
    return (Decimal(ticks) * TICK).quantize(Decimal("0.01"))


def _instrument_id(exp_date: date, strike: Decimal, right: str) -> str:
    return f"NSE:NFO:NIFTY:{exp_date.isoformat()}:{int(strike)}:{right}"


def _tradingsymbol(exp_date: date, strike: Decimal, right: str) -> str:
    mon = exp_date.strftime("%b").upper()
    return f"NIFTY{exp_date.strftime('%y')}{mon}{exp_date.strftime('%d')}{int(strike)}{right}"


def _make_instruments() -> Dict[str, Any]:
    contracts: List[Dict[str, Any]] = []
    for exp_date in EXPIRIES:
        for strike in STRIKES:
            for right in ("CE", "PE"):
                contracts.append(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "instrument_id": _instrument_id(exp_date, strike, right),
                        "exchange": "NSE",
                        "segment": "NFO",
                        "underlying": "NSE:NIFTY",
                        "tradingsymbol": _tradingsymbol(exp_date, strike, right),
                        "expiry_date": exp_date.isoformat(),
                        "strike": str(strike),
                        "right": right,
                        "exercise_style": "european",
                        "currency": "INR",
                        "tick_size": str(TICK),
                        "lot_size": LOT_SIZE,
                        "effective_from": "2026-11-01",
                        "effective_until": "2027-02-01",
                        "source": "fixture:instrument-master",
                    }
                )
    return {
        "schema_version": SCHEMA_VERSION,
        "effective_date": EFFECTIVE_DATE.isoformat(),
        "source": "fixture:instrument-master",
        "contracts": contracts,
    }


def _forward_for_expiry(exp_date: date) -> Decimal:
    t_y = compute_time_to_expiry_act365f(AS_OF_UTC, exp_date)
    f_val = float(SPOT) * math.exp((float(RATE) - float(DIV_YIELD)) * t_y)
    return Decimal(f"{f_val:.2f}")


def _make_quote_pair(
    *,
    exp_date: date,
    strike: Decimal,
    right: str,
    mid_price: float,
    spread_rel: float,
    obs_time: datetime,
    prefix: str,
) -> Dict[str, Any]:
    mid_dec = _round_tick(mid_price)
    half_sp = max(0.05, round((mid_price * spread_rel * 0.5) / 0.05) * 0.05)
    bid_dec = max(TICK, _round_tick(float(mid_dec) - half_sp))
    ask_dec = max(bid_dec + TICK, _round_tick(float(mid_dec) + half_sp))
    return {
        "quote_id": f"{prefix}-{exp_date.strftime('%Y%m%d')}-{int(strike)}-{right}",
        "instrument_id": _instrument_id(exp_date, strike, right),
        "expiry_date": exp_date.isoformat(),
        "strike": str(strike),
        "right": right,
        "bid": str(bid_dec),
        "ask": str(ask_dec),
        "last": str(mid_dec),
        "volume": 1200,
        "open_interest": 45000,
        "observation_time": obs_time.isoformat().replace("+00:00", "Z"),
        "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
        "source": "fixture:market-data",
        "currency": "INR",
        "price_unit": "INR_per_unit",
    }


def _build_clean_chain() -> Dict[str, Any]:
    expiries_meta: List[Dict[str, Any]] = []
    quotes: List[Dict[str, Any]] = []
    obs_time = AS_OF_UTC - timedelta(seconds=2)

    for exp_date in EXPIRIES:
        t_y = compute_time_to_expiry_act365f(AS_OF_UTC, exp_date)
        fwd = _forward_for_expiry(exp_date)
        df = math.exp(-float(RATE) * t_y)
        expiries_meta.append(
            {
                "expiry_date": exp_date.isoformat(),
                "forward": str(fwd),
                "risk_free_rate": str(RATE),
                "dividend_yield": str(DIV_YIELD),
            }
        )
        svi_p = GROUND_TRUTH_SVI[exp_date]
        for strike in STRIKES:
            k = math.log(float(strike) / float(fwd))
            # Keep strikes within realistic liquid moneyness per tenor
            if exp_date == EXPIRIES[0] and abs(k) > 0.055:
                continue
            iv = float(svi_implied_vol(np.array([k]), t_y, svi_p)[0])
            # Include both CE and PE near ATM so put-call parity forward check has abundant pairs
            rights = (
                ("CE", "PE")
                if abs(k) <= 0.025
                else (("PE",) if float(strike) < float(fwd) else ("CE",))
            )
            for right in rights:
                opt_t = "call" if right == "CE" else "put"
                px = float(black76_price(float(fwd), float(strike), t_y, iv, df, opt_t))
                if px < 1.0:
                    continue
                quotes.append(
                    _make_quote_pair(
                        exp_date=exp_date,
                        strike=strike,
                        right=right,
                        mid_price=px,
                        spread_rel=0.008,
                        obs_time=obs_time,
                        prefix="CLN",
                    )
                )

    return {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": "snap-nifty-clean-20261127",
        "underlying": "NSE:NIFTY",
        "exchange": "NSE",
        "source": "fixture:market-data",
        "execution_mode": "fixture",
        "effective_date": EFFECTIVE_DATE.isoformat(),
        "as_of": AS_OF_UTC.isoformat().replace("+00:00", "Z"),
        "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
        "spot": str(SPOT),
        "currency": "INR",
        "default_risk_free_rate": str(RATE),
        "default_dividend_yield": str(DIV_YIELD),
        "expiries": expiries_meta,
        "quotes": quotes,
    }


def _build_arbitrage_chain() -> Dict[str, Any]:
    """Chain with deliberate butterfly arbitrage, calendar arbitrage, and invalid prices."""
    expiries_meta: List[Dict[str, Any]] = []
    quotes: List[Dict[str, Any]] = []
    obs_time = AS_OF_UTC - timedelta(seconds=3)

    # Deliberately invert calendar total variance: 1st expiry has elevated IV (38%) so
    # w(k, T_1) > w(k, T_2) across the entire overlapping domain, AND inject a butterfly
    # violation spike on 1st expiry at K=24500.
    for exp_idx, exp_date in enumerate(EXPIRIES[:2]):
        t_y = compute_time_to_expiry_act365f(AS_OF_UTC, exp_date)
        fwd = _forward_for_expiry(exp_date)
        df = math.exp(-float(RATE) * t_y)
        expiries_meta.append(
            {
                "expiry_date": exp_date.isoformat(),
                "forward": str(fwd),
                "risk_free_rate": str(RATE),
                "dividend_yield": str(DIV_YIELD),
            }
        )
        for strike in STRIKES:
            k = math.log(float(strike) / float(fwd))
            if abs(k) > 0.055:
                continue
            if exp_idx == 0:
                # High total variance on near expiry to trigger calendar inversion vs exp 2
                iv = 0.42 + 0.35 * abs(k)
                # Inject localized butterfly concavity violation at ATM strike 24500
                if strike == Decimal("24500.00"):
                    iv = 0.24
            else:
                # Much lower IV on 2nd expiry -> w(T2) < w(T1) calendar arbitrage
                iv = 0.11 + 0.15 * abs(k)

            right = "PE" if float(strike) < float(fwd) else "CE"
            opt_t = "call" if right == "CE" else "put"
            px = float(black76_price(float(fwd), float(strike), t_y, iv, df, opt_t))
            if px < 1.0:
                continue
            quotes.append(
                _make_quote_pair(
                    exp_date=exp_date,
                    strike=strike,
                    right=right,
                    mid_price=px,
                    spread_rel=0.01,
                    obs_time=obs_time,
                    prefix="ARB",
                )
            )

    # Inject explicit invalid-price quotes to verify rejection (never silently coerced):
    # 1. Below intrinsic value (ITM CE K=23100 with no competing PE, priced at 5.00 INR when F~24522)
    quotes.append(
        {
            "quote_id": "ARB-BAD-INTRINSIC",
            "instrument_id": _instrument_id(EXPIRIES[0], Decimal("23100.00"), "CE"),
            "expiry_date": EXPIRIES[0].isoformat(),
            "strike": "23100.00",
            "right": "CE",
            "bid": "4.95",
            "ask": "5.05",
            "last": "5.00",
            "volume": 10,
            "open_interest": 100,
            "observation_time": obs_time.isoformat().replace("+00:00", "Z"),
            "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
            "source": "fixture:market-data",
            "currency": "INR",
            "price_unit": "INR_per_unit",
        }
    )
    # 2. Crossed market (bid > ask)
    quotes.append(
        {
            "quote_id": "ARB-BAD-CROSSED",
            "instrument_id": _instrument_id(EXPIRIES[1], Decimal("24500.00"), "PE"),
            "expiry_date": EXPIRIES[1].isoformat(),
            "strike": "24500.00",
            "right": "PE",
            "bid": "210.00",
            "ask": "205.00",
            "last": "207.50",
            "volume": 50,
            "open_interest": 500,
            "observation_time": obs_time.isoformat().replace("+00:00", "Z"),
            "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
            "source": "fixture:market-data",
            "currency": "INR",
            "price_unit": "INR_per_unit",
        }
    )
    # 3. Missing bid (None, never coerced to 0)
    quotes.append(
        {
            "quote_id": "ARB-BAD-MISSING-BID",
            "instrument_id": _instrument_id(EXPIRIES[1], Decimal("25100.00"), "PE"),
            "expiry_date": EXPIRIES[1].isoformat(),
            "strike": "25100.00",
            "right": "PE",
            "bid": None,
            "ask": "620.00",
            "last": None,
            "volume": None,
            "open_interest": None,
            "observation_time": obs_time.isoformat().replace("+00:00", "Z"),
            "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
            "source": "fixture:market-data",
            "currency": "INR",
            "price_unit": "INR_per_unit",
        }
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": "snap-nifty-arbitrage-20261127",
        "underlying": "NSE:NIFTY",
        "exchange": "NSE",
        "source": "fixture:market-data",
        "execution_mode": "fixture",
        "effective_date": EFFECTIVE_DATE.isoformat(),
        "as_of": AS_OF_UTC.isoformat().replace("+00:00", "Z"),
        "ingestion_time": INGESTION_UTC.isoformat().replace("+00:00", "Z"),
        "spot": str(SPOT),
        "currency": "INR",
        "default_risk_free_rate": str(RATE),
        "default_dividend_yield": str(DIV_YIELD),
        "expiries": expiries_meta,
        "quotes": quotes,
    }


def _build_sparse_chain() -> Dict[str, Any]:
    """Chain where the 3rd expiry is intentionally sparse (4 quotes, missing call wing, stale quotes)."""
    clean = _build_clean_chain()
    sparse_expiry = EXPIRIES[2].isoformat()
    filtered_quotes: List[Dict[str, Any]] = []

    # Keep only 4 strikes on the 3rd expiry (all <= ATM + small step, wide gap, wide spreads)
    keep_sparse_strikes = {"23300.00", "23900.00", "24300.00", "24500.00"}
    stale_obs = AS_OF_UTC - timedelta(seconds=120)

    for q in clean["quotes"]:
        if q["expiry_date"] != sparse_expiry:
            filtered_quotes.append(q)
        elif q["strike"] in keep_sparse_strikes:
            if q["strike"] == "24500.00" and q["right"] == "PE":
                continue
            # Widen spread to reflect illiquid far-month quotes
            bid_f = float(q["bid"])
            ask_f = float(q["ask"])
            mid_f = 0.5 * (bid_f + ask_f)
            q_copy = dict(q)
            q_copy["quote_id"] = q["quote_id"].replace("CLN-", "SPR-")
            q_copy["bid"] = str(_round_tick(mid_f * 0.96))
            q_copy["ask"] = str(_round_tick(mid_f * 1.04))
            filtered_quotes.append(q_copy)
        elif q["strike"] == "25300.00" and q["right"] == "CE":
            # Add a stale quote (>30s old) that must be filtered out
            q_stale = dict(q)
            q_stale["quote_id"] = "SPR-STALE-25300-CE"
            q_stale["observation_time"] = stale_obs.isoformat().replace("+00:00", "Z")
            filtered_quotes.append(q_stale)

    return {
        **clean,
        "snapshot_id": "snap-nifty-sparse-20261127",
        "quotes": filtered_quotes,
    }


def generate_all(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    instruments = _make_instruments()
    clean = _build_clean_chain()
    arb = _build_arbitrage_chain()
    sparse = _build_sparse_chain()

    ground_truth = {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": clean["snapshot_id"],
        "as_of_utc": clean["as_of"],
        "spot": str(SPOT),
        "rate": str(RATE),
        "dividend_yield": str(DIV_YIELD),
        "svi_by_expiry": {
            exp_d.isoformat(): {
                "a": p.a,
                "b": p.b,
                "rho": p.rho,
                "m": p.m,
                "sigma": p.sigma,
                "forward": str(_forward_for_expiry(exp_d)),
                "time_to_expiry_years": compute_time_to_expiry_act365f(AS_OF_UTC, exp_d),
            }
            for exp_d, p in GROUND_TRUTH_SVI.items()
        },
    }

    (output_dir / "instruments.json").write_text(
        json.dumps(instruments, indent=2, sort_keys=True), encoding="utf-8"
    )
    (output_dir / "nifty_clean_chain.json").write_text(
        json.dumps(clean, indent=2, sort_keys=True), encoding="utf-8"
    )
    (output_dir / "nifty_arbitrage_chain.json").write_text(
        json.dumps(arb, indent=2, sort_keys=True), encoding="utf-8"
    )
    (output_dir / "nifty_sparse_chain.json").write_text(
        json.dumps(sparse, indent=2, sort_keys=True), encoding="utf-8"
    )
    (output_dir / "ground_truth.json").write_text(
        json.dumps(ground_truth, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(
        f"Generated fixtures in {output_dir}: "
        f"{len(instruments['contracts'])} contracts, "
        f"clean={len(clean['quotes'])} quotes, "
        f"arbitrage={len(arb['quotes'])} quotes, "
        f"sparse={len(sparse['quotes'])} quotes."
    )


if __name__ == "__main__":
    generate_all(Path("fixtures/v1"))

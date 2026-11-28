"""Point-in-time eligibility rules (milestone M1).

An instrument is investable on a decision date only if every rule passes using information
available at that date. Each excluded instrument keeps all of its failing reason codes.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict, List, Tuple

import numpy as np
import polars as pl

from factor_engine.config import UniverseConfig
from factor_engine.domain.contracts import UniverseSnapshot
from factor_engine.domain.money import stable_id
from factor_engine.domain.timeutil import iso_utc
from factor_engine.services.market_data import PriceMatrix

UNIVERSE_RULES_VERSION = "1.0.0"

REASON_SERIES = "SERIES_NOT_ELIGIBLE"
REASON_LISTING_HISTORY = "INSUFFICIENT_LISTING_HISTORY"
REASON_NO_PRICE = "NO_PRICE_ON_AS_OF"
REASON_PRICE_BELOW_MIN = "PRICE_BELOW_MINIMUM"
REASON_LOW_LIQUIDITY = "LOW_LIQUIDITY"


def build_universe(
    *,
    as_of_date: date,
    decision_time: datetime,
    prices: PriceMatrix,
    instruments: pl.DataFrame,
    cfg: UniverseConfig,
    dataset_id: str,
) -> UniverseSnapshot:
    calendar = prices.calendar
    t = calendar.index_of(as_of_date)
    window_start = max(0, t - cfg.liquidity_window_sessions + 1)
    # Sessions without a trade count as zero traded value, so a suspension lowers the median.
    median_traded = np.median(prices.traded_value_paise[window_start : t + 1], axis=0)
    full_window = t + 1 >= cfg.liquidity_window_sessions

    meta = {row["instrument_id"]: row for row in instruments.iter_rows(named=True)}
    members: List[str] = []
    sectors: Dict[str, str] = {}
    exclusions: Dict[str, Tuple[str, ...]] = {}
    for col, instrument in enumerate(prices.instruments):
        info = meta[instrument]
        reasons: List[str] = []
        if info["series"] not in cfg.eligible_series:
            reasons.append(REASON_SERIES)
        first_session = calendar.first_index_on_or_after(info["listing_date"])
        if t - first_session + 1 < cfg.min_listing_sessions:
            reasons.append(REASON_LISTING_HISTORY)
        if not prices.has_price[t, col]:
            reasons.append(REASON_NO_PRICE)
        elif int(prices.close_paise[t, col]) < cfg.min_price_paise:
            reasons.append(REASON_PRICE_BELOW_MIN)
        if not full_window or median_traded[col] < cfg.min_median_traded_value_paise:
            reasons.append(REASON_LOW_LIQUIDITY)
        if reasons:
            exclusions[instrument] = tuple(reasons)
        else:
            members.append(instrument)
            sectors[instrument] = info["sector"]

    rules = {
        "rules_version": UNIVERSE_RULES_VERSION,
        "eligible_series": list(cfg.eligible_series),
        "min_listing_sessions": cfg.min_listing_sessions,
        "liquidity_window_sessions": cfg.liquidity_window_sessions,
        "min_median_traded_value_inr": cfg.min_median_traded_value_inr,
        "min_price_inr": cfg.min_price_inr,
    }
    members.sort()
    return UniverseSnapshot(
        snapshot_id=stable_id(
            "uni", dataset_id, iso_utc(decision_time), sorted(rules.items()), ",".join(members)
        ),
        as_of=decision_time,
        dataset_id=dataset_id,
        rules=rules,
        members=tuple(members),
        sectors=sectors,
        exclusions=exclusions,
    ).validate()

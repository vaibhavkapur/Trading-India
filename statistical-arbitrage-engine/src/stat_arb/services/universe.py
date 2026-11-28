"""M1 — Point-in-time liquid universe construction and candidate pair screening.

Strict point-in-time rules:
- Only observations with ``trade_date <= as_of_date`` are inspected.
- Delisting and listing dates are evaluated as of ``as_of_date`` (preventing survivorship bias).
- Missing prices/turnover remain null and count toward ``missing_ratio`` (never coerced to 0).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Dict, List, Optional, Tuple

import numpy as np
import polars as pl

from stat_arb.adapters.base import InstrumentMasterAdapter, MarketDataAdapter
from stat_arb.config import ExecutionMode, UniverseFilterConfig
from stat_arb.domain.contracts import InstrumentRecord, PairCandidate, UniverseSnapshot
from stat_arb.domain.validation import assert_no_lookahead
from stat_arb.errors import ErrorCode, require


def build_point_in_time_universe(
    instrument_adapter: InstrumentMasterAdapter,
    market_adapter: MarketDataAdapter,
    as_of_date: date,
    window_start_date: date,
    config: UniverseFilterConfig,
    mode: ExecutionMode = ExecutionMode.FIXTURE,
) -> UniverseSnapshot:
    """Construct a point-in-time liquid universe strictly using data up to ``as_of_date``."""
    require(
        window_start_date < as_of_date,
        ErrorCode.INVALID_INPUT,
        "window_start_date must precede as_of_date",
        window_start_date=window_start_date.isoformat(),
        as_of_date=as_of_date.isoformat(),
    )

    all_trading_dates = [
        d for d in market_adapter.get_trading_dates() if window_start_date <= d <= as_of_date
    ]
    assert_no_lookahead(all_trading_dates, as_of_date, "build_point_in_time_universe")
    expected_days = len(all_trading_dates)
    require(
        expected_days > 0,
        ErrorCode.INSUFFICIENT_OBSERVATIONS,
        "No trading days found in universe window",
    )

    instruments = instrument_adapter.get_instruments(as_of_date)
    all_ids = [inst.instrument_id for inst in instruments]
    bars_df = market_adapter.get_bars_frame(all_ids, window_start_date, as_of_date)

    # Verify no lookahead leaked from adapter
    if bars_df.height > 0:
        max_bar_date_str = str(bars_df["trade_date"].max())
        assert_no_lookahead(
            [date.fromisoformat(max_bar_date_str)],
            as_of_date,
            "build_point_in_time_universe.bars",
        )

    eligible: List[InstrumentRecord] = []
    excluded_reasons: Dict[str, Tuple[str, ...]] = {}
    adv_map: Dict[str, Optional[Decimal]] = {}
    missing_map: Dict[str, float] = {}

    for inst in instruments:
        reasons: List[str] = []

        if inst.segment not in config.allowed_segments:
            reasons.append("UNSUPPORTED_SEGMENT")
        if config.allowed_sectors is not None and inst.sector not in config.allowed_sectors:
            reasons.append("SECTOR_EXCLUDED")
        if inst.listing_date > as_of_date:
            reasons.append("NOT_YET_LISTED")
        if inst.delisting_date is not None and inst.delisting_date <= as_of_date:
            reasons.append("DELISTED")

        inst_bars = bars_df.filter(pl.col("instrument_id") == inst.instrument_id)
        total_rows = inst_bars.height

        if total_rows == 0:
            missing_ratio = 1.0
            adv_val: Optional[Decimal] = None
            reasons.append("NO_PRICE_HISTORY")
        else:
            valid_close_rows = inst_bars.filter(
                pl.col("adj_close_inr").is_not_null() & (~pl.col("is_suspended"))
            )
            valid_count = valid_close_rows.height
            suspended_count = inst_bars.filter(pl.col("is_suspended")).height

            # Missing includes both absent dates within the window and null price rows
            missing_count = max(0, expected_days - valid_count)
            missing_ratio = missing_count / float(expected_days)
            suspended_ratio = suspended_count / float(expected_days)

            if valid_count < config.min_history_days:
                reasons.append("INSUFFICIENT_HISTORY")
            if missing_ratio > config.max_missing_ratio:
                reasons.append("MISSING_DATA_EXCEEDED")
            if suspended_ratio > config.max_suspended_ratio:
                reasons.append("SUSPENDED_EXCESSIVE")

            turnover_strs = [v for v in valid_close_rows["turnover_inr"].to_list() if v is not None]
            if turnover_strs:
                total_turnover = sum((Decimal(str(x)) for x in turnover_strs), Decimal("0"))
                adv_val = (total_turnover / Decimal(len(turnover_strs))).quantize(Decimal("0.01"))
                if adv_val < config.min_adv_inr:
                    reasons.append("LOW_LIQUIDITY_ADV")
            else:
                adv_val = None
                reasons.append("MISSING_TURNOVER_DATA")

        adv_map[inst.instrument_id] = adv_val
        missing_map[inst.instrument_id] = round(missing_ratio, 6)

        if reasons:
            excluded_reasons[inst.trading_symbol] = tuple(reasons)
        else:
            eligible.append(inst)

    snapshot_id = f"univ_{as_of_date.isoformat()}_{len(eligible)}"
    return UniverseSnapshot(
        snapshot_id=snapshot_id,
        as_of_date=as_of_date,
        window_start_date=window_start_date,
        eligible_instruments=tuple(sorted(eligible, key=lambda x: x.trading_symbol)),
        excluded_reasons=excluded_reasons,
        adv_by_instrument_inr=adv_map,
        missing_ratio_by_instrument=missing_map,
        source=instruments[0].source if instruments else "unknown",
        mode=mode.value,
    )


def screen_pair_candidates(
    snapshot: UniverseSnapshot,
    bars_frame: pl.DataFrame,
    train_start: date,
    train_end: date,
    same_sector_only: bool = True,
    min_observations: int = 100,
) -> List[PairCandidate]:
    """Enumerate point-in-time candidate pairs using strictly ``trade_date <= train_end``."""
    require(
        train_end <= snapshot.as_of_date,
        ErrorCode.LOOKAHEAD_VIOLATION,
        "train_end cannot exceed universe snapshot as_of_date",
        train_end=train_end.isoformat(),
        snapshot_as_of=snapshot.as_of_date.isoformat(),
    )

    if bars_frame.height > 0:
        max_bar_date_str = str(bars_frame["trade_date"].max())
        assert_no_lookahead(
            [date.fromisoformat(max_bar_date_str)],
            train_end,
            "screen_pair_candidates.bars",
        )

    # Extract per-instrument valid price maps keyed by trade_date
    price_maps: Dict[str, Dict[str, float]] = {}
    valid_df = bars_frame.filter(
        (pl.col("trade_date") >= train_start.isoformat())
        & (pl.col("trade_date") <= train_end.isoformat())
        & pl.col("adj_close_inr").is_not_null()
        & (~pl.col("is_suspended"))
    )
    for row in valid_df.select(["instrument_id", "trade_date", "adj_close_inr"]).iter_rows():
        iid, td, px = str(row[0]), str(row[1]), float(Decimal(str(row[2])))
        price_maps.setdefault(iid, {})[td] = px

    candidates: List[PairCandidate] = []
    ordered_insts = sorted(snapshot.eligible_instruments, key=lambda x: x.trading_symbol)
    for inst_y, inst_x in combinations(ordered_insts, 2):
        if same_sector_only and inst_y.sector != inst_x.sector:
            continue

        map_y = price_maps.get(inst_y.instrument_id, {})
        map_x = price_maps.get(inst_x.instrument_id, {})
        common_dates = sorted(set(map_y.keys()) & set(map_x.keys()))
        if len(common_dates) < min_observations:
            continue

        arr_y = np.array([map_y[d] for d in common_dates], dtype=np.float64)
        arr_x = np.array([map_x[d] for d in common_dates], dtype=np.float64)
        corr: Optional[float] = None
        if np.std(arr_y) > 0.0 and np.std(arr_x) > 0.0:
            corr = float(np.corrcoef(arr_y, arr_x)[0, 1])

        pair_id = f"{inst_y.trading_symbol}__{inst_x.trading_symbol}"
        candidates.append(
            PairCandidate(
                pair_id=pair_id,
                y_instrument_id=inst_y.instrument_id,
                x_instrument_id=inst_x.instrument_id,
                y_symbol=inst_y.trading_symbol,
                x_symbol=inst_x.trading_symbol,
                sector_y=inst_y.sector,
                sector_x=inst_x.sector,
                as_of_date=snapshot.as_of_date,
                train_start=train_start,
                train_end=train_end,
                overlapping_observations=len(common_dates),
                correlation=round(corr, 6) if corr is not None else None,
                source=snapshot.source,
            )
        )

    return candidates

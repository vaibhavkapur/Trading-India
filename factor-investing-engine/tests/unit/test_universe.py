from __future__ import annotations

from datetime import date, time
from typing import Dict, List, Optional

import pytest

from builders import make_tables, price_matrix, weekdays
from factor_engine.config import UniverseConfig
from factor_engine.domain.contracts import UniverseSnapshot
from factor_engine.domain.timeutil import decision_time_utc
from factor_engine.services import universe as rules
from factor_engine.services.universe import build_universe

N = 40
T = 30
DAYS = weekdays(date(2021, 6, 1), N)
CFG = UniverseConfig(
    eligible_series=("EQ",),
    min_listing_sessions=10,
    liquidity_window_sessions=5,
    min_median_traded_value_inr="1000",  # INR 1,000 = 100,000 paise
    min_price_inr="20",
)


def flat(close: int) -> List[Optional[int]]:
    return [close] * N


def snapshot(index: int = T, cfg: UniverseConfig = CFG) -> UniverseSnapshot:
    halted = flat(10_000)
    for i in (T - 2, T - 1, T):  # suspended for the last three sessions
        halted[i] = None
    new_listing: List[Optional[int]] = [None] * 25 + [10_000] * (N - 25)
    closes: Dict[str, List[Optional[int]]] = {
        "GOOD": flat(10_000),
        "EDGE": flat(2_000),  # exactly INR 20: not below the minimum
        "BE": flat(10_000),
        "NEW": new_listing,
        "HALT": halted,
        "PENNY": flat(1_995),
        "THIN": flat(10_000),
    }
    tables = make_tables(
        days=DAYS,
        instrument_specs={
            "GOOD": {"sector": "X"},
            "EDGE": {"sector": "Y"},
            "BE": {"series": "BE"},
            "NEW": {"listing_date": DAYS[25]},
            "HALT": {},
            "PENNY": {},
            "THIN": {},
        },
        closes=closes,
        # GOOD trades 100,000 shares a day (the builder default); THIN trades 9 shares, i.e.
        # INR 900 a day, just under the INR 1,000 threshold. EDGE sits exactly on it.
        volume={"THIN": 9, "EDGE": 50},
    )
    return build_universe(
        as_of_date=DAYS[index],
        decision_time=decision_time_utc(DAYS[index], time(15, 30)),
        prices=price_matrix(tables),
        instruments=tables["instruments"],
        cfg=cfg,
        dataset_id="hand-made",
    )


def test_members_and_sectors() -> None:
    universe = snapshot()
    assert universe.members == ("EDGE", "GOOD")
    assert universe.sectors == {"EDGE": "Y", "GOOD": "X"}
    assert universe.rules["min_price_inr"] == "20"
    assert universe.rules["rules_version"] == rules.UNIVERSE_RULES_VERSION


def test_every_exclusion_has_its_reason_codes() -> None:
    assert snapshot().exclusions == {
        "BE": (rules.REASON_SERIES,),
        "NEW": (rules.REASON_LISTING_HISTORY,),  # 6 sessions listed, 10 required
        # A suspension is both "no price today" and, with 3 of 5 sessions untraded, illiquid.
        "HALT": (rules.REASON_NO_PRICE, rules.REASON_LOW_LIQUIDITY),
        "PENNY": (rules.REASON_PRICE_BELOW_MIN,),
        "THIN": (rules.REASON_LOW_LIQUIDITY,),
    }


def test_listing_history_counts_sessions_up_to_the_as_of_date() -> None:
    assert "NEW" in snapshot(T + 3).exclusions  # 9 sessions
    assert "NEW" in snapshot(T + 4).members  # 10 sessions


def test_a_short_suspension_does_not_trip_the_median() -> None:
    # Three sessions after trading resumes, three of the last five sessions have traded again.
    later = snapshot(T + 3)
    assert "HALT" in later.members


def test_an_incomplete_liquidity_window_excludes_everything() -> None:
    early = snapshot(3)  # only four sessions of history, five required
    assert early.members == ()
    assert all(rules.REASON_LOW_LIQUIDITY in reasons for reasons in early.exclusions.values())


def test_snapshot_id_tracks_content_and_rules() -> None:
    assert snapshot().snapshot_id == snapshot().snapshot_id
    assert snapshot().snapshot_id != snapshot(T + 4).snapshot_id
    looser = UniverseConfig(
        min_listing_sessions=10,
        liquidity_window_sessions=5,
        min_median_traded_value_inr="1000",
        min_price_inr="10",
    )
    relaxed = snapshot(cfg=looser)
    assert "PENNY" in relaxed.members
    assert relaxed.snapshot_id != snapshot().snapshot_id


@pytest.mark.parametrize("series", [("EQ", "BE"), ("BE",)])
def test_series_filter_is_configurable(series: tuple) -> None:
    cfg = UniverseConfig(
        eligible_series=series,
        min_listing_sessions=10,
        liquidity_window_sessions=5,
        min_median_traded_value_inr="1000",
        min_price_inr="20",
    )
    universe = snapshot(cfg=cfg)
    assert "BE" in universe.members
    assert ("GOOD" in universe.members) == ("EQ" in series)

"""Factor formulas checked against an independent reference on a hand-made market.

The reference below is written from the formula text in ``domain.factor_definitions`` using
only the standard library, not from the engine's implementation.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, datetime, time
from typing import Any, Dict, List, Optional, Tuple

import polars as pl
import pytest

from builders import make_tables, price_matrix, quarter_row, weekdays, write_and_load
from factor_engine.config import FactorConfig, LagConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import STATUS_MISSING, STATUS_OK, FactorObservationSet
from factor_engine.domain.timeutil import UTC, decision_time_utc
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.factors import compute_observations, summarise_fundamentals

N_SESSIONS = 40
T = 30  # index of the as-of session
DAYS = weekdays(date(2021, 6, 1), N_SESSIONS)
AS_OF = DAYS[T]
DECISION_TIME = decision_time_utc(AS_OF, time(15, 30))
CLOSE_OF = [datetime.combine(d, time(10, 0)) for d in DAYS]  # 15:30 IST as naive UTC
FACTORS = FactorConfig(
    momentum_lookback_sessions=10,
    momentum_skip_sessions=2,
    volatility_window_sessions=10,
    volatility_min_observations=5,
)
LAGS = LagConfig()
QUARTERS = [date(2020, 6, 30), date(2020, 9, 30), date(2020, 12, 31), date(2021, 3, 31)]
PROFITS = [400_000_000, 500_000_000, 600_000_000, 700_000_000]
BOOKS = [9_000_000_000, 10_000_000_000, 11_000_000_000, 12_000_000_000]
DEBT = 3_000_000_000
SHARES = 2_000_000
LAST_RELEASE = datetime(2021, 5, 10, 6, 30)  # 31 March 2021 + 40 days


def closes(seed: int) -> List[Optional[int]]:
    return [10_000 + 10 * i + 5 * ((i * seed) % 23) for i in range(N_SESSIONS)]


def standard_quarters(instrument: str, **overrides: Any) -> List[Dict[str, Any]]:
    return [
        quarter_row(
            instrument,
            period,
            **{"net_profit": p, "book": b, "debt": DEBT, "shares": SHARES, **overrides},
        )
        for period, p, b in zip(QUARTERS, PROFITS, BOOKS)
    ]


def build() -> Tuple[Dict[str, pl.DataFrame], List[Dict[str, Any]]]:
    rows: List[Dict[str, Any]] = []
    rows += standard_quarters("A")
    # B: the September-2020 quarter was never filed, so the last four known quarters have a gap.
    rows += [
        quarter_row("B", period, net_profit=500_000_000, shares=SHARES)
        for period in (date(2020, 3, 31), date(2020, 6, 30), date(2020, 12, 31), date(2021, 3, 31))
    ]
    rows += standard_quarters("C", debt=None)
    rows += standard_quarters("D", book=-1_000_000_000)
    # E has no fundamentals at all.
    rows += standard_quarters("F")
    rows += standard_quarters("G")
    h = standard_quarters("H")
    h[1]["net_profit_paise"] = None
    rows += h

    f_closes = closes(11)
    f_closes[T] = None  # no trade on the as-of session
    g_closes: List[Optional[int]] = [None] * 27 + closes(13)[27:]  # listed four sessions ago
    tables = make_tables(
        days=DAYS,
        instrument_specs={name: {} for name in "ABCDEFGH"},
        closes={
            "A": closes(7),
            "B": closes(3),
            "C": closes(5),
            "D": closes(9),
            "E": closes(17),
            "F": f_closes,
            "G": g_closes,
            "H": closes(19),
        },
        fundamental_rows=rows,
    )
    return tables, rows


@pytest.fixture(scope="module")
def market(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    tables, _ = build()
    provider = write_and_load(tmp_path_factory.mktemp("factors"), tables)
    return {"provider": provider, "prices": price_matrix(tables), "tables": tables}


def observe(
    market: Dict[str, Any],
    *,
    decision_time: datetime = DECISION_TIME,
    lags: LagConfig = LAGS,
) -> FactorObservationSet:
    provider = market["provider"]
    return compute_observations(
        as_of_date=AS_OF,
        decision_time=decision_time,
        prices=market["prices"],
        fundamentals=provider.fundamentals_as_of(
            decision_time, lags.fundamentals_fallback_lag_days
        ),
        dataset_id=provider.dataset_id,
        lags=lags,
        factors=FACTORS,
        source="test",
    ).observations


def cell(observations: FactorObservationSet, instrument: str, factor_id: str) -> Dict[str, Any]:
    rows = observations.frame.filter(
        (pl.col("instrument_id") == instrument) & (pl.col("factor_id") == factor_id)
    ).to_dicts()
    assert len(rows) == 1
    return rows[0]


def test_every_instrument_gets_every_descriptor(market: Dict[str, Any]) -> None:
    observations = observe(market)
    assert observations.frame.height == 8 * len(fd.FACTOR_IDS)
    assert set(observations.frame["status"].unique()) == {STATUS_OK, STATUS_MISSING}
    assert observations.frame["observation_id"].n_unique() == observations.frame.height


def test_formulas_match_an_independent_reference(market: Dict[str, Any]) -> None:
    observations = observe(market)
    series = closes(7)
    market_cap = series[T] * SHARES  # paise
    log_returns = [math.log(series[i] / series[i - 1]) for i in range(T - 9, T + 1)]
    expected = {
        "earnings_yield": sum(PROFITS) / market_cap,
        "book_to_price": BOOKS[-1] / market_cap,
        "momentum_12_1": series[T - 2] / series[T - 10] - 1.0,
        "return_on_equity": sum(PROFITS) / (sum(BOOKS) / 4),
        "low_leverage": -DEBT / BOOKS[-1],
        "small_size": -math.log(market_cap / 100),  # market cap in rupees
        "low_volatility": -statistics.stdev(log_returns) * math.sqrt(252),
    }
    assert set(expected) == set(fd.FACTOR_IDS)
    for factor_id, value in expected.items():
        row = cell(observations, "A", factor_id)
        assert row["status"] == STATUS_OK, factor_id
        assert row["value"] == pytest.approx(value, rel=1e-12), factor_id
        assert row["factor_version"] == fd.DEFINITIONS_BY_ID[factor_id].version
    assert expected["low_leverage"] == -0.25


def test_availability_is_the_latest_input_time(market: Dict[str, Any]) -> None:
    observations = observe(market)
    expected = {
        # Price-dependent ratios become available at the close of the as-of session.
        "earnings_yield": CLOSE_OF[T],
        "book_to_price": CLOSE_OF[T],
        "small_size": CLOSE_OF[T],
        "low_volatility": CLOSE_OF[T],
        # Momentum's last input is the close two sessions back.
        "momentum_12_1": CLOSE_OF[T - 2],
        # Pure fundamentals: the release of the latest quarter used.
        "return_on_equity": LAST_RELEASE,
        "low_leverage": LAST_RELEASE,
    }
    for factor_id, available_at in expected.items():
        assert cell(observations, "A", factor_id)["available_at_utc"] == available_at, factor_id
    assert observations.as_of == DECISION_TIME
    assert datetime(AS_OF.year, AS_OF.month, AS_OF.day, 10, 0, tzinfo=UTC) == DECISION_TIME


@pytest.mark.parametrize(
    ("instrument", "factor_id", "reason"),
    [
        ("B", "earnings_yield", fd.REASON_INCOMPLETE_TTM),
        ("B", "return_on_equity", fd.REASON_INCOMPLETE_TTM),
        ("C", "low_leverage", fd.REASON_NULL_INPUT),
        ("D", "book_to_price", fd.REASON_NON_POSITIVE_BOOK),
        ("D", "return_on_equity", fd.REASON_NON_POSITIVE_BOOK),
        ("D", "low_leverage", fd.REASON_NON_POSITIVE_BOOK),
        ("E", "earnings_yield", fd.REASON_NO_FUNDAMENTALS),
        ("E", "book_to_price", fd.REASON_NO_FUNDAMENTALS),
        ("E", "return_on_equity", fd.REASON_NO_FUNDAMENTALS),
        ("E", "low_leverage", fd.REASON_NO_FUNDAMENTALS),
        ("E", "small_size", fd.REASON_NO_FUNDAMENTALS),
        ("F", "earnings_yield", fd.REASON_NO_PRICE),
        ("F", "book_to_price", fd.REASON_NO_PRICE),
        ("F", "small_size", fd.REASON_NO_PRICE),
        ("G", "momentum_12_1", fd.REASON_INSUFFICIENT_HISTORY),
        ("G", "low_volatility", fd.REASON_INSUFFICIENT_HISTORY),
        ("H", "earnings_yield", fd.REASON_NULL_INPUT),
        ("H", "return_on_equity", fd.REASON_NULL_INPUT),
    ],
)
def test_missing_values_carry_a_reason_and_no_value(
    market: Dict[str, Any], instrument: str, factor_id: str, reason: str
) -> None:
    row = cell(observe(market), instrument, factor_id)
    assert row["status"] == STATUS_MISSING
    assert row["missing_reason"] == reason
    assert row["value"] is None and row["available_at_utc"] is None
    assert reason in fd.DEFINITIONS_BY_ID[factor_id].missing_when


@pytest.mark.parametrize(
    ("instrument", "factor_id"),
    [
        ("B", "book_to_price"),  # a filing gap does not hide the latest balance sheet
        ("B", "small_size"),
        ("C", "book_to_price"),
        ("D", "earnings_yield"),  # negative book equity does not make earnings yield undefined
        ("E", "momentum_12_1"),
        ("E", "low_volatility"),
        ("F", "return_on_equity"),  # needs no price
        ("F", "momentum_12_1"),  # its inputs are older closes, which exist
        ("F", "low_volatility"),
        ("G", "earnings_yield"),
        ("H", "book_to_price"),
    ],
)
def test_one_missing_input_does_not_blank_unrelated_descriptors(
    market: Dict[str, Any], instrument: str, factor_id: str
) -> None:
    row = cell(observe(market), instrument, factor_id)
    assert row["status"] == STATUS_OK and row["missing_reason"] is None
    assert math.isfinite(row["value"])


def test_volatility_availability_tracks_the_last_close_used(market: Dict[str, Any]) -> None:
    # F did not trade on the as-of session, so its last usable close is the previous one.
    assert cell(observe(market), "F", "low_volatility")["available_at_utc"] == CLOSE_OF[T - 1]


def test_old_fundamentals_are_stale_not_silently_reused(market: Dict[str, Any]) -> None:
    age_days = (AS_OF - QUARTERS[-1]).days
    stale = observe(market, lags=LagConfig(max_fundamental_age_days=age_days - 1))
    for factor_id in (
        "earnings_yield",
        "book_to_price",
        "return_on_equity",
        "low_leverage",
        "small_size",
    ):
        row = cell(stale, "A", factor_id)
        assert row["missing_reason"] == fd.REASON_STALE_FUNDAMENTALS, factor_id
    assert cell(stale, "A", "momentum_12_1")["status"] == STATUS_OK
    fresh = observe(market, lags=LagConfig(max_fundamental_age_days=age_days))
    assert cell(fresh, "A", "earnings_yield")["status"] == STATUS_OK


def test_deciding_before_the_close_is_a_lookahead_violation(market: Dict[str, Any]) -> None:
    with pytest.raises(EngineError) as excinfo:
        observe(market, decision_time=decision_time_utc(AS_OF, time(9, 15)))
    assert excinfo.value.code is ErrorCode.LOOKAHEAD_VIOLATION
    assert excinfo.value.details["count"] > 0


def test_unreleased_quarter_is_not_in_the_trailing_sum(market: Dict[str, Any]) -> None:
    # Decide just before the March-2021 results were released: the last four *known* quarters
    # then start one quarter earlier, which A does not have, so only three are known.
    provider = market["provider"]
    before = datetime(2021, 5, 10, 6, 29, tzinfo=UTC)
    summary = summarise_fundamentals(provider.fundamentals_as_of(before, 60))
    assert summary["A"]["n_quarters"] == 3
    assert summary["A"]["latest_period_end"] == date(2020, 12, 31)
    assert summary["A"]["ttm_net_profit_paise"] == sum(PROFITS[:3])
    after = summarise_fundamentals(provider.fundamentals_as_of(DECISION_TIME, 60))
    assert after["A"]["n_quarters"] == 4 and after["A"]["quarter_span"] == 3
    assert after["B"]["n_quarters"] == 4 and after["B"]["quarter_span"] == 4  # the gap
    assert "E" not in after

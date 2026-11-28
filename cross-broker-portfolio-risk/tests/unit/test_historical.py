"""M4: historical risk metrics and their minimum data requirements."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest

from cross_broker_risk.domain.historical import (
    HistoricalRules,
    ReturnsTable,
    historical_risk,
    tail_count,
)
from cross_broker_risk.domain.models import HistoricalStatus
from cross_broker_risk.errors import ErrorCode

D = Decimal
END = date(2026, 11, 26)
VALUATION_DATE = date(2026, 11, 27)


def rules(lookback=30, levels=("0.90",), max_age=5):
    return HistoricalRules(
        lookback_observations=lookback,
        confidence_levels=tuple(D(level) for level in levels),
        max_history_age_days=max_age,
        trading_days_per_year=252,
    )


def table(columns: dict[str, list[float]], end: date = END, missing=(), dropped=0):
    keys = tuple(columns)
    matrix = np.array([columns[k] for k in keys], dtype=np.float64).T
    count = matrix.shape[0]
    dates = tuple(end - timedelta(days=count - 1 - i) for i in range(count))
    return ReturnsTable(keys, dates, matrix, tuple(missing), dropped)


@pytest.mark.parametrize(
    "observations, confidence, expected",
    [
        (250, "0.99", 3),  # 2.5 rounds up
        (250, "0.95", 13),  # 12.5 rounds up
        (300, "0.99", 3),  # exactly 3; binary floats would give 4
        (100, "0.99", 1),
        (30, "0.999", 1),  # never fewer than one observation
    ],
)
def test_tail_count_uses_exact_arithmetic(observations, confidence, expected):
    assert tail_count(observations, D(confidence)) == expected


def test_var_and_es_on_a_hand_checkable_series():
    # 30 days of returns for one underlying with exposure 1000:
    # P&L = -15, -14, ..., +14. At 90% confidence k = ceil(30 x 0.1) = 3.
    returns = [(i - 15) / 1000 for i in range(30)]
    result = historical_risk(
        {"A": D("1000")}, table({"A": returns}), VALUATION_DATE, rules(), False
    )
    assert result.status is HistoricalStatus.COMPUTED
    (tail,) = result.tail_metrics
    assert tail.tail_observations == 3
    assert tail.var == D("13.00")  # third-worst loss
    assert tail.expected_shortfall == D("14.00")  # mean of 15, 14, 13
    assert result.observations == 30
    assert result.window_end == END


def test_offsetting_exposures_to_the_same_returns_cancel():
    returns = [(i - 15) / 1000 for i in range(30)]
    result = historical_risk(
        {"A": D("1000"), "B": D("-1000")},
        table({"A": returns, "B": returns}),
        VALUATION_DATE,
        rules(),
        False,
    )
    assert result.tail_metrics[0].var == 0
    assert result.daily_volatility == 0


def test_only_the_most_recent_lookback_window_is_used():
    old_crash = [-0.50] * 10
    recent = [0.001] * 30
    result = historical_risk(
        {"A": D("1000")}, table({"A": old_crash + recent}), VALUATION_DATE, rules(), False
    )
    assert result.observations == 30
    assert result.tail_metrics[0].var == D("-1.00")  # every day in the window was a gain
    assert result.window_start == END - timedelta(days=29)


def test_annualised_volatility_scales_by_root_252():
    returns = [0.01 if i % 2 else -0.01 for i in range(30)]
    result = historical_risk(
        {"A": D("1000")}, table({"A": returns}), VALUATION_DATE, rules(), False
    )
    # Annualised from the unrounded daily figure, so compare the ratio loosely
    # instead of re-deriving it from the paise-rounded daily volatility.
    ratio = float(result.annualised_volatility) / float(result.daily_volatility)
    assert ratio == pytest.approx(252**0.5, rel=1e-3)


def test_too_few_observations_is_refused():
    result = historical_risk(
        {"A": D("1000")}, table({"A": [0.01] * 29}), VALUATION_DATE, rules(lookback=30), False
    )
    assert result.status is HistoricalStatus.UNAVAILABLE
    assert result.reason is ErrorCode.INSUFFICIENT_HISTORY
    assert "29" in result.detail and "30" in result.detail
    assert result.tail_metrics == ()


def test_underlying_without_history_is_refused_and_named():
    result = historical_risk(
        {"A": D("1000"), "NEWLY_LISTED": D("50")},
        table({"A": [0.01] * 30}, missing=("NEWLY_LISTED",)),
        VALUATION_DATE,
        rules(),
        False,
    )
    assert result.reason is ErrorCode.INSUFFICIENT_HISTORY
    assert "NEWLY_LISTED" in result.detail


def test_exposure_missing_from_the_table_is_detected_even_if_not_declared():
    result = historical_risk(
        {"A": D("1000"), "B": D("50")}, table({"A": [0.01] * 30}), VALUATION_DATE, rules(), False
    )
    assert result.reason is ErrorCode.INSUFFICIENT_HISTORY and "B" in result.detail


def test_zero_exposure_underlyings_do_not_need_history():
    result = historical_risk(
        {"A": D("1000"), "FLAT": D("0")}, table({"A": [0.01] * 30}), VALUATION_DATE, rules(), False
    )
    assert result.status is HistoricalStatus.COMPUTED
    assert result.underlyings == ("A",)


@pytest.mark.parametrize("age_days, ok", [(5, True), (6, False)])
def test_stale_history_boundary(age_days, ok):
    end = VALUATION_DATE - timedelta(days=age_days)
    result = historical_risk(
        {"A": D("1000")},
        table({"A": [0.01] * 30}, end=end),
        VALUATION_DATE,
        rules(max_age=5),
        False,
    )
    assert (result.status is HistoricalStatus.COMPUTED) is ok
    if not ok:
        assert result.reason is ErrorCode.STALE_INPUT


def test_no_history_source_and_no_exposure_are_reported_distinctly():
    no_source = historical_risk({"A": D("1")}, None, VALUATION_DATE, rules(), False)
    no_exposure = historical_risk({}, None, VALUATION_DATE, rules(), False)
    assert no_source.reason is ErrorCode.SOURCE_UNAVAILABLE
    assert no_exposure.reason is ErrorCode.INVALID_INPUT


def test_partial_data_flag_is_carried_through():
    computed = historical_risk(
        {"A": D("1000")}, table({"A": [0.01] * 30}), VALUATION_DATE, rules(), True
    )
    refused = historical_risk({"A": D("1")}, None, VALUATION_DATE, rules(), True)
    assert computed.based_on_partial_data and refused.based_on_partial_data

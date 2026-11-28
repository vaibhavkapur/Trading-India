"""Unit tests for M2 cointegration, multiple-testing adjustment, and M3 signal rules."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from decimal import Decimal

import numpy as np
import pytest

from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.config import (
    BacktestConfig,
    CointegrationConfig,
    MultipleTestingMethod,
    UniverseFilterConfig,
)
from stat_arb.domain.contracts import CointegrationFit, HedgeRatio, SignalAction
from stat_arb.errors import ErrorCode, StatArbError
from stat_arb.services.cointegration import (
    adjust_pvalues,
    estimate_ou_half_life,
    fit_cointegration_batch,
)
from stat_arb.services.signals import evaluate_signal
from stat_arb.services.universe import build_point_in_time_universe, screen_pair_candidates

pytestmark = pytest.mark.unit


def test_multiple_testing_adjustments_bh_and_bonferroni() -> None:
    pvals = [0.001, 0.02, 0.04, 0.50]
    bh = adjust_pvalues(pvals, MultipleTestingMethod.BENJAMINI_HOCHBERG)
    bonf = adjust_pvalues(pvals, MultipleTestingMethod.BONFERRONI)

    assert bh[0] == pytest.approx(0.004)
    assert bh[1] == pytest.approx(0.04)
    assert bh[2] == pytest.approx(0.0533333, rel=1e-4)
    assert bh[3] == pytest.approx(0.50)

    assert bonf == [
        pytest.approx(0.004),
        pytest.approx(0.08),
        pytest.approx(0.16),
        pytest.approx(1.0),
    ]

    with pytest.raises(StatArbError) as exc_info:
        adjust_pvalues([-0.01], MultipleTestingMethod.BENJAMINI_HOCHBERG)
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_estimate_ou_half_life_recovers_mean_reversion_and_rejects_random_walk() -> None:
    rng = np.random.default_rng(42)
    n = 400
    true_hl = 8.0
    phi = math.exp(-math.log(2.0) / true_hl)
    spread = np.zeros(n)
    for t in range(1, n):
        spread[t] = phi * spread[t - 1] + rng.normal(0.0, 1.0)
    est = estimate_ou_half_life(spread)
    assert est is not None
    assert 4.0 <= est <= 14.0

    # Explosive series has no mean-reversion half-life
    explosive = np.cumprod(np.full(50, 1.03))
    assert estimate_ou_half_life(explosive) is None


def test_lookahead_guard_blocks_future_bars_in_cointegration_fit(
    fixture_adapter: DuckDBFixtureAdapter,
) -> None:
    dates = fixture_adapter.get_trading_dates()
    train_start, train_end = dates[0], dates[179]
    snap = build_point_in_time_universe(
        fixture_adapter, fixture_adapter, train_end, train_start, UniverseFilterConfig()
    )
    ids = [i.instrument_id for i in snap.eligible_instruments]
    train_bars = fixture_adapter.get_bars_frame(ids, train_start, train_end)
    candidates = screen_pair_candidates(snap, train_bars, train_start, train_end)

    # Deliberately pass bars extending past train_end into fit_cointegration_batch
    leaked_bars = fixture_adapter.get_bars_frame(ids, train_start, dates[220])
    with pytest.raises(StatArbError) as exc_info:
        fit_cointegration_batch(
            candidates, leaked_bars, train_start, train_end, CointegrationConfig()
        )
    assert exc_info.value.code == ErrorCode.LOOKAHEAD_VIOLATION


def test_signal_state_machine_entry_exit_stop_loss_and_lookahead() -> None:
    fit = CointegrationFit(
        fit_id="fit_test",
        pair_id="Y__X",
        train_start=date(2024, 4, 1),
        train_end=date(2024, 12, 31),
        hedge_ratio=HedgeRatio(
            pair_id="Y__X",
            train_start=date(2024, 4, 1),
            train_end=date(2024, 12, 31),
            beta=Decimal("1.000000"),
            intercept=Decimal("0.000000"),
            beta_std_error=Decimal("0.010000"),
            r_squared=0.98,
            use_log_prices=False,
            observations=180,
        ),
        eg_test_stat=-5.1,
        eg_pvalue=0.0005,
        adf_test_stat=-5.2,
        adf_pvalue=0.0001,
        adjusted_pvalue=0.002,
        multiple_testing_method="benjamini_hochberg",
        num_hypotheses_tested=4,
        half_life_days=7.0,
        spread_mean=Decimal("0.000000"),
        spread_std=Decimal("10.000000"),
        selected=True,
        rejection_reasons=(),
    )
    cfg = BacktestConfig(
        entry_zscore=2.0, exit_zscore=0.5, stop_loss_zscore=4.0, max_holding_days=10
    )
    obs = datetime(2025, 1, 2, 10, 0, tzinfo=timezone.utc)

    # Reject signal on or before train_end
    with pytest.raises(StatArbError) as exc_info:
        evaluate_signal(fit, date(2024, 12, 31), obs, Decimal("100"), Decimal("100"), 0, 0, cfg)
    assert exc_info.value.code == ErrorCode.LOOKAHEAD_VIOLATION

    # z = -2.5 -> ENTER_LONG_SPREAD
    s_enter = evaluate_signal(
        fit, date(2025, 1, 2), obs, Decimal("975"), Decimal("1000"), 0, 0, cfg
    )
    assert s_enter.action == SignalAction.ENTER_LONG_SPREAD
    assert s_enter.position_direction == 1

    # z = -0.2 while long -> EXIT
    s_exit = evaluate_signal(fit, date(2025, 1, 5), obs, Decimal("998"), Decimal("1000"), 1, 3, cfg)
    assert s_exit.action == SignalAction.EXIT
    assert s_exit.position_direction == 0

    # z = -4.5 while long -> STOP_LOSS
    s_stop = evaluate_signal(fit, date(2025, 1, 5), obs, Decimal("955"), Decimal("1000"), 1, 3, cfg)
    assert s_stop.action == SignalAction.STOP_LOSS
    assert s_stop.position_direction == 0

    # Max holding days reached -> EXIT
    s_max = evaluate_signal(
        fit, date(2025, 1, 15), obs, Decimal("985"), Decimal("1000"), 1, 10, cfg
    )
    assert s_max.action == SignalAction.EXIT
    assert "MAX_HOLDING_DAYS" in s_max.reason

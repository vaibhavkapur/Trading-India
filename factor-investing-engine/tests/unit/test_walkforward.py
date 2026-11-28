from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List

import numpy as np
import pytest

from factor_engine.config import WalkForwardConfig
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.walkforward import BASELINE, build_folds, evaluate, window_metrics


def weekdays_between(start: date, end: date) -> List[date]:
    days, day = [], start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def nav_from(dates: List[date], daily_return_by_month: Dict[int, float]) -> np.ndarray:
    """NAV starting at 100 on the first date; each later date earns its month's daily return."""
    nav = [100.0]
    for day in dates[1:]:
        nav.append(nav[-1] * (1.0 + daily_return_by_month[day.month]))
    return np.array(nav)


YEAR = weekdays_between(date(2020, 1, 1), date(2020, 12, 31))


def test_folds_roll_over_whole_calendar_months() -> None:
    cfg = WalkForwardConfig(train_months=6, test_months=3, step_months=3)
    folds = build_folds(YEAR, cfg)
    assert [f.index for f in folds] == [1, 2]
    first, second = folds
    assert (first.train_start, first.train_end) == (date(2020, 1, 1), date(2020, 6, 30))
    assert (first.test_start, first.test_end) == (date(2020, 7, 1), date(2020, 9, 30))
    assert (second.train_start, second.train_end) == (date(2020, 4, 1), date(2020, 9, 30))
    assert (second.test_start, second.test_end) == (date(2020, 10, 1), date(2020, 12, 31))
    assert first.to_dict() == {
        "fold": 1,
        "train_window": {"start": "2020-01-01", "end": "2020-06-30"},
        "test_window": {"start": "2020-07-01", "end": "2020-09-30"},
    }


def test_fold_boundaries_are_sessions_not_calendar_month_ends() -> None:
    # February 2020 ends on a Saturday and March starts on a Sunday.
    folds = build_folds(YEAR, WalkForwardConfig(train_months=2, test_months=1, step_months=12))
    assert folds[0].train_end == date(2020, 2, 28)
    assert folds[0].test_start == date(2020, 3, 2)


def test_test_windows_never_overlap_their_training_window() -> None:
    for step in (1, 2, 5):
        folds = build_folds(
            YEAR, WalkForwardConfig(train_months=4, test_months=2, step_months=step)
        )
        assert len(folds) == (12 - 6) // step + 1
        for fold in folds:
            assert fold.train_start <= fold.train_end < fold.test_start <= fold.test_end


def test_history_shorter_than_one_fold_is_a_configuration_error() -> None:
    with pytest.raises(EngineError) as excinfo:
        build_folds(YEAR, WalkForwardConfig(train_months=10, test_months=3, step_months=3))
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert excinfo.value.details == {"months_available": 12, "months_needed": 13}


def test_window_metrics_use_the_point_before_the_window_as_base() -> None:
    dates = weekdays_between(date(2021, 6, 1), date(2021, 6, 7))  # five sessions
    nav = np.array([100.0, 110.0, 121.0, 133.1, 146.41])
    benchmark = np.array([100.0, 101.0, 102.01, 103.0301, 104.060401])
    inner = window_metrics(dates, nav, benchmark, dates[2], dates[3])
    # Base is the close of dates[1], so the window holds the returns of dates[2] and dates[3].
    assert inner["net_return"] == pytest.approx(133.1 / 110.0 - 1)
    assert inner["benchmark_return"] == pytest.approx(1.01**2 - 1)
    assert inner["active_return"] == pytest.approx(1.21 - 1.0201)
    assert inner["max_drawdown"] == 0.0
    # A window that starts on the first date has no earlier point; it starts from that date.
    from_start = window_metrics(dates, nav, benchmark, dates[0], dates[1])
    assert from_start["net_return"] == pytest.approx(0.10)
    # Bounds need not be sessions.
    weekend = window_metrics(dates, nav, benchmark, date(2021, 6, 5), date(2021, 6, 30))
    assert weekend["net_return"] == pytest.approx(146.41 / 133.1 - 1)
    with pytest.raises(EngineError) as excinfo:
        window_metrics(dates, nav, benchmark, date(2021, 7, 1), date(2021, 7, 31))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


FOUR_MONTHS = weekdays_between(date(2021, 1, 1), date(2021, 4, 30))
CFG = WalkForwardConfig(
    train_months=2, test_months=1, step_months=1, selection_metric="active_return"
)
BENCHMARK = nav_from(FOUR_MONTHS, {1: 0.0005, 2: 0.0005, 3: 0.0005, 4: 0.0005})
STEADY = nav_from(FOUR_MONTHS, {1: 0.001, 2: 0.001, 3: 0.001, 4: 0.001})
# Strong in January and February, flat in March, strong again in April.
STREAKY = nav_from(FOUR_MONTHS, {1: 0.002, 2: 0.002, 3: 0.0, 4: 0.003})


def month_return(nav: np.ndarray, month: int) -> float:
    inside = [i for i, day in enumerate(FOUR_MONTHS) if day.month == month]
    return float(nav[inside[-1]] / nav[max(inside[0] - 1, 0)] - 1.0)


def test_selection_uses_the_training_window_only() -> None:
    report = evaluate(FOUR_MONTHS, {BASELINE: STEADY, "streaky": STREAKY}, BENCHMARK, CFG)
    assert report["selection_metric"] == "active_return"
    first, second = report["folds"]

    # Fold 1 trains on January-February, where the streaky variant looks better. It is then
    # the worse of the two in March.
    assert first["train_window"] == {"start": "2021-01-01", "end": "2021-02-26"}
    assert first["test_window"] == {"start": "2021-03-01", "end": "2021-03-31"}
    assert first["selected_variant"] == "streaky"
    assert first["selected_rank_in_test"] == 2 and first["variants_compared"] == 2
    assert first["train"]["streaky"]["active_return"] > first["train"][BASELINE]["active_return"]
    assert first["test"]["streaky"]["net_return"] == pytest.approx(0.0, abs=1e-12)
    assert first["test"][BASELINE]["net_return"] == pytest.approx(month_return(STEADY, 3))

    # Fold 2 trains on February-March, where the flat March drags the streaky variant below
    # the baseline. The baseline is selected and then loses to it in April.
    assert second["selected_variant"] == BASELINE
    assert second["selected_rank_in_test"] == 2
    assert second["test"]["streaky"]["net_return"] == pytest.approx(month_return(STREAKY, 4))

    stitched = report["stitched_out_of_sample_return"]
    assert stitched["selected"] == pytest.approx(
        (1 + month_return(STREAKY, 3)) * (1 + month_return(STEADY, 4)) - 1
    )
    assert stitched[BASELINE] == pytest.approx(
        (1 + month_return(STEADY, 3)) * (1 + month_return(STEADY, 4)) - 1
    )
    assert stitched["benchmark"] == pytest.approx(
        (1 + month_return(BENCHMARK, 3)) * (1 + month_return(BENCHMARK, 4)) - 1
    )
    assert stitched["selected"] < stitched[BASELINE]  # in-sample preference did not carry over
    assert len(report["limitations"]) == 3


def test_ties_and_undefined_metrics_fall_back_to_the_baseline() -> None:
    tied = evaluate(FOUR_MONTHS, {BASELINE: STEADY, "copy": STEADY.copy()}, BENCHMARK, CFG)
    assert [fold["selected_variant"] for fold in tied["folds"]] == [BASELINE, BASELINE]
    assert [fold["selected_rank_in_test"] for fold in tied["folds"]] == [1, 1]

    # A variant that tracks the benchmark exactly has no information ratio (0 / 0). An
    # undefined score never beats a defined one, whatever its sign.
    by_ir = WalkForwardConfig(
        train_months=2, test_months=1, step_months=1, selection_metric="information_ratio"
    )
    wobble = np.array([1.0 + 0.0004 * ((i % 3) - 1) for i in range(len(FOUR_MONTHS))])
    lagging = nav_from(FOUR_MONTHS, {1: 0.0002, 2: 0.0002, 3: 0.0002, 4: 0.0002}) * wobble
    report = evaluate(
        FOUR_MONTHS, {BASELINE: lagging, "index_hugger": BENCHMARK.copy()}, BENCHMARK, by_ir
    )
    for fold in report["folds"]:
        assert fold["train"]["index_hugger"]["information_ratio"] is None
        assert fold["train"][BASELINE]["information_ratio"] < 0
        assert fold["selected_variant"] == BASELINE


def test_walk_forward_needs_a_baseline_series() -> None:
    with pytest.raises(EngineError) as excinfo:
        evaluate(FOUR_MONTHS, {"only_variant": STEADY}, BENCHMARK, CFG)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT

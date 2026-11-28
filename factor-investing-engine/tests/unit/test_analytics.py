from __future__ import annotations

import math
import statistics
from datetime import date
from typing import Dict, List, Optional

import numpy as np
import pytest

from builders import AS_OF, observation_set, universe_of, weekdays
from factor_engine.config import FactorConfig, RankingConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import PortfolioWeights
from factor_engine.domain.money import PPM
from factor_engine.services.analytics import (
    drawdown_series,
    exposure_snapshot,
    max_drawdown,
    performance_stats,
    relative_stats,
    summarise_exposures,
)
from factor_engine.services.ranking import rank_universe
from factor_engine.services.signals import Signal

DAYS = weekdays(date(2021, 6, 1), 6)
ANNUAL = math.sqrt(252)


def test_drawdown_series_and_deepest_drawdown() -> None:
    nav = np.array([100.0, 120.0, 90.0, 108.0, 130.0])
    assert drawdown_series(nav).tolist() == pytest.approx([0.0, 0.0, -0.25, -0.10, 0.0])
    assert max_drawdown(nav, DAYS[:5]) == {
        "depth": pytest.approx(-0.25),
        "peak_date": DAYS[1].isoformat(),
        "trough_date": DAYS[2].isoformat(),
        "recovery_date": DAYS[4].isoformat(),
        "sessions_peak_to_trough": 1,
        "sessions_trough_to_recovery": 2,
    }


def test_unrecovered_and_absent_drawdowns_are_reported_as_such() -> None:
    unrecovered = max_drawdown(np.array([100.0, 120.0, 90.0, 119.0]), DAYS[:4])
    assert unrecovered["depth"] == pytest.approx(-0.25)
    assert unrecovered["recovery_date"] is None
    assert unrecovered["sessions_trough_to_recovery"] is None  # unknown, not zero
    none = max_drawdown(np.array([100.0, 100.0, 105.0]), DAYS[:3])
    assert none["depth"] == 0.0 and none["peak_date"] is None and none["trough_date"] is None
    # Of two equally deep drawdowns the first is reported.
    twice = max_drawdown(np.array([100.0, 80.0, 100.0, 80.0, 100.0]), DAYS[:5])
    assert (twice["peak_date"], twice["trough_date"]) == (DAYS[0].isoformat(), DAYS[1].isoformat())


def test_performance_stats_match_a_hand_calculation() -> None:
    nav = np.array([100.0, 110.0, 99.0, 108.9])
    returns = [0.10, -0.10, 0.10]
    stats = performance_stats(nav, DAYS[:4])
    assert stats["sessions"] == 3
    assert (stats["start_date"], stats["end_date"]) == (DAYS[0].isoformat(), DAYS[3].isoformat())
    assert stats["total_return"] == pytest.approx(0.089)
    assert stats["annualised_return"] == pytest.approx(1.089 ** (252 / 3) - 1)
    stdev = statistics.stdev(returns)  # sample standard deviation (ddof = 1)
    assert stats["annualised_volatility"] == pytest.approx(stdev * ANNUAL)
    assert stats["sharpe_ratio_rf0"] == pytest.approx(statistics.fmean(returns) / stdev * ANNUAL)
    assert stats["max_drawdown"]["depth"] == pytest.approx(-0.10)


def test_undefined_statistics_are_none_not_zero() -> None:
    single = performance_stats(np.array([100.0, 101.0]), DAYS[:2])
    assert single["total_return"] == pytest.approx(0.01)
    assert single["annualised_volatility"] is None and single["sharpe_ratio_rf0"] is None
    flat = performance_stats(np.array([100.0, 100.0, 100.0]), DAYS[:3])
    assert flat["annualised_volatility"] == 0.0  # defined, and genuinely zero
    assert flat["sharpe_ratio_rf0"] is None  # 0 / 0 is undefined
    for bad_nav, bad_dates in ((np.array([100.0]), DAYS[:1]), (np.array([1.0, 2.0]), DAYS[:3])):
        with pytest.raises(ValueError):
            performance_stats(bad_nav, bad_dates)


def test_relative_stats_match_a_hand_calculation() -> None:
    port_r = [0.02, -0.01, 0.03, 0.00]
    bench_r = [0.01, -0.02, 0.01, 0.01]
    nav = np.cumprod([100.0] + [1 + r for r in port_r])
    benchmark = np.cumprod([50.0] + [1 + r for r in bench_r])
    stats = relative_stats(nav, benchmark)

    active = [p - b for p, b in zip(port_r, bench_r)]
    te_daily = statistics.stdev(active)
    mean_p, mean_b = statistics.fmean(port_r), statistics.fmean(bench_r)
    covariance = sum((p - mean_p) * (b - mean_b) for p, b in zip(port_r, bench_r)) / 3
    port_growth, bench_growth = nav[-1] / nav[0], benchmark[-1] / benchmark[0]
    assert stats["benchmark_total_return"] == pytest.approx(bench_growth - 1)
    assert stats["active_total_return"] == pytest.approx(port_growth - bench_growth)
    assert stats["active_annualised_return"] == pytest.approx(
        port_growth ** (252 / 4) - bench_growth ** (252 / 4)
    )
    assert stats["tracking_error"] == pytest.approx(te_daily * ANNUAL)
    assert stats["information_ratio"] == pytest.approx(statistics.fmean(active) / te_daily * ANNUAL)
    assert stats["beta"] == pytest.approx(covariance / statistics.variance(bench_r))
    assert stats["correlation"] == pytest.approx(
        covariance / (statistics.stdev(port_r) * statistics.stdev(bench_r))
    )


def test_relative_stats_edge_cases() -> None:
    benchmark = np.array([100.0, 102.0, 101.0, 104.0])
    tracking = relative_stats(benchmark * 3.0, benchmark)  # same returns, different scale
    assert tracking["tracking_error"] == pytest.approx(0.0, abs=1e-12)
    assert tracking["beta"] == pytest.approx(1.0) and tracking["correlation"] == pytest.approx(1.0)
    assert tracking["active_total_return"] == pytest.approx(0.0)

    flat_benchmark = relative_stats(benchmark, np.array([100.0] * 4))
    assert flat_benchmark["beta"] is None and flat_benchmark["correlation"] is None
    assert flat_benchmark["tracking_error"] is not None

    short = relative_stats(np.array([100.0, 101.0]), np.array([100.0, 100.5]))
    assert short["tracking_error"] is None and short["information_ratio"] is None
    assert short["beta"] is None and short["correlation"] is None
    assert short["active_total_return"] == pytest.approx(0.005)
    with pytest.raises(ValueError):
        relative_stats(np.array([1.0, 2.0, 3.0]), np.array([1.0, 2.0]))


def test_identical_series_have_no_information_ratio() -> None:
    nav = np.array([100.0, 101.0, 100.5, 102.0])
    assert relative_stats(nav, nav.copy())["information_ratio"] is None


# --- exposure ----------------------------------------------------------------------------------

SECTORS = {"A": "X", "B": "X", "C": "X", "D": "Y", "E": "Y", "F": "Y"}


def descriptors(level: float) -> Dict[str, Optional[float]]:
    return {factor_id: level for factor_id in fd.FACTOR_IDS}


def make_signal() -> Signal:
    # Every descriptor rises from A to F, so every group score does too.
    values = {name: descriptors(float(i + 1)) for i, name in enumerate(SECTORS)}
    universe = universe_of(SECTORS)
    observations = observation_set(values)
    ranking = rank_universe(
        observations,
        universe,
        RankingConfig(
            winsor_lower_quantile=0.0, winsor_upper_quantile=1.0, neutralization="universe"
        ),
        FactorConfig(),
    )
    return Signal(
        signal_date=AS_OF.date(),
        decision_time=AS_OF,
        universe=universe,
        observations=observations,
        market_cap_paise={},
        ranking=ranking,
    )


def portfolio(weights_ppm: Dict[str, int], sectors: Dict[str, str]) -> PortfolioWeights:
    return PortfolioWeights(
        portfolio_id="pf_exposure",
        as_of=AS_OF,
        universe_snapshot_id="uni",
        weights_ppm=weights_ppm,
        cash_ppm=PPM - sum(weights_ppm.values()),
        sectors=sectors,
        name_cap_ppm=PPM,
        sector_cap_ppm=PPM,
    ).validate()


def test_exposure_is_the_weighted_score_relative_to_the_universe() -> None:
    signal = make_signal()
    scores = dict(signal.ranking.frame.select("instrument_id", "score__value").iter_rows())
    assert scores["F"] > scores["E"] > scores["A"]
    held = portfolio({"F": 600_000, "E": 200_000}, {"F": "Y", "E": "Y"})  # 20% cash
    snapshot = exposure_snapshot(signal, held)
    assert snapshot["signal_date"] == "2021-06-30" and snapshot["portfolio_id"] == "pf_exposure"

    value = snapshot["factor_exposure"]["value"]
    # Weights are renormalised over the invested part: 75% F, 25% E.
    assert value["portfolio"] == pytest.approx(0.75 * scores["F"] + 0.25 * scores["E"])
    assert value["universe"] == pytest.approx(statistics.fmean(scores.values()), abs=1e-12)
    assert value["active"] == pytest.approx(value["portfolio"] - value["universe"])
    assert value["active"] > 0 and value["unscored_weight"] == pytest.approx(0.0)
    assert set(snapshot["factor_exposure"]) == set(fd.FACTOR_GROUPS)
    # Universe is half X, half Y; the portfolio is all Y.
    assert snapshot["sector_active_weight"] == pytest.approx({"X": -0.5, "Y": 0.5})


def test_holdings_without_a_score_are_reported_not_assumed_neutral() -> None:
    signal = make_signal()
    scores = dict(signal.ranking.frame.select("instrument_id", "score__momentum").iter_rows())
    # Z is a frozen holding outside the universe: it has a sector but no scores.
    held = portfolio({"F": 500_000, "Z": 500_000}, {"F": "Y", "Z": "W"})
    snapshot = exposure_snapshot(signal, held)
    momentum = snapshot["factor_exposure"]["momentum"]
    assert momentum["unscored_weight"] == pytest.approx(0.5)
    assert momentum["portfolio"] == pytest.approx(scores["F"])  # averaged over scored weight only
    assert snapshot["sector_active_weight"] == pytest.approx({"W": 0.5, "X": -0.5, "Y": 0.0})

    only_unscored = exposure_snapshot(signal, portfolio({"Z": 1_000_000}, {"Z": "W"}))
    for group in fd.FACTOR_GROUPS:
        entry = only_unscored["factor_exposure"][group]
        assert entry["portfolio"] is None and entry["active"] is None
        assert entry["unscored_weight"] == pytest.approx(1.0)


def test_exposure_summary_reports_mean_and_range() -> None:
    def snap(value_active: Optional[float], sectors: Dict[str, float]) -> Dict[str, object]:
        exposure = {
            group: {"active": value_active if group == "value" else 0.0}
            for group in fd.FACTOR_GROUPS
        }
        return {"factor_exposure": exposure, "sector_active_weight": sectors}

    snapshots: List[Dict[str, object]] = [
        snap(0.2, {"X": 0.1}),
        snap(0.6, {"X": -0.3, "Y": 0.3}),
        snap(None, {"X": 0.2}),  # no scored holdings at this rebalance
    ]
    summary = summarise_exposures(snapshots)
    assert summary["rebalances"] == 3
    assert summary["active_factor_score"]["value"] == pytest.approx(
        {"mean": 0.4, "min": 0.2, "max": 0.6}
    )
    assert summary["active_sector_weight"]["X"] == pytest.approx(
        {"mean": 0.0, "min": -0.3, "max": 0.2}
    )
    # A sector absent from a snapshot had no universe members and no holdings: active weight 0.
    assert summary["active_sector_weight"]["Y"] == pytest.approx(
        {"mean": 0.1, "min": 0.0, "max": 0.3}
    )
    empty = summarise_exposures([])
    assert empty["rebalances"] == 0
    assert empty["active_factor_score"]["value"] == {"mean": None, "min": None, "max": None}

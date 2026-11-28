"""Performance statistics.

Money stays in integers until this module. Ratios such as returns and Sharpe are floats,
computed in a fixed order and rounded to ten decimal places so that the exported figures
are identical on every run. A statistic that cannot be computed is ``None``, not zero.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from fractions import Fraction
from typing import Any

DECIMALS = 10


def _round(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    rounded = round(value, DECIMALS)
    return 0.0 if rounded == 0 else rounded


def _mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def _stdev(values: Sequence[float]) -> float | None:
    """Sample standard deviation; None with fewer than two observations."""
    if len(values) < 2:
        return None
    mean = _mean(values)
    return math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (len(values) - 1))


def simple_returns(levels: Sequence[int]) -> list[float]:
    """Period returns of a positive series; one fewer than the number of levels."""
    return [float(Fraction(later, earlier)) - 1.0 for earlier, later in zip(levels, levels[1:])]


def max_drawdown(levels: Sequence[int], labels: Sequence[Any]) -> dict[str, Any]:
    """Largest peak-to-trough fall, as a positive fraction of the peak."""
    worst = Fraction(0)
    peak_index = trough_at = peak_at = 0
    for index, level in enumerate(levels):
        if level > levels[peak_index]:
            peak_index = index
        fall = Fraction(levels[peak_index] - level, levels[peak_index])
        if fall > worst:
            worst, peak_at, trough_at = fall, peak_index, index
    return {
        "max_drawdown": _round(float(worst)),
        "max_drawdown_peak": str(labels[peak_at]) if worst else None,
        "max_drawdown_trough": str(labels[trough_at]) if worst else None,
    }


def performance(
    equity_e4: Sequence[int],
    sessions: Sequence[date],
    initial_e4: int,
    periods_per_year: int,
    risk_free_rate: Fraction,
) -> dict[str, Any]:
    """Statistics of an equity curve that starts from ``initial_e4`` before ``sessions[0]``."""
    if not equity_e4:
        return {
            "sessions": 0,
            "final_equity_e4": initial_e4,
            "total_return": None,
            "cagr": None,
            "annualised_volatility": None,
            "sharpe": None,
            "sortino": None,
            "max_drawdown": None,
            "max_drawdown_peak": None,
            "max_drawdown_trough": None,
            "best_session_return": None,
            "worst_session_return": None,
        }
    levels = [initial_e4, *equity_e4]
    labels = ["start", *(day.isoformat() for day in sessions)]
    returns = simple_returns(levels)
    total = float(Fraction(levels[-1], initial_e4)) - 1.0
    years = len(returns) / periods_per_year
    cagr = None
    if levels[-1] > 0 and years > 0:
        cagr = (levels[-1] / initial_e4) ** (1.0 / years) - 1.0
    stdev = _stdev(returns)
    daily_rf = float(risk_free_rate) / periods_per_year
    excess = [value - daily_rf for value in returns]
    sharpe = sortino = volatility = None
    if stdev:
        volatility = stdev * math.sqrt(periods_per_year)
        sharpe = _mean(excess) / stdev * math.sqrt(periods_per_year)
    downside = math.sqrt(math.fsum(min(0.0, v) ** 2 for v in excess) / len(excess))
    if downside:
        sortino = _mean(excess) / downside * math.sqrt(periods_per_year)
    return {
        "sessions": len(returns),
        "final_equity_e4": levels[-1],
        "total_return": _round(total),
        "cagr": _round(cagr),
        "annualised_volatility": _round(volatility),
        "sharpe": _round(sharpe),
        "sortino": _round(sortino),
        **max_drawdown(levels, labels),
        "best_session_return": _round(max(returns)),
        "worst_session_return": _round(min(returns)),
    }


def compare_to_benchmark(
    equity_e4: Sequence[int],
    sessions: Sequence[date],
    initial_e4: int,
    benchmark_levels: Mapping[date, int],
    base_level_e4: int | None,
    periods_per_year: int,
) -> dict[str, Any]:
    """Strategy against a benchmark over the same sessions.

    ``base_level_e4`` is the benchmark level at the session before the window. When it is
    missing, the first session inside the window is used as the base for both series, so
    that the two total returns still cover the same span.
    """
    if not equity_e4:
        return {"available": False, "reason": "the run has no sessions"}
    covered = [index for index, day in enumerate(sessions) if day in benchmark_levels]
    if len(covered) < 2:
        return {
            "available": False,
            "reason": "the benchmark has fewer than two levels inside the run window",
            "sessions_with_benchmark": len(covered),
            "sessions": len(sessions),
        }

    first, last = covered[0], covered[-1]
    use_prior_base = base_level_e4 is not None and first == 0
    if use_prior_base:
        strategy_base, benchmark_base = initial_e4, base_level_e4
        basis = "level at the session before the window"
    else:
        strategy_base, benchmark_base = equity_e4[first], benchmark_levels[sessions[first]]
        basis = f"close of {sessions[first].isoformat()}, the first session with a level"
    strategy_total = float(Fraction(equity_e4[last], strategy_base)) - 1.0
    benchmark_total = (
        float(Fraction(benchmark_levels[sessions[last]], benchmark_base)) - 1.0  # type: ignore[arg-type]
    )

    # Paired session returns, only where both sides have consecutive observations.
    strategy_returns: list[float] = []
    benchmark_returns: list[float] = []
    for earlier, later in zip(covered, covered[1:]):
        if later != earlier + 1:
            continue
        strategy_returns.append(float(Fraction(equity_e4[later], equity_e4[earlier])) - 1.0)
        benchmark_returns.append(
            float(Fraction(benchmark_levels[sessions[later]], benchmark_levels[sessions[earlier]]))
            - 1.0
        )
    if use_prior_base:
        strategy_returns.insert(0, float(Fraction(equity_e4[0], initial_e4)) - 1.0)
        benchmark_returns.insert(
            0,
            float(Fraction(benchmark_levels[sessions[0]], base_level_e4)) - 1.0,  # type: ignore[arg-type]
        )

    active = [s - b for s, b in zip(strategy_returns, benchmark_returns)]
    tracking = information = beta = correlation = None
    active_stdev = _stdev(active)
    if active_stdev:
        tracking = active_stdev * math.sqrt(periods_per_year)
        information = _mean(active) / active_stdev * math.sqrt(periods_per_year)
    strategy_stdev, benchmark_stdev = _stdev(strategy_returns), _stdev(benchmark_returns)
    if strategy_stdev is not None and benchmark_stdev:
        mean_s, mean_b = _mean(strategy_returns), _mean(benchmark_returns)
        covariance = math.fsum(
            (s - mean_s) * (b - mean_b) for s, b in zip(strategy_returns, benchmark_returns)
        ) / (len(active) - 1)
        beta = covariance / benchmark_stdev**2
        if strategy_stdev:
            correlation = covariance / (strategy_stdev * benchmark_stdev)

    benchmark_series = [benchmark_levels[sessions[index]] for index in covered]
    drawdown = max_drawdown(benchmark_series, [sessions[index].isoformat() for index in covered])
    return {
        "available": True,
        "basis": basis,
        "sessions": len(sessions),
        "sessions_with_benchmark": len(covered),
        "paired_returns": len(active),
        "strategy_return": _round(strategy_total),
        "benchmark_return": _round(benchmark_total),
        "excess_return": _round(strategy_total - benchmark_total),
        "tracking_error": _round(tracking),
        "information_ratio": _round(information),
        "beta": _round(beta),
        "correlation": _round(correlation),
        "benchmark_max_drawdown": drawdown["max_drawdown"],
    }

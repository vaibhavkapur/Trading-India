"""Performance, drawdown and exposure statistics (milestone M5).

Conventions: returns are simple daily returns between consecutive sessions; annualisation
uses 252 sessions; the risk-free rate is taken as zero (so "Sharpe" is return over
volatility); standard deviations use ddof=1. A statistic that is undefined for the sample
(for example volatility of fewer than two returns) is reported as ``None``, not zero.
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import polars as pl

from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import PortfolioWeights
from factor_engine.services.signals import Signal

SESSIONS_PER_YEAR = 252


def drawdown_series(nav: np.ndarray) -> np.ndarray:
    return nav / np.maximum.accumulate(nav) - 1.0


def max_drawdown(nav: np.ndarray, dates: Sequence[date]) -> Dict[str, Any]:
    """Deepest peak-to-trough fall, with the dates that bound it."""
    underwater = drawdown_series(nav)
    trough = int(np.argmin(underwater))
    depth = float(underwater[trough])
    if depth == 0.0:
        return {
            "depth": 0.0,
            "peak_date": None,
            "trough_date": None,
            "recovery_date": None,
            "sessions_peak_to_trough": 0,
            "sessions_trough_to_recovery": None,
        }
    peak = int(np.argmax(nav[: trough + 1]))
    recovered = np.flatnonzero(nav[trough:] >= nav[peak])
    recovery = trough + int(recovered[0]) if recovered.size else None
    return {
        "depth": depth,
        "peak_date": dates[peak].isoformat(),
        "trough_date": dates[trough].isoformat(),
        "recovery_date": dates[recovery].isoformat() if recovery is not None else None,
        "sessions_peak_to_trough": trough - peak,
        "sessions_trough_to_recovery": recovery - trough if recovery is not None else None,
    }


def performance_stats(nav: np.ndarray, dates: Sequence[date]) -> Dict[str, Any]:
    if len(nav) != len(dates) or len(nav) < 2:
        raise ValueError("performance_stats needs at least two aligned NAV points")
    returns = nav[1:] / nav[:-1] - 1.0
    n = returns.size
    growth = float(nav[-1] / nav[0])
    volatility: Optional[float] = None
    sharpe: Optional[float] = None
    if n >= 2:
        stdev = float(returns.std(ddof=1))
        volatility = stdev * math.sqrt(SESSIONS_PER_YEAR)
        if stdev > 0.0:
            sharpe = float(returns.mean()) / stdev * math.sqrt(SESSIONS_PER_YEAR)
    return {
        "start_date": dates[0].isoformat(),
        "end_date": dates[-1].isoformat(),
        "sessions": n,
        "total_return": growth - 1.0,
        "annualised_return": growth ** (SESSIONS_PER_YEAR / n) - 1.0,
        "annualised_volatility": volatility,
        "sharpe_ratio_rf0": sharpe,
        "max_drawdown": max_drawdown(nav, dates),
    }


def relative_stats(nav: np.ndarray, benchmark: np.ndarray) -> Dict[str, Any]:
    """Portfolio versus benchmark over the same sessions."""
    if len(nav) != len(benchmark) or len(nav) < 2:
        raise ValueError("relative_stats needs two aligned series of at least two points")
    port = nav[1:] / nav[:-1] - 1.0
    bench = benchmark[1:] / benchmark[:-1] - 1.0
    active = port - bench
    n = active.size
    tracking_error: Optional[float] = None
    information_ratio: Optional[float] = None
    beta: Optional[float] = None
    correlation: Optional[float] = None
    if n >= 2:
        te_daily = float(active.std(ddof=1))
        tracking_error = te_daily * math.sqrt(SESSIONS_PER_YEAR)
        if te_daily > 0.0:
            information_ratio = float(active.mean()) / te_daily * math.sqrt(SESSIONS_PER_YEAR)
        bench_var = float(bench.var(ddof=1))
        if bench_var > 0.0:
            beta = float(np.cov(port, bench, ddof=1)[0, 1]) / bench_var
            if float(port.std(ddof=1)) > 0.0:
                correlation = float(np.corrcoef(port, bench)[0, 1])
    port_growth, bench_growth = float(nav[-1] / nav[0]), float(benchmark[-1] / benchmark[0])
    exponent = SESSIONS_PER_YEAR / n
    return {
        "benchmark_total_return": bench_growth - 1.0,
        "active_total_return": port_growth - bench_growth,
        "active_annualised_return": port_growth**exponent - bench_growth**exponent,
        "tracking_error": tracking_error,
        "information_ratio": information_ratio,
        "beta": beta,
        "correlation": correlation,
    }


def exposure_snapshot(signal: Signal, portfolio: PortfolioWeights) -> Dict[str, Any]:
    """Factor and sector tilt of a target portfolio against the equal-weighted universe.

    Factor exposure is the weight-averaged group score of the invested holdings. A holding
    with no score for a group (missing, or outside the ranked universe) contributes nothing
    and its weight is reported under ``unscored_weight`` rather than assumed neutral.
    """
    frame = signal.ranking.frame
    invested = sum(portfolio.weights_ppm.values())
    weights = {i: w / invested for i, w in portfolio.weights_ppm.items()}

    factor_exposure: Dict[str, Dict[str, Optional[float]]] = {}
    for group in fd.FACTOR_GROUPS:
        scores = dict(
            frame.filter(pl.col(f"score__{group}").is_not_null())
            .select("instrument_id", f"score__{group}")
            .iter_rows()
        )
        scored = {i: w for i, w in weights.items() if i in scores}
        scored_weight = sum(scored.values())
        portfolio_score = (
            sum(w * scores[i] for i, w in scored.items()) / scored_weight
            if scored_weight > 0.0
            else None
        )
        universe_score = float(np.mean(list(scores.values()))) if scores else None
        factor_exposure[group] = {
            "portfolio": portfolio_score,
            "universe": universe_score,
            "active": (
                portfolio_score - universe_score
                if portfolio_score is not None and universe_score is not None
                else None
            ),
            "unscored_weight": 1.0 - scored_weight,
        }

    universe_sectors = list(signal.universe.sectors.values())
    sector_names = sorted(set(universe_sectors) | set(portfolio.sectors.values()))
    sector_active: Dict[str, float] = {}
    for sector in sector_names:
        held = sum(w for i, w in weights.items() if portfolio.sectors[i] == sector)
        share = universe_sectors.count(sector) / len(universe_sectors)
        sector_active[sector] = held - share
    return {
        "signal_date": signal.signal_date.isoformat(),
        "portfolio_id": portfolio.portfolio_id,
        "factor_exposure": factor_exposure,
        "sector_active_weight": sector_active,
    }


def _spread(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"mean": None, "min": None, "max": None}
    return {"mean": float(np.mean(values)), "min": float(min(values)), "max": float(max(values))}


def summarise_exposures(snapshots: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Mean, minimum and maximum active exposure across a set of rebalances."""
    by_factor: Dict[str, Dict[str, Optional[float]]] = {}
    for group in fd.FACTOR_GROUPS:
        by_factor[group] = _spread(
            [
                s["factor_exposure"][group]["active"]
                for s in snapshots
                if s["factor_exposure"][group]["active"] is not None
            ]
        )
    sectors = sorted({name for s in snapshots for name in s["sector_active_weight"]})
    by_sector = {
        sector: _spread([s["sector_active_weight"].get(sector, 0.0) for s in snapshots])
        for sector in sectors
    }
    return {
        "rebalances": len(snapshots),
        "active_factor_score": by_factor,
        "active_sector_weight": by_sector,
    }

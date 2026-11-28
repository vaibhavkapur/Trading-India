"""Walk-forward evaluation and parameter sensitivity (milestone M5).

Each configuration variant is simulated once over the whole history. The history is then cut
into rolling folds of whole calendar months: a training window followed by a test window.
In every fold the variant with the best training-window metric is "selected" and its
test-window result is reported next to the baseline's, so the report shows how much of an
in-sample preference survives out of sample.

Limits, stated rather than hidden: variants are continuous simulations, so a selected
variant's test-window result includes positions it built before the window; stitching test
windows together ignores the cost of switching variants between folds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from factor_engine.config import WalkForwardConfig
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.analytics import performance_stats, relative_stats

BASELINE = "baseline"


@dataclass(frozen=True)
class Fold:
    index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fold": self.index,
            "train_window": {
                "start": self.train_start.isoformat(),
                "end": self.train_end.isoformat(),
            },
            "test_window": {
                "start": self.test_start.isoformat(),
                "end": self.test_end.isoformat(),
            },
        }


def build_folds(dates: Sequence[date], cfg: WalkForwardConfig) -> List[Fold]:
    """Rolling folds over the calendar months spanned by ``dates`` (which must be sorted)."""
    first_of: Dict[Tuple[int, int], date] = {}
    last_of: Dict[Tuple[int, int], date] = {}
    for day in dates:
        key = (day.year, day.month)
        first_of.setdefault(key, day)
        last_of[key] = day
    months = sorted(first_of)
    folds: List[Fold] = []
    start = 0
    while start + cfg.train_months + cfg.test_months <= len(months):
        train = months[start : start + cfg.train_months]
        test = months[start + cfg.train_months : start + cfg.train_months + cfg.test_months]
        folds.append(
            Fold(
                index=len(folds) + 1,
                train_start=first_of[train[0]],
                train_end=last_of[train[-1]],
                test_start=first_of[test[0]],
                test_end=last_of[test[-1]],
            )
        )
        start += cfg.step_months
    if not folds:
        raise EngineError(
            ErrorCode.CONFIG_INVALID,
            "history is too short for one walk-forward fold",
            {
                "months_available": len(months),
                "months_needed": cfg.train_months + cfg.test_months,
            },
        )
    return folds


def window_metrics(
    dates: Sequence[date], nav: np.ndarray, benchmark: np.ndarray, start: date, end: date
) -> Dict[str, Any]:
    """Statistics over ``[start, end]``. The base is the last point before ``start`` when one
    exists, so the first session's return belongs to the window."""
    inside = [i for i, day in enumerate(dates) if start <= day <= end]
    if not inside:
        raise EngineError(
            ErrorCode.INVALID_INPUT, "window contains no sessions", {"start": str(start)}
        )
    lo, hi = max(inside[0] - 1, 0), inside[-1]
    window_dates = list(dates[lo : hi + 1])
    stats = performance_stats(nav[lo : hi + 1], window_dates)
    relative = relative_stats(nav[lo : hi + 1], benchmark[lo : hi + 1])
    return {
        "net_return": stats["total_return"],
        "benchmark_return": relative["benchmark_total_return"],
        "active_return": relative["active_total_return"],
        "information_ratio": relative["information_ratio"],
        "tracking_error": relative["tracking_error"],
        "sharpe": stats["sharpe_ratio_rf0"],
        "annualised_volatility": stats["annualised_volatility"],
        "max_drawdown": stats["max_drawdown"]["depth"],
    }


def _score(metrics: Mapping[str, Any], metric: str) -> float:
    value: Optional[float] = metrics[metric]
    return float("-inf") if value is None else float(value)


def evaluate(
    dates: Sequence[date],
    navs: Mapping[str, np.ndarray],
    benchmark: np.ndarray,
    cfg: WalkForwardConfig,
) -> Dict[str, Any]:
    """Walk-forward table for a set of variant NAV series aligned on ``dates``."""
    if BASELINE not in navs:
        raise EngineError(ErrorCode.INVALID_INPUT, "walk-forward needs a 'baseline' series")
    names = [BASELINE, *sorted(name for name in navs if name != BASELINE)]
    metric = cfg.selection_metric
    fold_reports: List[Dict[str, Any]] = []
    stitched = {"selected": 1.0, BASELINE: 1.0, "benchmark": 1.0}
    for fold in build_folds(dates, cfg):
        train = {
            name: window_metrics(dates, navs[name], benchmark, fold.train_start, fold.train_end)
            for name in names
        }
        test = {
            name: window_metrics(dates, navs[name], benchmark, fold.test_start, fold.test_end)
            for name in names
        }
        # Best training metric wins; ties keep the earlier name (baseline first).
        selected = max(names, key=lambda name: (_score(train[name], metric), -names.index(name)))
        test_order = sorted(
            names, key=lambda name: (-_score(test[name], metric), names.index(name))
        )
        stitched["selected"] *= 1.0 + test[selected]["net_return"]
        stitched[BASELINE] *= 1.0 + test[BASELINE]["net_return"]
        stitched["benchmark"] *= 1.0 + test[BASELINE]["benchmark_return"]
        fold_reports.append(
            {
                **fold.to_dict(),
                "selected_variant": selected,
                "selected_rank_in_test": test_order.index(selected) + 1,
                "variants_compared": len(names),
                "train": train,
                "test": test,
            }
        )
    return {
        "selection_metric": metric,
        "train_months": cfg.train_months,
        "test_months": cfg.test_months,
        "step_months": cfg.step_months,
        "folds": fold_reports,
        "stitched_out_of_sample_return": {key: value - 1.0 for key, value in stitched.items()},
        "limitations": [
            "Variants are continuous simulations; a test window inherits positions built earlier.",
            "Stitched returns ignore the cost of switching variants between folds.",
            "Results describe a synthetic dataset with planted factor premia.",
        ],
    }

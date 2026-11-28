"""Walk-forward evaluation.

The run window is cut into consecutive folds. In each fold, every parameter combination
is backtested on the training sessions, the best one by the chosen objective is run once
on the test sessions that follow, and the two sets of figures are reported side by side.

Isolation is enforced by the data, not by convention: a training run is given a dataset
truncated at the last training session, so it has no later bar, corporate action or
benchmark level to look at even by mistake. Test runs are given a dataset truncated at
the last test session. A strategy may read history from before its window as warm-up; it
cannot trade there.

Each test run starts from the same initial cash with no positions. The out-of-sample
curve is the chain of those runs. Positions open at the end of a fold are valued at the
close, not sold, so the chain understates trading costs at fold boundaries.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from typing import Any

from .._version import SCHEMA_VERSION
from ..domain.dataset import Dataset, sha256_of
from ..domain.metrics import performance
from ..domain.money import div_half_even
from ..errors import BacktestError, ErrorCode
from ..strategies import build_strategy
from .config import BacktestConfig, WalkForwardSettings
from .results import BacktestResult
from .simulator import run_backtest

_KEY_METRICS = (
    "sessions",
    "total_return",
    "cagr",
    "annualised_volatility",
    "sharpe",
    "sortino",
    "max_drawdown",
    "turnover",
    "charges_e4",
    "slippage_e4",
    "fills",
    "final_equity_e4",
)
EventSink = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True)
class Fold:
    index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    train_sessions: int
    test_sessions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "train": {
                "start": self.train_start.isoformat(),
                "end": self.train_end.isoformat(),
                "sessions": self.train_sessions,
            },
            "test": {
                "start": self.test_start.isoformat(),
                "end": self.test_end.isoformat(),
                "sessions": self.test_sessions,
            },
        }


def plan_folds(sessions: tuple[date, ...], settings: WalkForwardSettings) -> list[Fold]:
    """Consecutive train/test windows. A test window never overlaps its training window."""
    folds = []
    start = 0
    train, test = settings.train_sessions, settings.test_sessions
    while start + train + test <= len(sessions):
        folds.append(
            Fold(
                index=len(folds),
                train_start=sessions[start],
                train_end=sessions[start + train - 1],
                test_start=sessions[start + train],
                test_end=sessions[start + train + test - 1],
                train_sessions=train,
                test_sessions=test,
            )
        )
        start += settings.step
    if not folds:
        raise BacktestError(
            ErrorCode.CONFIG_INVALID,
            "the run window is too short for a single walk-forward fold",
            sessions=len(sessions),
            needed=train + test,
        )
    return folds


def _objective(result: BacktestResult, name: str) -> float | None:
    return result.metrics.get(name)


def _key_metrics(result: BacktestResult) -> dict[str, Any]:
    return {name: result.metrics.get(name) for name in _KEY_METRICS}


def walk_forward(
    dataset: Dataset,
    config: BacktestConfig,
    settings: WalkForwardSettings,
    *,
    events: EventSink | None = None,
) -> dict[str, Any]:
    """Run the evaluation and return a JSON-ready report."""
    emit = events or (lambda name, fields: None)
    sessions = dataset.calendar.sessions(config.start_date, config.end_date)
    folds = plan_folds(sessions, settings)
    combos = settings.combinations()
    base_params = dict(config.strategy_params)
    truncated: dict[date, Dataset] = {}

    def as_of(day: date) -> Dataset:
        if day not in truncated:
            truncated[day] = dataset.truncate_sessions(day)
        return truncated[day]

    def run(params: Mapping[str, Any], start: date, end: date) -> BacktestResult:
        fold_config = replace(
            config, start_date=start, end_date=end, strategy_params={**base_params, **params}
        )
        strategy = build_strategy(fold_config.strategy_name, fold_config.strategy_params)
        return run_backtest(as_of(end), strategy, fold_config)

    fold_reports = []
    chained: list[int] = []
    chained_sessions: list[date] = []
    base = config.initial_cash_e4
    benchmark_growth: Fraction | None = Fraction(1)
    backtests = 0
    for fold in folds:
        candidates = []
        trained_runs = []
        best_index, best_value = 0, None
        for index, combo in enumerate(combos):
            trained = run(combo, fold.train_start, fold.train_end)
            trained_runs.append(trained)
            backtests += 1
            value = _objective(trained, settings.objective)
            candidates.append({"params": combo, "objective": value, "run_id": trained.run_id})
            # Strictly greater: on a tie the earlier combination in grid order is kept.
            if value is not None and (best_value is None or value > best_value):
                best_index, best_value = index, value
        chosen = combos[best_index]
        in_sample = trained_runs[best_index]
        tested = run(chosen, fold.test_start, fold.test_end)
        backtests += 1

        for snapshot in tested.snapshots:
            chained.append(div_half_even(base * snapshot.equity_e4, config.initial_cash_e4))
            chained_sessions.append(snapshot.session_date)
        base = chained[-1]
        comparison = dict(tested.benchmark)
        if benchmark_growth is not None and comparison.get("available"):
            benchmark_growth *= Fraction(str(comparison["benchmark_return"])) + 1
        else:
            benchmark_growth = None

        fold_reports.append(
            {
                **fold.to_dict(),
                "candidates": candidates,
                "chosen_params": chosen,
                "chosen_objective_in_sample": best_value,
                "in_sample": _key_metrics(in_sample),
                "out_of_sample": _key_metrics(tested),
                "out_of_sample_objective": _objective(tested, settings.objective),
                "benchmark": {
                    key: comparison.get(key)
                    for key in (
                        "available",
                        "reason",
                        "benchmark_return",
                        "excess_return",
                        "tracking_error",
                        "information_ratio",
                        "beta",
                    )
                },
                "test_run_id": tested.run_id,
                "test_result_hash": tested.result_hash,
            }
        )
        emit(
            "walk_forward_fold",
            {
                "fold": fold.index,
                "chosen_params": chosen,
                "in_sample_objective": best_value,
                "out_of_sample_objective": _objective(tested, settings.objective),
            },
        )

    aggregate = performance(
        chained,
        chained_sessions,
        config.initial_cash_e4,
        config.periods_per_year,
        config.risk_free,
    )
    in_sample_values = [
        f["chosen_objective_in_sample"]
        for f in fold_reports
        if f["chosen_objective_in_sample"] is not None
    ]
    out_values = [
        f["out_of_sample_objective"]
        for f in fold_reports
        if f["out_of_sample_objective"] is not None
    ]
    benchmark_return = (
        None if benchmark_growth is None else round(float(benchmark_growth) - 1.0, 10)
    )
    total = aggregate["total_return"]
    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "walk_forward_report",
        "disclaimer": (
            "SIMULATED RESULTS. Hypothetical trades against synthetic or historical data; "
            "no orders were placed and no profitability is implied."
        ),
        "dataset": {
            "dataset_id": dataset.dataset_id,
            "content_hash": dataset.content_hash,
            "source": dataset.source,
        },
        "strategy": config.strategy_name,
        "base_params": base_params,
        "seed": config.seed,
        "settings": settings.to_dict(),
        "folds": fold_reports,
        "aggregate": {
            "folds": len(folds),
            "parameter_combinations": len(combos),
            "backtests_run": backtests,
            "out_of_sample_sessions": aggregate["sessions"],
            "out_of_sample_first_session": chained_sessions[0].isoformat(),
            "out_of_sample_last_session": chained_sessions[-1].isoformat(),
            "out_of_sample_total_return": total,
            "out_of_sample_sharpe": aggregate["sharpe"],
            "out_of_sample_max_drawdown": aggregate["max_drawdown"],
            "out_of_sample_annualised_volatility": aggregate["annualised_volatility"],
            "benchmark_total_return": benchmark_return,
            "excess_return": None
            if benchmark_return is None or total is None
            else round(total - benchmark_return, 10),
            "mean_in_sample_objective": _mean(in_sample_values),
            "mean_out_of_sample_objective": _mean(out_values),
        },
        "caveats": _caveats(dataset, settings, len(combos), backtests),
    }
    report["result_hash"] = sha256_of({"folds": fold_reports, "aggregate": report["aggregate"]})
    return report


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 10) if values else None


def _caveats(
    dataset: Dataset, settings: WalkForwardSettings, combos: int, backtests: int
) -> list[str]:
    caveats = [
        f"{backtests} backtests were run to produce these figures: {combos} parameter "
        "combination(s) per fold on the training window, plus one test run per fold. No "
        "correction for multiple testing is applied, so the best in-sample objective is "
        "biased upwards.",
        "Each test window starts from the initial cash with no positions. Positions open at "
        "the end of a fold are marked at the close rather than sold, so costs at fold "
        "boundaries are understated.",
        f"The objective is {settings.objective}. Over a short window it is noisy, and a "
        "combination can be chosen by chance.",
        "Out-of-sample figures chain the test windows together. The benchmark figure chains "
        "the benchmark's return over the same windows.",
    ]
    if dataset.source.startswith("synthetic"):
        caveats.append(
            "All inputs are synthetic. The figures describe the generator and the "
            "strategy's mechanics, not any real market."
        )
    return caveats

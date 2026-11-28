"""Walk-forward evaluation on the synthetic dataset."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import date, timedelta

import pytest

from equity_backtest.app import execute_walk_forward
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import BacktestConfig, WalkForwardSettings
from equity_backtest.services.observability import JsonLogger
from equity_backtest.services.simulator import run_backtest
from equity_backtest.services.walkforward import plan_folds, walk_forward
from equity_backtest.strategies import build_strategy
from helpers import A, P, bar, calendar, d, dataset, flat_bars, instrument

START, END = date(2023, 1, 2), date(2023, 12, 29)


@pytest.fixture(scope="module")
def cfg():
    return BacktestConfig.from_dict(
        {
            "schema_version": "1.0.0",
            "start_date": START.isoformat(),
            "end_date": END.isoformat(),
            "initial_cash": "20000000",
            "seed": 11,
            "strategy": {
                "name": "momentum_rotation",
                "params": {"lookback": 20, "top_n": 3, "rebalance_every": 10},
            },
            "execution": {"slippage_bps": "5", "max_participation_rate": "0.05"},
        }
    )


@pytest.fixture(scope="module")
def settings():
    return WalkForwardSettings(
        train_sessions=80, test_sessions=40, param_grid={"lookback": (10, 20), "top_n": (2, 3)}
    )


@pytest.fixture(scope="module")
def report(synthetic, cfg, settings):
    return walk_forward(synthetic, cfg, settings)


def test_folds_roll_forward_and_never_overlap_their_own_training_window(synthetic, settings):
    sessions = synthetic.calendar.sessions(START, END)
    folds = plan_folds(sessions, settings)

    assert len(folds) == (len(sessions) - 80) // 40
    for fold in folds:
        assert fold.train_end < fold.test_start
        train = synthetic.calendar.sessions(fold.train_start, fold.train_end)
        test = synthetic.calendar.sessions(fold.test_start, fold.test_end)
        assert (len(train), len(test)) == (80, 40)
        # The test window starts on the very next session: nothing is skipped or reused.
        assert sessions.index(fold.test_start) == sessions.index(fold.train_end) + 1
    # Consecutive test windows tile the out-of-sample period exactly.
    for earlier, later in zip(folds, folds[1:]):
        assert sessions.index(later.test_start) == sessions.index(earlier.test_end) + 1


def test_a_custom_step_overlaps_test_windows_only_when_asked(synthetic):
    sessions = synthetic.calendar.sessions(START, END)
    folds = plan_folds(
        sessions,
        WalkForwardSettings(
            train_sessions=100, test_sessions=40, step_sessions=20, param_grid={"top_n": (2,)}
        ),
    )

    assert [sessions.index(fold.train_start) for fold in folds] == list(
        range(0, 20 * len(folds), 20)
    )
    assert sessions.index(folds[-1].test_end) <= len(sessions) - 1
    assert sessions.index(folds[-1].test_end) + 20 > len(sessions) - 1


def test_a_window_too_short_for_one_fold_is_refused(synthetic, cfg):
    with pytest.raises(BacktestError) as caught:
        walk_forward(
            synthetic,
            cfg,
            WalkForwardSettings(train_sessions=250, test_sessions=40, param_grid={"top_n": (2,)}),
        )
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    assert caught.value.details["needed"] == 290


def test_each_fold_tests_the_best_training_candidate(report, settings):
    assert report["aggregate"]["folds"] == len(report["folds"]) == 4
    assert report["aggregate"]["parameter_combinations"] == 4
    assert report["aggregate"]["backtests_run"] == 4 * (4 + 1)
    for fold in report["folds"]:
        candidates = fold["candidates"]
        assert [item["params"] for item in candidates] == settings.combinations()
        scored = [item["objective"] for item in candidates if item["objective"] is not None]
        assert fold["chosen_objective_in_sample"] == max(scored)
        # On a tie the first combination in grid order wins.
        first_best = next(item for item in candidates if item["objective"] == max(scored))
        assert fold["chosen_params"] == first_best["params"]
        assert fold["in_sample"]["sessions"] == 80
        assert fold["out_of_sample"]["sessions"] == 40


def test_the_test_run_is_an_ordinary_backtest_of_the_chosen_parameters(synthetic, cfg, report):
    fold = report["folds"][1]
    params = {**cfg.strategy_params, **fold["chosen_params"]}
    fold_cfg = replace(
        cfg,
        start_date=date.fromisoformat(fold["test"]["start"]),
        end_date=date.fromisoformat(fold["test"]["end"]),
        strategy_params=params,
    )

    direct = run_backtest(
        synthetic.truncate_sessions(fold_cfg.end_date),
        build_strategy(cfg.strategy_name, params),
        fold_cfg,
    )

    assert direct.result_hash == fold["test_result_hash"]
    assert direct.run_id == fold["test_run_id"]
    assert direct.metrics["total_return"] == fold["out_of_sample"]["total_return"]


def test_nothing_after_a_fold_can_change_it(synthetic, cfg, settings, report):
    """Fold 0 computed with the rest of the year deleted is identical to fold 0 of the full run.

    If training or testing read anything dated after the fold, removing it would show.
    """
    first = report["folds"][0]
    cut = date.fromisoformat(first["test"]["end"])

    alone = walk_forward(synthetic.truncate_sessions(cut), replace(cfg, end_date=cut), settings)

    assert len(alone["folds"]) == 1
    assert alone["folds"][0] == first


def test_training_data_stops_at_the_last_training_session(synthetic, report):
    for fold in report["folds"]:
        train_end = date.fromisoformat(fold["train"]["end"])
        next_open = synthetic.calendar.open_utc(synthetic.calendar.offset(train_end, 1))
        visible = synthetic.truncate_sessions(train_end)

        assert visible.last_session == train_end
        assert max(bar.available_at for bar in visible.bars) < next_open
        assert all(action.ex_date <= train_end for action in visible.corporate_actions)
        assert all(point.session_date <= train_end for point in visible.benchmark.points)


def test_a_correction_published_after_the_cut_off_is_not_in_the_training_data():
    """A training window must not benefit from a fix the vendor had not yet made."""
    cal = calendar()
    monday, tuesday, wednesday = d(22), d(23), d(24)
    first = bar(cal, A, monday, 100)
    # Monday's bar is corrected on Tuesday afternoon, after Tuesday's session has opened.
    corrected = bar(
        cal, A, monday, 100, 90, revision=1,
        available_at=cal.close_utc(tuesday) - timedelta(hours=1),
    )  # fmt: skip
    data = dataset(
        cal,
        [instrument(A)],
        [first, corrected, *flat_bars(cal, A, [tuesday, wednesday], 100)],
    )

    as_of_monday = data.truncate_sessions(monday)
    as_of_tuesday = data.truncate_sessions(tuesday)

    assert [(item.session_date, item.revision) for item in as_of_monday.bars] == [(monday, 0)]
    assert as_of_monday.venue_bars[(A, monday)].close_e4 == P(100)
    # A day later the correction is history, and the truncated dataset has it.
    assert (monday, 1) in [(item.session_date, item.revision) for item in as_of_tuesday.bars]
    assert as_of_tuesday.venue_bars[(A, monday)].close_e4 == P(90)
    assert as_of_tuesday.last_session == tuesday


def test_out_of_sample_figures_chain_the_folds(report):
    growth, benchmark_growth = 1.0, 1.0
    for fold in report["folds"]:
        growth *= 1 + fold["out_of_sample"]["total_return"]
        benchmark_growth *= 1 + fold["benchmark"]["benchmark_return"]
    aggregate = report["aggregate"]

    assert aggregate["out_of_sample_sessions"] == 160
    assert aggregate["out_of_sample_first_session"] == report["folds"][0]["test"]["start"]
    assert aggregate["out_of_sample_last_session"] == report["folds"][-1]["test"]["end"]
    assert aggregate["out_of_sample_total_return"] == pytest.approx(growth - 1, abs=1e-7)
    assert aggregate["benchmark_total_return"] == pytest.approx(benchmark_growth - 1, abs=1e-9)
    assert aggregate["excess_return"] == pytest.approx(
        aggregate["out_of_sample_total_return"] - aggregate["benchmark_total_return"], abs=1e-9
    )


def test_the_report_counts_its_backtests_and_states_its_limits(report):
    text = " ".join(report["caveats"])

    assert "20 backtests were run" in text
    assert "multiple testing" in text
    assert "synthetic" in text
    assert report["disclaimer"].startswith("SIMULATED RESULTS")


def test_the_same_inputs_give_the_same_report_and_the_seed_matters(
    synthetic, cfg, settings, report
):
    again = walk_forward(synthetic, cfg, settings)
    other_seed = walk_forward(synthetic, replace(cfg, seed=12), settings)

    assert again == report
    assert json.dumps(again, sort_keys=True) == json.dumps(report, sort_keys=True)
    assert other_seed["result_hash"] != report["result_hash"]


def test_the_report_is_written_once_per_distinct_result(synthetic, cfg, settings, report, tmp_path):
    stream = io.StringIO()
    logger = JsonLogger(stream=stream, level="INFO", correlation_id="wf-test")
    written, directory = execute_walk_forward(synthetic, cfg, settings, tmp_path, logger=logger)
    _, again = execute_walk_forward(synthetic, cfg, settings, tmp_path)
    events = [json.loads(line)["event"] for line in stream.getvalue().splitlines()]

    assert written == report
    assert directory == again
    assert directory.name == "walk-forward-" + report["result_hash"].split(":")[1][:16]
    assert json.loads((directory / "walk_forward.json").read_text()) == report
    markdown = (directory / "walk_forward.md").read_text()
    assert "SIMULATED RESULTS" in markdown and "| Fold |" in markdown
    assert events.count("walk_forward_fold") == 4
    assert events[-1] == "walk_forward_written"
    assert logger.counters["walk_forward_fold"] == 4

from __future__ import annotations

import io
import json
from decimal import Decimal

import pytest

from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import (
    BacktestConfig,
    ExecutionSettings,
    RunSpec,
    WalkForwardSettings,
    check_mode,
    load_run_spec,
    mode_from_environment,
)
from equity_backtest.services.observability import REDACTED, JobStatus, JsonLogger, redact
from equity_backtest.strategies import EqualWeightHold, MomentumRotation, build_strategy
from equity_backtest.strategy import Target
from helpers import A, P, Scripted, calendar, config, d, dataset, flat_bars, instrument, run

MINIMAL = {
    "schema_version": "1.0.0",
    "start_date": "2024-01-01",
    "end_date": "2024-01-31",
    "initial_cash": "1000000",
    "strategy": {"name": "equal_weight_hold"},
}


# -- configuration ------------------------------------------------------------------


def test_a_minimal_configuration_gets_safe_defaults():
    cfg = BacktestConfig.from_dict(MINIMAL)

    assert cfg.mode == "fixture"
    assert cfg.initial_cash_e4 == P(1_000_000)
    assert cfg.execution.execution_lag_sessions == 1
    assert cfg.execution.fill_policy.value == "next_open"
    assert cfg.cost_model == "fee_schedule"  # costs are on unless switched off on purpose
    assert cfg.delisting_unknown_value == "freeze"
    assert BacktestConfig.from_dict(cfg.to_dict()) == cfg


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"schema_version": "2.0.0"}, ErrorCode.SCHEMA_VERSION_MISMATCH),
        ({"slipage_bps": "5"}, ErrorCode.CONFIG_INVALID),
        ({"execution": {"slipage_bps": "5"}}, ErrorCode.CONFIG_INVALID),
        ({"execution": {"fill_policy": "same_close"}}, ErrorCode.CONFIG_INVALID),
        ({"execution": {"execution_lag_sessions": 0}}, ErrorCode.LOOKAHEAD_VIOLATION),
        ({"execution": {"max_participation_rate": "1.5"}}, ErrorCode.CONFIG_INVALID),
        ({"execution": {"slippage_bps": "-1"}}, ErrorCode.CONFIG_INVALID),
        ({"execution": {"slippage_bps": 0.5}}, ErrorCode.CONFIG_INVALID),
        ({"initial_cash": "0"}, ErrorCode.CONFIG_INVALID),
        ({"initial_cash": 1000000.0}, ErrorCode.CONFIG_INVALID),
        ({"start_date": "2024-02-01"}, ErrorCode.CONFIG_INVALID),
        ({"start_date": "01/01/2024"}, ErrorCode.CONFIG_INVALID),
        ({"seed": -1}, ErrorCode.CONFIG_INVALID),
        ({"costs": {"model": "cheap"}}, ErrorCode.CONFIG_INVALID),
        ({"delisting": {"unknown_terminal_value": "ignore"}}, ErrorCode.CONFIG_INVALID),
        ({"mode": "live_read_only"}, ErrorCode.PERMISSION_DENIED),
        ({"mode": "paper"}, ErrorCode.PERMISSION_DENIED),
        ({"mode": "production"}, ErrorCode.CONFIG_INVALID),
    ],
    ids=lambda value: str(value) if isinstance(value, dict) else value.value,
)
def test_a_bad_configuration_is_refused_with_a_specific_code(change, code):
    with pytest.raises(BacktestError) as caught:
        BacktestConfig.from_dict({**MINIMAL, **change})
    assert caught.value.code is code


def test_a_missing_required_key_is_named():
    for key in ("start_date", "end_date", "initial_cash", "strategy"):
        broken = {name: value for name, value in MINIMAL.items() if name != key}
        with pytest.raises(BacktestError) as caught:
            BacktestConfig.from_dict(broken)
        assert key in caught.value.message


def test_only_fixture_mode_exists_and_the_environment_is_checked_fail_closed(monkeypatch):
    assert check_mode("fixture") == "fixture"
    assert mode_from_environment() == "fixture"
    for mode in ("paper", "sandbox", "live_read_only"):
        monkeypatch.setenv("TRADING_MODE", mode)
        with pytest.raises(BacktestError) as caught:
            mode_from_environment()
        assert caught.value.code is ErrorCode.PERMISSION_DENIED
    monkeypatch.setenv("TRADING_MODE", "live")
    with pytest.raises(BacktestError) as caught:
        mode_from_environment()
    assert caught.value.code is ErrorCode.CONFIG_INVALID


def test_walk_forward_settings_enumerate_the_grid_in_a_fixed_order():
    settings = WalkForwardSettings.from_dict(
        {"train_sessions": 60, "test_sessions": 20, "param_grid": {"b": [1, 2], "a": ["x", "y"]}}
    )

    assert settings.step == 20
    assert settings.combinations() == [
        {"a": "x", "b": 1},
        {"a": "x", "b": 2},
        {"a": "y", "b": 1},
        {"a": "y", "b": 2},
    ]
    for broken in (
        {"train_sessions": 60, "test_sessions": 20, "param_grid": {}},
        {"train_sessions": 60, "test_sessions": 20, "param_grid": {"a": []}},
        {"train_sessions": 1, "test_sessions": 20, "param_grid": {"a": [1]}},
        {"train_sessions": 60, "test_sessions": 20, "param_grid": {"a": [1]}, "objective": "luck"},
        {"train_sessions": 60, "param_grid": {"a": [1]}},
    ):
        with pytest.raises(BacktestError) as caught:
            WalkForwardSettings.from_dict(broken)
        assert caught.value.code is ErrorCode.CONFIG_INVALID


def test_a_run_spec_file_is_read_strictly(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(json.dumps({"dataset": "data", "backtest": MINIMAL}))
    spec = load_run_spec(path)
    assert spec.dataset == "data" and spec.walk_forward is None

    with pytest.raises(BacktestError) as caught:
        load_run_spec(tmp_path / "missing.json")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE

    path.write_text("{not json")
    with pytest.raises(BacktestError) as caught:
        load_run_spec(path)
    assert caught.value.code is ErrorCode.CONFIG_INVALID

    with pytest.raises(BacktestError):
        RunSpec.from_dict({"dataset": "data", "backtest": MINIMAL, "broker": {}})


# -- strategies ---------------------------------------------------------------------


def test_built_in_strategies_are_built_by_name_and_reject_bad_parameters():
    assert isinstance(build_strategy("equal_weight_hold"), EqualWeightHold)
    momentum = build_strategy("momentum_rotation", {"lookback": 5, "top_n": 2})
    assert isinstance(momentum, MomentumRotation)
    assert momentum.params == {
        "lookback": 5,
        "top_n": 2,
        "rebalance_every": 21,
        "invest_fraction": "0.95",
    }
    for name, params in (
        ("mean_reversion", {}),
        ("momentum_rotation", {"lookbak": 5}),
        ("momentum_rotation", {"lookback": 0}),
        ("momentum_rotation", {"invest_fraction": 0.95}),
        ("equal_weight_hold", {"invest_fraction": "1.2"}),
    ):
        with pytest.raises(BacktestError) as caught:
            build_strategy(name, params)
        assert caught.value.code is ErrorCode.CONFIG_INVALID


def _two_sessions():
    cal = calendar()
    return dataset(cal, [instrument(A)], flat_bars(cal, A, [d(1), d(2), d(3)], 100))


@pytest.mark.parametrize(
    "targets",
    [
        {A: 0.5},
        {A: "1.5"},
        {A: "-0.1"},
        {A: "half"},
        {A: Target(weight=Decimal("0.5"), qty=10)},
        {A: Target()},
        {A: Target(qty=-5)},
        {"UNKNOWN": "0.5"},
        [A],
    ],
    ids=[
        "float",
        "above-one",
        "negative",
        "not-a-number",
        "both",
        "neither",
        "negative-qty",
        "unknown-instrument",
        "not-a-mapping",
    ],
)
def test_a_malformed_target_stops_the_run(targets):
    with pytest.raises(BacktestError) as caught:
        run(_two_sessions(), Scripted({d(1): targets}), config(d(1), d(3)))
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_weights_that_add_up_to_more_than_one_are_refused_as_leverage():
    cal = calendar()
    data = dataset(
        cal,
        [instrument(A), instrument("T-EQ-B")],
        [*flat_bars(cal, A, [d(1), d(2)], 100), *flat_bars(cal, "T-EQ-B", [d(1), d(2)], 100)],
    )
    with pytest.raises(BacktestError) as caught:
        run(data, Scripted({d(1): {A: "0.6", "T-EQ-B": "0.5"}}), config(d(1), d(2)))
    assert "leverage" in caught.value.message


def test_execution_settings_have_one_spelling_per_value():
    settings = ExecutionSettings(slippage_bps="5.50", max_participation_rate="0.100")
    assert settings.to_dict()["slippage_bps"] == "5.5"
    assert settings.to_dict()["max_participation_rate"] == "0.1"
    assert ExecutionSettings(slippage_jitter_bps="2.5").jitter_hundredths_of_bps == 250


# -- observability ------------------------------------------------------------------


def test_log_lines_are_json_with_a_correlation_id_and_respect_the_level():
    stream = io.StringIO()
    logger = JsonLogger(
        stream=stream,
        level="INFO",
        correlation_id="abc123",
        clock=lambda: "2024-01-01T00:00:00.000Z",
    )
    logger.event("run_started", {"sessions": 5})
    logger.event("noise", {"detail": 1}, level="DEBUG")
    logger("run_finished", {"fills": 2})

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert lines == [
        {
            "ts": "2024-01-01T00:00:00.000Z",
            "level": "INFO",
            "event": "run_started",
            "correlation_id": "abc123",
            "sessions": 5,
        },
        {
            "ts": "2024-01-01T00:00:00.000Z",
            "level": "INFO",
            "event": "run_finished",
            "correlation_id": "abc123",
            "fills": 2,
        },
    ]
    assert logger.counters == {"run_started": 1, "noise": 1, "run_finished": 1}


def test_credentials_and_identifiers_are_redacted_at_any_depth():
    payload = {
        "api_key": "k-123",
        "Authorization": "Bearer abc",
        "request": {"access_token": "t-456", "client_id": "AB1234", "symbol": "SYNALPHA"},
        "items": [{"password": "hunter2", "qty": 5}],
        "PAN": "ABCDE1234F",
        "company": "kept",
    }
    cleaned = redact(payload)

    assert cleaned["api_key"] == cleaned["Authorization"] == cleaned["PAN"] == REDACTED
    assert cleaned["request"] == {
        "access_token": REDACTED,
        "client_id": REDACTED,
        "symbol": "SYNALPHA",
    }
    assert cleaned["items"] == [{"password": REDACTED, "qty": 5}]
    assert cleaned["company"] == "kept"

    stream = io.StringIO()
    JsonLogger(stream=stream, level="INFO").event("call", payload)
    for secret in ("k-123", "Bearer abc", "t-456", "hunter2", "ABCDE1234F", "AB1234"):
        assert secret not in stream.getvalue()


def test_errors_are_logged_by_code_without_the_exception_text_of_unknown_errors():
    stream = io.StringIO()
    logger = JsonLogger(stream=stream, level="INFO")
    logger.error("failed", BacktestError(ErrorCode.STALE_INPUT, "no schedule", date="2024-01-04"))
    logger.error("failed", ValueError("token=abc123 leaked into a message"))

    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert first["error"]["code"] == "STALE_INPUT"
    assert first["error"]["details"] == {"date": "2024-01-04"}
    assert second["error"] == {"type": "ValueError"}
    assert "abc123" not in stream.getvalue()


def test_job_status_records_running_success_and_failure(tmp_path):
    path = tmp_path / "status" / "run.json"
    status = JobStatus(path, "run", "abc123")
    assert json.loads(path.read_text())["state"] == "RUNNING"

    status.succeed({"run_id": "r1"})
    done = json.loads(path.read_text())
    assert (done["state"], done["summary"], done["error"]) == ("SUCCEEDED", {"run_id": "r1"}, None)
    assert done["correlation_id"] == "abc123"

    failing = JobStatus(path, "run", "def456")
    failing.fail(BacktestError(ErrorCode.SOURCE_UNAVAILABLE, "no dataset", path="data"))
    failed = json.loads(path.read_text())
    assert failed["state"] == "FAILED"
    assert failed["error"]["code"] == "SOURCE_UNAVAILABLE"
    assert not list(path.parent.glob("*.tmp"))

"""The command line, end to end, in process."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from equity_backtest import cli
from equity_backtest.adapters import run_store
from equity_backtest.cli import EXIT_INTERNAL, EXIT_NOT_VERIFIED, EXIT_OK, EXIT_REFUSED, main

SPEC = {
    "dataset": "data",
    "backtest": {
        "schema_version": "1.0.0",
        "start_date": "2023-01-02",
        "end_date": "2023-12-29",
        "initial_cash": "20000000",
        "seed": 5,
        "strategy": {
            "name": "momentum_rotation",
            "params": {"lookback": 20, "top_n": 3, "rebalance_every": 10},
        },
        "execution": {"slippage_bps": "5", "max_participation_rate": "0.05"},
    },
    "walk_forward": {
        "train_sessions": 80,
        "test_sessions": 40,
        "param_grid": {"lookback": [10, 20]},
    },
}


@pytest.fixture()
def workspace(tmp_path, monkeypatch, capsys):
    """A working directory with a generated dataset and a run spec."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "spec.json").write_text(json.dumps(SPEC))
    assert main(["gen-fixtures", "--out", "data", "--end", "2023-12-29"]) == EXIT_OK
    capsys.readouterr()
    return tmp_path


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def _error(capsys):
    """The error document: the last line on stderr."""
    return json.loads(capsys.readouterr().err.strip().splitlines()[-1])["error"]


def test_generate_validate_run_verify_and_show(workspace, capsys):
    assert main(["validate", "data"]) == EXIT_OK
    validated = _out(capsys)
    assert validated["valid"] is True
    assert validated["dataset"]["source"] == "synthetic-fixture"
    assert validated["coverage"]["missing_bars"] == 4
    assert len(validated["revised_bars"]) == 1

    assert main(["run", "--config", "spec.json"]) == EXIT_OK
    ran = _out(capsys)
    assert ran["simulated"] is True and ran["reconciled"] is True and ran["fills"] > 20
    run_dir = Path(ran["run_dir"])
    assert run_dir == Path("runs") / ran["run_id"]
    assert sorted(path.name for path in run_dir.iterdir()) == [
        "manifest.json",
        "metrics.json",
        "report.json",
        "report.md",
        "runtime.json",
        "tables",
    ]
    assert len(list((run_dir / "tables").glob("*.parquet"))) == 8
    status = json.loads(Path("runs/status/run.json").read_text())
    assert status["state"] == "SUCCEEDED" and status["summary"]["run_id"] == ran["run_id"]
    runtime = json.loads((run_dir / "runtime.json").read_text())
    assert runtime["correlation_id"] == status["correlation_id"]
    assert runtime["counters"]["run_finished"] == 1

    assert main(["verify", ran["run_dir"]]) == EXIT_OK
    assert _out(capsys)["verified"] is True

    assert main(["show", ran["run_dir"]]) == EXIT_OK
    shown = capsys.readouterr().out
    assert shown.startswith(f"# Backtest report `{ran['run_id']}`")
    assert "SIMULATED RESULTS" in shown and "## Caveats for this run" in shown


def test_running_the_same_spec_again_reuses_the_run_directory(workspace, capsys):
    main(["run", "--config", "spec.json"])
    first = _out(capsys)
    main(["run", "--config", "spec.json"])
    second = _out(capsys)

    assert first["run_id"] == second["run_id"]
    assert first["result_hash"] == second["result_hash"]
    runs = [path.name for path in Path("runs").iterdir() if path.name != "status"]
    assert runs == [first["run_id"]]


def test_an_interrupted_write_is_not_mistaken_for_a_run_and_a_rerun_completes_it(
    workspace, capsys, monkeypatch
):
    """Restart behaviour: the manifest is written last, so a half-written run has none."""
    real_json = run_store._write_json

    def fail_on_metrics(path, value):
        if path.name == "metrics.json":
            raise OSError(28, "No space left on device")
        real_json(path, value)

    monkeypatch.setattr(run_store, "_write_json", fail_on_metrics)
    assert main(["run", "--config", "spec.json"]) == EXIT_INTERNAL
    capsys.readouterr()

    (run_dir,) = (path for path in Path("runs").iterdir() if path.name != "status")
    assert not (run_dir / "manifest.json").exists()
    assert len(list((run_dir / "tables").glob("*.parquet"))) == 8  # tables got there first
    assert list(run_dir.rglob("*.partial")) == []
    status = json.loads(Path("runs/status/run.json").read_text())
    assert status["state"] == "FAILED" and status["error"]["message"] == "OSError"
    assert main(["verify", str(run_dir)]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "SOURCE_UNAVAILABLE"

    monkeypatch.setattr(run_store, "_write_json", real_json)
    assert main(["run", "--config", "spec.json"]) == EXIT_OK
    assert Path(_out(capsys)["run_dir"]) == run_dir
    assert main(["verify", str(run_dir)]) == EXIT_OK
    assert _out(capsys)["verified"] is True
    assert json.loads(Path("runs/status/run.json").read_text())["state"] == "SUCCEEDED"


def test_seed_dataset_and_output_can_be_overridden(workspace, capsys):
    main(["run", "--config", "spec.json", "--out", "elsewhere", "--seed", "6"])
    ran = _out(capsys)

    assert ran["run_dir"].startswith("elsewhere/")
    manifest = json.loads((Path(ran["run_dir"]) / "manifest.json").read_text())
    assert manifest["seed"] == 6

    assert main(["run", "--config", "spec.json", "--dataset", "missing"]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "SOURCE_UNAVAILABLE"


def test_the_runs_directory_can_come_from_the_environment(workspace, capsys, monkeypatch):
    monkeypatch.setenv("EBP_RUNS_DIR", "from-env")
    main(["run", "--config", "spec.json"])

    assert _out(capsys)["run_dir"].startswith("from-env/")


def test_walk_forward_writes_a_report(workspace, capsys):
    assert main(["walk-forward", "--config", "spec.json"]) == EXIT_OK
    summary = _out(capsys)

    assert summary["folds"] == 4  # 256 sessions: 80 to train, then 40-session steps
    assert summary["backtests_run"] == 4 * (2 + 1)
    assert summary["out_of_sample_sessions"] == 160
    directory = Path(summary["directory"])
    report = json.loads((directory / "walk_forward.json").read_text())
    assert report["kind"] == "walk_forward_report"
    assert report["result_hash"] == summary["result_hash"]
    assert "multiple testing" in (directory / "walk_forward.md").read_text()
    assert json.loads(Path("runs/status/walk-forward.json").read_text())["state"] == "SUCCEEDED"


def test_pit_query_answers_as_of_an_instant(workspace, capsys):
    arguments = ["pit-query", "data", "--instrument", "FIX-EQ-0001", "--limit", "2"]
    assert main([*arguments, "--as-of", "2023-03-01T10:15:00Z"]) == EXIT_OK
    early = _out(capsys)
    assert main([*arguments, "--as-of", "2023-03-01T15:30:00+05:30"]) == EXIT_OK
    at_close = _out(capsys)

    assert early["rows_returned"] == 2
    assert early["bars"][-1]["session_date"] == "2023-03-01"
    assert early["bars"][-1]["available_at"] == "2023-03-01T10:10:00Z"
    # At the close itself the day's bar has not been published yet.
    assert at_close["bars"][-1]["session_date"] == "2023-02-28"
    assert at_close["rows_matched"] == early["rows_matched"] - 1

    assert main([*arguments, "--as-of", "2023-03-01 10:15"]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "INVALID_INPUT"


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_any_mode_but_fixture_is_refused_before_anything_runs(workspace, capsys, monkeypatch, mode):
    monkeypatch.setenv("TRADING_MODE", mode)

    assert main(["run", "--config", "spec.json"]) == EXIT_REFUSED
    error = _error(capsys)
    assert error["code"] == "PERMISSION_DENIED"
    assert error["details"] == {"mode": mode}
    assert not Path("runs").exists()


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (lambda spec: spec["backtest"].update(mode="live_read_only"), "PERMISSION_DENIED"),
        (lambda spec: spec["backtest"].update(leverage=2), "CONFIG_INVALID"),
        (
            lambda spec: spec["backtest"]["execution"].update(execution_lag_sessions=0),
            "LOOKAHEAD_VIOLATION",
        ),
        (lambda spec: spec["backtest"]["strategy"].update(name="crystal_ball"), "CONFIG_INVALID"),
        (lambda spec: spec["backtest"].update(end_date="2025-06-30"), "STALE_INPUT"),
        (lambda spec: spec["backtest"].update(schema_version="3.0.0"), "SCHEMA_VERSION_MISMATCH"),
        (lambda spec: spec.update(dataset="nowhere"), "SOURCE_UNAVAILABLE"),
    ],
    ids=[
        "live-mode",
        "unknown-key",
        "zero-lag",
        "unknown-strategy",
        "beyond-calendar",
        "schema-version",
        "missing-dataset",
    ],
)
def test_a_refused_run_reports_a_code_and_leaves_no_run_behind(workspace, capsys, edit, code):
    spec = json.loads(json.dumps(SPEC))
    edit(spec)
    Path("spec.json").write_text(json.dumps(spec))

    assert main(["run", "--config", "spec.json"]) == EXIT_REFUSED
    error = _error(capsys)
    assert error["code"] == code
    assert set(error) == {"code", "message", "details"}
    runs = Path("runs")
    produced = [path.name for path in runs.iterdir()] if runs.exists() else []
    assert [name for name in produced if name != "status"] == []
    if "status" in produced:  # the job got far enough to be tracked: it must say it failed
        status = json.loads((runs / "status" / "run.json").read_text())
        assert status["state"] == "FAILED" and status["error"]["code"] == code


def test_a_missing_or_incomplete_request_is_refused(workspace, capsys):
    assert main(["run", "--config", "nope.json"]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "SOURCE_UNAVAILABLE"

    spec = {key: value for key, value in SPEC.items() if key != "walk_forward"}
    Path("spec.json").write_text(json.dumps(spec))
    assert main(["walk-forward", "--config", "spec.json"]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "CONFIG_INVALID"

    assert main(["verify", "runs/does-not-exist"]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "SOURCE_UNAVAILABLE"

    assert main(["gen-fixtures", "--out", "x", "--start", "2024-06-01", "--end", "2024-01-01"]) == (
        EXIT_REFUSED
    )
    assert _error(capsys)["code"] == "CONFIG_INVALID"


def test_verify_exits_differently_when_the_run_does_not_reproduce(workspace, capsys):
    main(["run", "--config", "spec.json"])
    run_dir = Path(_out(capsys)["run_dir"])
    path = run_dir / "tables" / "equity.parquet"
    equity = pl.read_parquet(path)
    equity.with_columns(pl.col("equity_e4") + 1).write_parquet(path)

    assert main(["verify", str(run_dir)]) == EXIT_NOT_VERIFIED
    captured = capsys.readouterr()
    assert json.loads(captured.out)["verified"] is False
    error = json.loads(captured.err.strip().splitlines()[-1])["error"]
    assert error["code"] == "VERIFICATION_FAILED"
    assert error["details"]["failed_checks"] == ["stored_tables_hash"]


def test_verify_refuses_a_manifest_it_cannot_rebuild(workspace, capsys):
    main(["run", "--config", "spec.json"])
    run_dir = Path(_out(capsys)["run_dir"])
    path = run_dir / "manifest.json"
    manifest = json.loads(path.read_text())

    manifest["strategy"]["name"] = "someone_elses_strategy"
    path.write_text(json.dumps(manifest))
    assert main(["verify", str(run_dir)]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "MISSING_CAPABILITY"

    del manifest["result_hash"]
    path.write_text(json.dumps(manifest))
    assert main(["verify", str(run_dir)]) == EXIT_REFUSED
    assert _error(capsys)["code"] == "INVALID_INPUT"


def test_an_unexpected_failure_is_reported_without_a_traceback_or_its_message(
    workspace, capsys, monkeypatch
):
    def explode(dataset_dir):
        raise RuntimeError("secret-token-abc leaked into an exception message")

    monkeypatch.setattr(cli, "load_dataset", explode)

    assert main(["validate", "data"]) == EXIT_INTERNAL
    captured = capsys.readouterr()
    assert json.loads(captured.err.strip().splitlines()[-1])["error"]["code"] == "INTERNAL"
    assert "secret-token-abc" not in captured.err
    assert "Traceback" not in captured.err


def test_logs_are_json_lines_on_stderr_and_never_mixed_into_stdout(workspace, capsys):
    assert main(["--log-level", "INFO", "run", "--config", "spec.json"]) == EXIT_OK
    captured = capsys.readouterr()

    json.loads(captured.out)  # stdout is exactly one JSON document
    events = [json.loads(line) for line in captured.err.strip().splitlines()]
    names = [event["event"] for event in events]
    assert names[0] == "command_started" and names[-1] == "command_finished"
    assert {"run_started", "run_finished", "run_written"} <= set(names)
    assert len({event["correlation_id"] for event in events}) == 1
    assert all(event["level"] == "INFO" for event in events)

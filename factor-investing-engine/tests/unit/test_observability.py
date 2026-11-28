from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Iterator, List

import pytest

from factor_engine.errors import EngineError, ErrorCode
from factor_engine.observability import (
    LOGGER_NAME,
    REDACTED,
    STATE_CANCELLED,
    STATE_FAILED,
    STATE_RUNNING,
    STATE_SUCCEEDED,
    Deadline,
    JobStatus,
    Metrics,
    configure_logging,
    log_event,
    redact,
)


class FakeClock:
    def __init__(self, readings: List[float]) -> None:
        self._readings = iter(readings)

    def __call__(self) -> float:
        return next(self._readings)


def test_redaction_is_recursive_and_keyed_on_names() -> None:
    payload = {
        "dataset_id": "syn-1",
        "api_key": "abc",
        "Authorization": "Bearer abc",
        "nested": {"client_id": "C1", "password": "p", "rows": 3},
        "items": [{"access_token": "t", "ok": True}, ("otp", 1)],
        "account_number": "0001",
        "pan": "placeholder",
        "company": "kept",  # contains "pan" but is not the word
        "desktop": "kept",  # contains "otp" but is not the word
    }
    assert redact(payload) == {
        "dataset_id": "syn-1",
        "api_key": REDACTED,
        "Authorization": REDACTED,
        "nested": {"client_id": REDACTED, "password": REDACTED, "rows": 3},
        "items": [{"access_token": REDACTED, "ok": True}, ["otp", 1]],
        "account_number": REDACTED,
        "pan": REDACTED,
        "company": "kept",
        "desktop": "kept",
    }
    assert redact("plain") == "plain" and redact(None) is None
    assert payload["api_key"] == "abc"  # the input is not modified


def test_metrics_count_gauge_and_time() -> None:
    metrics = Metrics(clock=FakeClock([10.0, 11.5, 20.0, 20.25]))
    metrics.count("rows")
    metrics.count("rows", 4)
    metrics.gauge("coverage", 0.5)
    metrics.gauge("coverage", 0.75)  # a gauge keeps the latest value
    with metrics.timer("stage.load"):
        pass
    with metrics.timer("stage.load"):
        pass
    assert metrics.to_dict() == {
        "counters": {"rows": 5},
        "gauges": {"coverage": 0.75},
        "timers_seconds": {"stage.load": {"total": 1.75, "calls": 2}},
    }


def test_timer_records_a_stage_that_raised() -> None:
    metrics = Metrics(clock=FakeClock([0.0, 2.0]))
    with pytest.raises(RuntimeError), metrics.timer("stage.broken"):
        raise RuntimeError("boom")
    assert metrics.to_dict()["timers_seconds"] == {"stage.broken": {"total": 2.0, "calls": 1}}


def test_deadline_expires_only_after_its_budget() -> None:
    deadline = Deadline(5.0, clock=FakeClock([100.0, 104.0, 105.0, 105.5]))  # starts at t=100
    deadline.check("early")  # t=104
    deadline.check("on the dot")  # t=105: not yet over
    with pytest.raises(EngineError) as excinfo:
        deadline.check("late")
    assert excinfo.value.code is ErrorCode.DEADLINE_EXCEEDED
    assert excinfo.value.details == {"stage": "late", "deadline_seconds": 5.0}


def test_deadline_without_a_budget_never_expires_and_bad_budgets_are_rejected() -> None:
    unlimited = Deadline(None, clock=FakeClock([]))  # the clock is never consulted
    for _ in range(3):
        unlimited.check("any")
    for bad in (0, -1.0):
        with pytest.raises(EngineError) as excinfo:
            Deadline(bad)
        assert excinfo.value.code is ErrorCode.CONFIG_INVALID


def test_job_status_lifecycle(tmp_path: Path) -> None:
    assert JobStatus.read(tmp_path) is None  # no run yet: unknown, not "ok"
    status = JobStatus(tmp_path, "run-1", "report")
    running = JobStatus.read(tmp_path)
    assert running is not None
    assert (running["state"], running["run_id"], running["command"]) == (
        STATE_RUNNING,
        "run-1",
        "report",
    )
    assert running["finished_at"] is None and running["error"] is None
    assert running["started_at"].endswith("+00:00")  # UTC

    status.succeed(["report.json", "nav.parquet"])
    done = JobStatus.read(tmp_path)
    assert done is not None and done["state"] == STATE_SUCCEEDED
    assert done["outputs"] == ["report.json", "nav.parquet"] and done["finished_at"] is not None


def test_job_status_failure_is_recorded_and_redacted(tmp_path: Path) -> None:
    JobStatus(tmp_path, "run-2", "report").fail(
        {"code": "STALE_INPUT", "message": "prices end early", "details": {"api_key": "abc"}}
    )
    failed = JobStatus.read(tmp_path)
    assert failed is not None and failed["state"] == STATE_FAILED
    assert failed["error"] == {
        "code": "STALE_INPUT",
        "message": "prices end early",
        "details": {"api_key": REDACTED},
    }
    JobStatus(tmp_path, "run-3", "report").fail({"code": "CANCELLED"}, state=STATE_CANCELLED)
    cancelled = JobStatus.read(tmp_path)
    assert cancelled is not None
    assert (cancelled["state"], cancelled["run_id"]) == (STATE_CANCELLED, "run-3")
    assert not list(tmp_path.glob("*.tmp"))  # written atomically, nothing left behind


def test_unreadable_status_documents_are_not_trusted(tmp_path: Path) -> None:
    (tmp_path / JobStatus.FILE_NAME).write_text("[1, 2]", encoding="utf-8")
    assert JobStatus.read(tmp_path) is None


@pytest.fixture()
def clean_logger() -> Iterator[None]:
    yield
    logging.getLogger(LOGGER_NAME).handlers.clear()


@pytest.mark.usefixtures("clean_logger")
def test_logs_are_json_lines_with_a_correlation_id(capsys: pytest.CaptureFixture[str]) -> None:
    logger = configure_logging("INFO", "run-abc")
    log_event("inputs_validated", dataset_id="syn-1", rows=3, api_key="do-not-print")
    log_event("too_detailed", level=logging.DEBUG)
    log_event("stage_failed", level=logging.ERROR, code="STALE_INPUT")
    captured = capsys.readouterr()
    assert captured.out == ""  # logs go to stderr; stdout stays clean for command output
    assert "do-not-print" not in captured.err
    records = [json.loads(line) for line in captured.err.splitlines()]
    assert [r["event"] for r in records] == ["inputs_validated", "stage_failed"]
    first, second = records
    assert first["run_id"] == second["run_id"] == "run-abc"
    assert first["level"] == "INFO" and second["level"] == "ERROR"
    assert first["fields"] == {"dataset_id": "syn-1", "rows": 3, "api_key": REDACTED}
    assert first["ts"].endswith("+00:00")
    assert logger.propagate is False

    # Reconfiguring replaces the handler instead of stacking a second one.
    configure_logging("WARNING", "run-def")
    log_event("quiet")
    log_event("loud", level=logging.WARNING)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["run_id"] == "run-def"


@pytest.mark.usefixtures("clean_logger")
def test_logged_exceptions_carry_their_type_only(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "run-exc")
    try:
        raise ValueError("secret detail in the message")
    except ValueError:
        logging.getLogger(LOGGER_NAME).error("unexpected_error", exc_info=True)
    record = json.loads(capsys.readouterr().err)
    assert record["exception"] == "ValueError"
    assert "secret detail" not in json.dumps(record)

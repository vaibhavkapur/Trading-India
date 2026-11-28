"""Metrics, deadlines, structured logs and job status.

Logs are JSON lines on stderr, tagged with a per-run correlation ID. The engine handles no
credentials or account data in fixture mode; redaction is applied anyway so that a future
credentialed adapter cannot leak through this path by accident.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional

from factor_engine.adapters.fixture_io import write_json_atomic
from factor_engine.errors import EngineError, ErrorCode

LOGGER_NAME = "factor_engine"
REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"token|secret|password|passwd|api[_-]?key|authori[sz]ation|credential|account|client[_-]?id"
    r"|\botp\b|\bpan\b",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """Replace values under sensitive-looking keys, recursively."""
    if isinstance(value, dict):
        return {
            str(k): REDACTED if _SENSITIVE_KEY.search(str(k)) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


class Metrics:
    """In-process counters, gauges and stage timers, exported with every run."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self.counters: Dict[str, int] = {}
        self.gauges: Dict[str, float] = {}
        self._timer_total: Dict[str, float] = {}
        self._timer_calls: Dict[str, int] = {}

    def count(self, name: str, amount: int = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + amount

    def gauge(self, name: str, value: float) -> None:
        self.gauges[name] = value

    @contextmanager
    def timer(self, name: str) -> Iterator[None]:
        started = self._clock()
        try:
            yield
        finally:
            self._timer_total[name] = self._timer_total.get(name, 0.0) + self._clock() - started
            self._timer_calls[name] = self._timer_calls.get(name, 0) + 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "counters": dict(sorted(self.counters.items())),
            "gauges": dict(sorted(self.gauges.items())),
            "timers_seconds": {
                name: {"total": round(total, 6), "calls": self._timer_calls[name]}
                for name, total in sorted(self._timer_total.items())
            },
        }


class Deadline:
    """Cooperative deadline: long loops call ``check`` and stop cleanly when time is up."""

    def __init__(
        self, seconds: Optional[float], clock: Callable[[], float] = time.monotonic
    ) -> None:
        if seconds is not None and seconds <= 0:
            raise EngineError(ErrorCode.CONFIG_INVALID, "deadline must be a positive number")
        self._clock = clock
        self._seconds = seconds
        self._expires = None if seconds is None else clock() + seconds

    def check(self, stage: str) -> None:
        if self._expires is not None and self._clock() > self._expires:
            raise EngineError(
                ErrorCode.DEADLINE_EXCEEDED,
                "run exceeded its deadline and was stopped",
                {"stage": stage, "deadline_seconds": self._seconds},
            )


class _JsonFormatter(logging.Formatter):
    def __init__(self, run_id: str) -> None:
        super().__init__()
        self._run_id = run_id

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "run_id": self._run_id,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload["fields"] = redact(fields)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = record.exc_info[0].__name__
        return json.dumps(payload, sort_keys=True, default=str)


def configure_logging(level: str, run_id: str) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter(run_id))
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def log_event(event: str, level: int = logging.INFO, **fields: Any) -> None:
    logging.getLogger(LOGGER_NAME).log(level, event, extra={"fields": fields})


STATE_RUNNING = "running"
STATE_SUCCEEDED = "succeeded"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"


class JobStatus:
    """Job-status file: what ran, whether it finished, and why not if it did not."""

    FILE_NAME = "status.json"

    def __init__(self, output_dir: Path, run_id: str, command: str) -> None:
        self._path = Path(output_dir) / self.FILE_NAME
        self._document: Dict[str, Any] = {
            "run_id": run_id,
            "command": command,
            "state": STATE_RUNNING,
            "started_at": _now(),
            "finished_at": None,
            "error": None,
            "outputs": [],
        }
        self._write()

    def _write(self) -> None:
        write_json_atomic(self._path, self._document)

    def succeed(self, outputs: Any) -> None:
        self._document.update(
            {"state": STATE_SUCCEEDED, "finished_at": _now(), "outputs": list(outputs)}
        )
        self._write()

    def fail(self, error: Dict[str, Any], state: str = STATE_FAILED) -> None:
        self._document.update({"state": state, "finished_at": _now(), "error": redact(error)})
        self._write()

    @classmethod
    def read(cls, output_dir: Path) -> Optional[Dict[str, Any]]:
        path = Path(output_dir) / cls.FILE_NAME
        if not path.is_file():
            return None
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

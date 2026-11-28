"""Structured logs, counters and job status.

Logs are one JSON object per line on stderr. Every line carries a correlation ID that is
random per invocation and identifies nothing about a person or an account. Values under
keys that look like credentials or account identifiers are redacted before they are
written, so that a future adapter cannot leak one by logging a payload.

Wall-clock times appear only here and in ``runtime.json``. They never enter a manifest or
a hash.
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from .._version import SCHEMA_VERSION
from ..errors import BacktestError

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
REDACTED = "[REDACTED]"
_SENSITIVE = re.compile(
    r"token|secret|passw|api[_-]?key|authori[sz]ation|cookie|otp|totp|\bpin\b|"
    r"client[_-]?id|account|\bpan\b|aadhaar|mobile|email",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """Replace values under credential-like or identity-like keys, at any depth."""
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if _SENSITIVE.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:12]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonLogger:
    """Writes events as JSON lines. Usable wherever an event sink is expected."""

    def __init__(
        self,
        stream: TextIO | None = None,
        level: str = "INFO",
        correlation_id: str | None = None,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._threshold = LEVELS.get(level.upper(), LEVELS["INFO"])
        self.correlation_id = correlation_id or new_correlation_id()
        self._clock = clock
        self.counters: dict[str, int] = {}

    def event(
        self, name: str, fields: Mapping[str, Any] | None = None, level: str = "INFO"
    ) -> None:
        self.counters[name] = self.counters.get(name, 0) + 1
        if LEVELS.get(level, LEVELS["INFO"]) < self._threshold:
            return
        record = {
            "ts": self._clock(),
            "level": level,
            "event": name,
            "correlation_id": self.correlation_id,
        }
        record.update(redact(dict(fields or {})))
        self._stream.write(json.dumps(record, sort_keys=True, default=str) + "\n")
        self._stream.flush()

    def __call__(self, name: str, fields: Mapping[str, Any]) -> None:
        self.event(name, fields)

    def error(self, name: str, exc: BaseException) -> None:
        if isinstance(exc, BacktestError):
            self.event(name, {"error": exc.to_dict()}, level="ERROR")
        else:
            self.event(name, {"error": {"type": type(exc).__name__}}, level="ERROR")


def log_level_from_environment() -> str:
    level = os.environ.get("EBP_LOG_LEVEL", "WARNING").upper()
    return level if level in LEVELS else "WARNING"


class JobStatus:
    """A small status file that says whether a job is running, done or failed, and why."""

    def __init__(self, path: Path, job: str, correlation_id: str) -> None:
        self._path = path
        self._state: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "job": job,
            "state": "RUNNING",
            "correlation_id": correlation_id,
            "started_at": _utc_now(),
            "finished_at": None,
            "error": None,
            "summary": {},
        }
        self._write()

    def _write(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(self._path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(redact(self._state), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(temporary, self._path)

    def succeed(self, summary: Mapping[str, Any] | None = None) -> None:
        self._state.update(state="SUCCEEDED", finished_at=_utc_now(), summary=dict(summary or {}))
        self._write()

    def fail(self, exc: BaseException) -> None:
        error = (
            exc.to_dict()
            if isinstance(exc, BacktestError)
            else {"code": "UNEXPECTED", "message": type(exc).__name__, "details": {}}
        )
        self._state.update(state="FAILED", finished_at=_utc_now(), error=error)
        self._write()

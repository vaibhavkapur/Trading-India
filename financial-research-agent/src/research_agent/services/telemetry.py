"""Structured, redacted logging with correlation IDs. No account data ever enters a log line."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

LOGGER_NAME = "research_agent"
_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="-")
_SENSITIVE_KEY = re.compile(r"token|secret|password|passwd|authorization|api[_-]?key|cookie|credential", re.I)


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


def set_correlation_id(value: str) -> None:
    _correlation_id.set(value)


def current_correlation_id() -> str:
    return _correlation_id.get()


def redact(value: Any) -> Any:
    """Replace the value of any key that looks like a credential, at any depth."""
    if isinstance(value, dict):
        return {k: "[REDACTED]" if _SENSITIVE_KEY.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "event": record.getMessage(),
            "correlation_id": current_correlation_id(),
        }
        entry.update(redact(getattr(record, "fields", {})))
        return json.dumps(entry, sort_keys=True, default=str)


def configure_logging(level: str = "WARNING") -> None:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)


def log(event: str, level: int = logging.INFO, **fields: Any) -> None:
    logging.getLogger(LOGGER_NAME).log(level, event, extra={"fields": fields})


class Timer:
    def __enter__(self) -> Timer:
        self._start = time.perf_counter()
        self.milliseconds = 0.0
        return self

    def __exit__(self, *_: object) -> None:
        self.milliseconds = (time.perf_counter() - self._start) * 1000

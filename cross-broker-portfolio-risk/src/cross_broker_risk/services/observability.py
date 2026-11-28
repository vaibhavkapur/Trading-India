"""In-process metrics and structured, redacted logging.

Logs carry a correlation id, counts and codes. They never carry account
aliases, positions or payloads; ``redact`` enforces that for any field whose
name suggests an identifier or credential, in case a caller passes one.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

LOGGER_NAME = "cross_broker_risk"
REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"token|secret|password|passwd|authorization|api[_-]?key|credential|"
    r"account|alias|client[_-]?id|\bpan\b|totp|otp",
    re.IGNORECASE,
)


def redact(fields: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in fields.items():
        if _SENSITIVE_KEY.search(key):
            cleaned[key] = REDACTED
        elif isinstance(value, Mapping):
            cleaned[key] = redact(value)
        else:
            cleaned[key] = value
    return cleaned


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}))
        return json.dumps(payload, sort_keys=True, default=str)


def configure_logging(level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(_JsonFormatter())
        logger.addHandler(handler)
    return logger


def log_event(event: str, correlation_id: str, level: int = logging.INFO, **fields: Any) -> None:
    logging.getLogger(LOGGER_NAME).log(
        level, event, extra={"fields": {"correlation_id": correlation_id, **redact(fields)}}
    )


class Metrics:
    """Thread-safe counters, gauges and timings, exported as plain JSON."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._timings: dict[str, list[float]] = {}

    @staticmethod
    def _key(name: str, labels: Mapping[str, str]) -> tuple[str, tuple[tuple[str, str], ...]]:
        return name, tuple(sorted(labels.items()))

    def inc(self, name: str, value: int = 1, **labels: str) -> None:
        with self._lock:
            key = self._key(name, labels)
            self._counters[key] = self._counters.get(key, 0) + value

    def gauge(self, name: str, value: float, **labels: str) -> None:
        with self._lock:
            self._gauges[self._key(name, labels)] = value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            count, total, maximum = self._timings.get(name, [0.0, 0.0, 0.0])
            self._timings[name] = [count + 1, total + seconds, max(maximum, seconds)]

    def counter(self, name: str, **labels: str) -> int:
        with self._lock:
            return self._counters.get(self._key(name, labels), 0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": [
                    {"name": name, "labels": dict(labels), "value": value}
                    for (name, labels), value in sorted(self._counters.items())
                ],
                "gauges": [
                    {"name": name, "labels": dict(labels), "value": value}
                    for (name, labels), value in sorted(self._gauges.items())
                ],
                "timings": [
                    {
                        "name": name,
                        "count": int(count),
                        "sum_seconds": round(total, 6),
                        "max_seconds": round(maximum, 6),
                    }
                    for name, (count, total, maximum) in sorted(self._timings.items())
                ],
            }

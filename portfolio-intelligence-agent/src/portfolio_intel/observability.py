"""Structured redacted logging and in-process observability metrics."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEY_PATTERN = re.compile(
    r"(token|secret|password|apikey|api_key|authorization|bearer|client_id|account_number|pan|dp_id|bo_id|email|phone)",
    re.IGNORECASE,
)
PAN_VALUE_PATTERN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
BEARER_VALUE_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)
EMAIL_VALUE_PATTERN = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

REDACTED = "[REDACTED]"


def redact_value(value: Any) -> Any:
    """Recursively redact sensitive keys and PII/secret patterns from log payloads."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if SENSITIVE_KEY_PATTERN.search(str(k)):
                sanitized[str(k)] = REDACTED
            else:
                sanitized[str(k)] = redact_value(v)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        text = BEARER_VALUE_PATTERN.sub(r"\1[REDACTED]", value)
        text = PAN_VALUE_PATTERN.sub(REDACTED, text)
        text = EMAIL_VALUE_PATTERN.sub(REDACTED, text)
        return text
    return value


def new_correlation_id() -> str:
    return f"pia-{uuid.uuid4().hex[:12]}"


class StructuredLogger:
    """Emits single-line redacted JSON logs with correlation IDs."""

    def __init__(self, name: str = "portfolio_intel") -> None:
        self._logger = logging.getLogger(name)
        if not self._logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self.recent_events: list[dict[str, Any]] = []

    def emit(
        self,
        level: str,
        event: str,
        *,
        correlation_id: str,
        fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": level.upper(),
            "event": event,
            "correlation_id": correlation_id,
            "fields": redact_value(fields or {}),
        }
        self.recent_events.append(payload)
        if len(self.recent_events) > 200:
            self.recent_events = self.recent_events[-200:]
        line = json.dumps(payload, sort_keys=True, default=str)
        log_fn = getattr(self._logger, level.lower(), self._logger.info)
        log_fn(line)
        return payload


@dataclass
class MetricsRegistry:
    """Tracks request counts, durations, freshness/coverage, and correctness failures."""

    request_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    failures_by_code: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    correctness_failures: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    durations_ms: list[float] = field(default_factory=list)
    last_coverage_ratio: float | None = None
    last_max_quote_age_seconds: int | None = None
    last_correlation_id: str | None = None

    def record_request(
        self,
        *,
        correlation_id: str,
        duration_ms: float,
        succeeded: bool,
        error_code: str | None = None,
        coverage_ratio: float | None = None,
        max_quote_age_seconds: int | None = None,
    ) -> None:
        self.request_count += 1
        self.last_correlation_id = correlation_id
        self.durations_ms.append(round(duration_ms, 3))
        if len(self.durations_ms) > 1000:
            self.durations_ms = self.durations_ms[-1000:]
        if succeeded:
            self.success_count += 1
        else:
            self.failure_count += 1
            if error_code:
                self.failures_by_code[error_code] += 1
        if coverage_ratio is not None:
            self.last_coverage_ratio = round(coverage_ratio, 4)
        if max_quote_age_seconds is not None:
            self.last_max_quote_age_seconds = max_quote_age_seconds

    def record_correctness_event(self, category: str, count: int = 1) -> None:
        self.correctness_failures[category] += count

    def snapshot(self) -> dict[str, Any]:
        avg_ms = (
            round(sum(self.durations_ms) / len(self.durations_ms), 3) if self.durations_ms else 0.0
        )
        max_ms = round(max(self.durations_ms), 3) if self.durations_ms else 0.0
        return {
            "request_count": self.request_count,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "failures_by_code": dict(self.failures_by_code),
            "correctness_events": dict(self.correctness_failures),
            "processing_duration_ms": {
                "samples": len(self.durations_ms),
                "avg": avg_ms,
                "max": max_ms,
            },
            "last_coverage_ratio": self.last_coverage_ratio,
            "last_max_quote_age_seconds": self.last_max_quote_age_seconds,
            "last_correlation_id": self.last_correlation_id,
        }

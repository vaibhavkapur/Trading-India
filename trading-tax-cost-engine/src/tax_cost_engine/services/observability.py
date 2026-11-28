"""Structured redacted JSON logging, correlation IDs, and operational metrics."""

from __future__ import annotations

import json
import logging
import sys
import threading
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from tax_cost_engine.domain.reconciler import redact_contract_note_text

_CORRELATION_ID: ContextVar[str] = ContextVar("ttce_correlation_id", default="uncorrelated")

_SENSITIVE_KEYS = frozenset(
    {
        "account_ref",
        "account_id",
        "pan",
        "client_id",
        "ucc",
        "bo_id",
        "access_token",
        "api_key",
        "api_secret",
        "authorization",
        "password",
        "otp",
        "email",
        "phone",
    }
)


def new_correlation_id() -> str:
    cid = f"cid-{uuid.uuid4().hex[:12]}"
    _CORRELATION_ID.set(cid)
    return cid


def get_correlation_id() -> str:
    return _CORRELATION_ID.get()


def set_correlation_id(cid: str) -> None:
    _CORRELATION_ID.set(cid)


def redact_mapping(payload: dict[str, Any]) -> dict[str, Any]:
    """Recursively strip sensitive keys and scrub PII patterns before emitting logs."""
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        if key.lower() in _SENSITIVE_KEYS:
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, dict):
            cleaned[key] = redact_mapping(value)
        elif isinstance(value, list):
            cleaned[key] = [
                redact_mapping(item)
                if isinstance(item, dict)
                else redact_contract_note_text(item)
                if isinstance(item, str)
                else item
                for item in value
            ]
        elif isinstance(value, str):
            cleaned[key] = redact_contract_note_text(value)
        else:
            cleaned[key] = value
    return cleaned


class RedactedJsonLogger:
    """Emits single-line JSON logs to stderr with correlation IDs and strict PII redaction."""

    def __init__(self, name: str = "tax_cost_engine", level: str = "INFO") -> None:
        self._logger = logging.getLogger(name)
        self._logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        if not self._logger.handlers:
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.propagate = False

    def emit(self, level: str, event: str, **fields: Any) -> None:
        numeric_level = getattr(logging, level.upper(), logging.INFO)
        if not self._logger.isEnabledFor(numeric_level):
            return
        record = {
            "ts_utc": datetime.now(UTC).isoformat(),
            "level": level.upper(),
            "correlation_id": get_correlation_id(),
            "event": event,
            **redact_mapping(fields),
        }
        self._logger.log(numeric_level, json.dumps(record, default=str))


class MetricsCollector:
    """Process-local counters and timing aggregates for operational visibility."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total: dict[str, int] = {}
        self._requests_success: dict[str, int] = {}
        self._failures_by_code: dict[str, int] = {}
        self._duration_ms_total: dict[str, float] = {}
        self._correctness_events: dict[str, int] = {
            "missing_rate_blocked": 0,
            "reconciliation_discrepancy": 0,
            "lot_shortfall": 0,
        }

    def record_operation(
        self,
        operation: str,
        *,
        duration_ms: float,
        success: bool,
        error_code: str | None = None,
    ) -> None:
        with self._lock:
            self._requests_total[operation] = self._requests_total.get(operation, 0) + 1
            self._duration_ms_total[operation] = (
                self._duration_ms_total.get(operation, 0.0) + duration_ms
            )
            if success:
                self._requests_success[operation] = self._requests_success.get(operation, 0) + 1
            elif error_code:
                self._failures_by_code[error_code] = self._failures_by_code.get(error_code, 0) + 1

    def record_correctness(self, metric: str, count: int = 1) -> None:
        if count <= 0:
            return
        with self._lock:
            self._correctness_events[metric] = self._correctness_events.get(metric, 0) + count

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "requests_total": dict(self._requests_total),
                "requests_success": dict(self._requests_success),
                "failures_by_error_code": dict(self._failures_by_code),
                "duration_ms_total": {k: round(v, 3) for k, v in self._duration_ms_total.items()},
                "correctness_events": dict(self._correctness_events),
            }

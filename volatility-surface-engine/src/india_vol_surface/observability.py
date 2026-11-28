"""Structured redacted logging, correlation IDs, and operational metrics."""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

_SENSITIVE_KEY_PATTERNS = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|account[_-]?id|client[_-]?id|pan|cookie)",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)


def new_correlation_id() -> str:
    """Generate an opaque correlation ID without account or payload identifiers."""
    return f"vse-{uuid.uuid4().hex[:12]}"


def redact_value(value: Any) -> Any:
    """Recursively redact sensitive keys and bearer tokens from log/diagnostic payloads."""
    if isinstance(value, Mapping):
        sanitized: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _SENSITIVE_KEY_PATTERNS.search(key_str):
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = redact_value(v)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return _BEARER_PATTERN.sub(r"\1[REDACTED]", value)
    return value


class StructuredLogger:
    """JSON structured logger that enforces redaction on every event."""

    def __init__(self, name: str = "india_vol_surface", level: str = "INFO") -> None:
        self._logger = logging.getLogger(name)
        self._logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        if not self._logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.propagate = False

    def emit(
        self,
        level: str,
        event: str,
        *,
        correlation_id: Optional[str] = None,
        **fields: Any,
    ) -> Dict[str, Any]:
        record: Dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": level.upper(),
            "event": event,
            "correlation_id": correlation_id or new_correlation_id(),
            "fields": redact_value(fields),
        }
        line = json.dumps(record, sort_keys=True, default=str)
        log_fn = getattr(self._logger, level.lower(), self._logger.info)
        log_fn(line)
        return record


class MetricsRegistry:
    """Thread-safe in-process observability counters and latency/correctness summaries."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total: int = 0
        self._success_total: int = 0
        self._failures_by_code: Counter[str] = Counter()
        self._correctness_failures: Counter[str] = Counter()
        self._durations_ms: List[float] = []
        self._last_source_freshness_seconds: Optional[float] = None
        self._last_quote_coverage_ratio: Optional[float] = None

    def record_request(
        self,
        *,
        duration_ms: float,
        success: bool,
        error_code: Optional[str] = None,
        source_freshness_seconds: Optional[float] = None,
        quote_coverage_ratio: Optional[float] = None,
    ) -> None:
        with self._lock:
            self._requests_total += 1
            self._durations_ms.append(float(duration_ms))
            if len(self._durations_ms) > 1000:
                self._durations_ms = self._durations_ms[-1000:]
            if success:
                self._success_total += 1
            elif error_code:
                self._failures_by_code[error_code] += 1
            if source_freshness_seconds is not None:
                self._last_source_freshness_seconds = float(source_freshness_seconds)
            if quote_coverage_ratio is not None:
                self._last_quote_coverage_ratio = float(quote_coverage_ratio)

    def record_correctness_flag(self, category: str, count: int = 1) -> None:
        if count <= 0:
            return
        with self._lock:
            self._correctness_failures[category] += count

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            durations = sorted(self._durations_ms)
            count = len(durations)
            avg_ms = sum(durations) / count if count else 0.0
            p95_idx = int(0.95 * (count - 1)) if count else 0
            p95_ms = durations[p95_idx] if count else 0.0
            return {
                "requests_total": self._requests_total,
                "success_total": self._success_total,
                "failure_total": sum(self._failures_by_code.values()),
                "failures_by_code": dict(self._failures_by_code),
                "correctness_flags": dict(self._correctness_failures),
                "processing_duration_ms": {
                    "samples": count,
                    "mean": round(avg_ms, 4),
                    "p95": round(p95_ms, 4),
                    "max": round(durations[-1], 4) if count else 0.0,
                },
                "source_freshness_seconds": self._last_source_freshness_seconds,
                "quote_coverage_ratio": self._last_quote_coverage_ratio,
            }

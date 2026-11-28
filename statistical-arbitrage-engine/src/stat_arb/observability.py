"""Structured redacted logging, correlation IDs, metrics, and health output."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_SENSITIVE_KEY_PATTERN = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|auth|cookie|account[_-]?id|client[_-]?id|pan|aadhaar)",
    re.IGNORECASE,
)
_TOKEN_VALUE_PATTERN = re.compile(
    r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})",
    re.IGNORECASE,
)


def redact_value(key: str, value: Any) -> Any:
    """Recursively redact sensitive fields and credential-like strings."""
    if _SENSITIVE_KEY_PATTERN.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(key, item) for item in value]
    if isinstance(value, str) and _TOKEN_VALUE_PATTERN.search(value):
        return _TOKEN_VALUE_PATTERN.sub("[REDACTED]", value)
    return value


def new_correlation_id(prefix: str = "statarb") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


@dataclass
class JobMetrics:
    correlation_id: str
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    counts: Dict[str, int] = field(default_factory=dict)
    failures_by_code: Dict[str, int] = field(default_factory=dict)
    timings_ms: Dict[str, float] = field(default_factory=dict)
    freshness: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    _stage_starts: Dict[str, float] = field(default_factory=dict, repr=False)

    def inc(self, name: str, delta: int = 1) -> None:
        self.counts[name] = self.counts.get(name, 0) + delta

    def record_failure(self, error_code: str) -> None:
        self.failures_by_code[error_code] = self.failures_by_code.get(error_code, 0) + 1

    def start_stage(self, stage: str) -> None:
        self._stage_starts[stage] = time.perf_counter()

    def stop_stage(self, stage: str) -> float:
        start = self._stage_starts.pop(stage, None)
        if start is None:
            return 0.0
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self.timings_ms[stage] = round(self.timings_ms.get(stage, 0.0) + elapsed_ms, 3)
        return elapsed_ms

    def add_warning(self, warning: str) -> None:
        if warning not in self.warnings:
            self.warnings.append(warning)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "started_at_utc": self.started_at_utc,
            "counts": dict(self.counts),
            "failures_by_code": dict(self.failures_by_code),
            "timings_ms": dict(self.timings_ms),
            "freshness": redact_value("freshness", self.freshness),
            "warnings": list(self.warnings),
        }


class StructuredLogger:
    """JSON structured logger that redacts secrets and private identifiers."""

    def __init__(self, name: str = "stat_arb", correlation_id: Optional[str] = None) -> None:
        self._logger = logging.getLogger(name)
        self.correlation_id = correlation_id or new_correlation_id()
        self.records: List[Dict[str, Any]] = []

    def log(self, level: str, event: str, **fields: Any) -> Dict[str, Any]:
        safe_fields = redact_value("event_fields", fields)
        payload: Dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "level": level.upper(),
            "correlation_id": self.correlation_id,
            "event": event,
            "fields": safe_fields,
        }
        self.records.append(payload)
        log_fn = getattr(self._logger, level.lower(), self._logger.info)
        log_fn(json.dumps(payload, sort_keys=True, default=str))
        return payload

    def info(self, event: str, **fields: Any) -> Dict[str, Any]:
        return self.log("INFO", event, **fields)

    def warning(self, event: str, **fields: Any) -> Dict[str, Any]:
        return self.log("WARNING", event, **fields)

    def error(self, event: str, **fields: Any) -> Dict[str, Any]:
        return self.log("ERROR", event, **fields)

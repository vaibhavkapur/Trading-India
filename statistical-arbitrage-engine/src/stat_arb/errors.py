"""Structured error taxonomy for the statistical arbitrage engine.

Callers branch on ``StatArbError.code``, never on free-form message strings.
``details`` contains structured diagnostics safe for logging (never secrets).
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    SCHEMA_VERSION_MISMATCH = "SCHEMA_VERSION_MISMATCH"
    CONFIG_INVALID = "CONFIG_INVALID"
    MISSING_CAPABILITY = "MISSING_CAPABILITY"
    STALE_INPUT = "STALE_INPUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    LOOKAHEAD_VIOLATION = "LOOKAHEAD_VIOLATION"
    MISSING_BORROW_ASSUMPTION = "MISSING_BORROW_ASSUMPTION"
    RECONCILIATION_FAILED = "RECONCILIATION_FAILED"
    INSUFFICIENT_OBSERVATIONS = "INSUFFICIENT_OBSERVATIONS"
    UNSAFE_WRITE_BLOCKED = "UNSAFE_WRITE_BLOCKED"


class StatArbError(Exception):
    """Domain and boundary exception carrying a stable ErrorCode."""

    def __init__(self, code: ErrorCode, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: Dict[str, Any] = details

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "details": self.details,
        }


def require(
    condition: bool,
    code: ErrorCode,
    message: str,
    **details: Any,
) -> None:
    """Raise ``StatArbError`` unless ``condition`` holds."""
    if not condition:
        raise StatArbError(code, message, **details)

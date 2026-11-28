"""Error codes shared by every boundary of the engine.

Every failure that crosses a service or adapter boundary is an ``EngineError`` carrying one
of these codes, so callers can branch on the category without parsing messages.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    CONFIG_INVALID = "CONFIG_INVALID"
    MISSING_CAPABILITY = "MISSING_CAPABILITY"
    STALE_INPUT = "STALE_INPUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    LOOKAHEAD_VIOLATION = "LOOKAHEAD_VIOLATION"
    INFEASIBLE_CONSTRAINTS = "INFEASIBLE_CONSTRAINTS"
    RECONCILIATION_BREAK = "RECONCILIATION_BREAK"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"


# Process exit codes used by the CLI. 1 is reserved for unexpected (non-EngineError) failures.
EXIT_CODES: Dict[ErrorCode, int] = {
    ErrorCode.INVALID_INPUT: 10,
    ErrorCode.SCHEMA_MISMATCH: 11,
    ErrorCode.CONFIG_INVALID: 12,
    ErrorCode.MISSING_CAPABILITY: 13,
    ErrorCode.STALE_INPUT: 14,
    ErrorCode.PERMISSION_DENIED: 15,
    ErrorCode.SOURCE_UNAVAILABLE: 16,
    ErrorCode.LOOKAHEAD_VIOLATION: 17,
    ErrorCode.INFEASIBLE_CONSTRAINTS: 18,
    ErrorCode.RECONCILIATION_BREAK: 19,
    ErrorCode.DEADLINE_EXCEEDED: 20,
}


class EngineError(Exception):
    """A categorised failure. ``details`` must hold only non-sensitive, JSON-serialisable data."""

    def __init__(
        self, code: ErrorCode, message: str, details: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.details: Dict[str, Any] = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code.value, "message": self.message, "details": self.details}

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.code]

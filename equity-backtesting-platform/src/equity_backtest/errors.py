"""Error codes shared by every boundary of the platform.

A caller branches on ``BacktestError.code``, never on message text. ``details`` holds
structured context that is safe to log: it never contains credentials, because nothing
in this package handles any.
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    """A record breaks its contract: bad values, duplicates, a bar on a holiday."""

    SCHEMA_VERSION_MISMATCH = "SCHEMA_VERSION_MISMATCH"
    """A record or file declares a schema version this build does not read."""

    CONFIG_INVALID = "CONFIG_INVALID"
    """The run configuration is malformed or asks for something unsafe."""

    MISSING_CAPABILITY = "MISSING_CAPABILITY"
    """The request is well formed but not implemented (limit orders, F&O, a merger)."""

    STALE_INPUT = "STALE_INPUT"
    """An effective-dated input does not cover the requested dates."""

    PERMISSION_DENIED = "PERMISSION_DENIED"
    """A mode that needs consent or entitlement was requested. Always refused here."""

    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    """A dataset, file or run directory could not be read."""

    LOOKAHEAD_VIOLATION = "LOOKAHEAD_VIOLATION"
    """The engine was about to use information from the simulated future."""

    RECONCILIATION_FAILED = "RECONCILIATION_FAILED"
    """Cash, positions or orders do not add up to the fills and ledger."""

    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    """A re-run from a manifest did not reproduce the recorded result."""


class BacktestError(Exception):
    """The only exception type raised on purpose by this package."""

    def __init__(self, code: ErrorCode, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code.value, "message": self.message, "details": self.details}


def invalid(message: str, **details: Any) -> BacktestError:
    return BacktestError(ErrorCode.INVALID_INPUT, message, **details)


def require(condition: bool, message: str, **details: Any) -> None:
    """Raise ``INVALID_INPUT`` unless ``condition`` holds."""
    if not condition:
        raise invalid(message, **details)

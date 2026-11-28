"""Explicit error codes and exception hierarchy for Portfolio Intelligence Agent."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    SCHEMA_VERSION_MISMATCH = "SCHEMA_VERSION_MISMATCH"
    INVALID_ISIN = "INVALID_ISIN"
    UNKNOWN_INSTRUMENT = "UNKNOWN_INSTRUMENT"
    DUPLICATE_HOLDING_ID = "DUPLICATE_HOLDING_ID"
    MISSING_COST_BASIS = "MISSING_COST_BASIS"
    MISSING_VALUATION = "MISSING_VALUATION"
    STALE_INPUT = "STALE_INPUT"
    STALE_QUOTE = "STALE_QUOTE"
    UNSUPPORTED_CAPABILITY = "UNSUPPORTED_CAPABILITY"
    WRITE_OPERATION_DENIED = "WRITE_OPERATION_DENIED"
    BROKER_UNAVAILABLE = "BROKER_UNAVAILABLE"
    BROKER_TIMEOUT = "BROKER_TIMEOUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    HOST_NOT_ALLOWLISTED = "HOST_NOT_ALLOWLISTED"
    PARTIAL_COVERAGE = "PARTIAL_COVERAGE"
    EXPLANATION_UNGROUNDED = "EXPLANATION_UNGROUNDED"


class PortfolioIntelError(Exception):
    """Base error carrying a machine-readable ErrorCode and safe details."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "details": self.details,
        }


class ValidationError(PortfolioIntelError):
    """Raised when an input payload fails schema or invariant validation."""


class CapabilityError(PortfolioIntelError):
    """Raised when a forbidden write or unsupported broker capability is requested."""


class AdapterError(PortfolioIntelError):
    """Raised when an external or fixture adapter cannot serve a request safely."""


class ExplanationGroundingError(PortfolioIntelError):
    """Raised when an explanation fails evidence-grounding verification."""

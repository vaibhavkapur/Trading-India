"""Structured error codes and exception hierarchy for the Volatility Surface Engine."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(str, Enum):
    """Canonical machine-readable error codes across ingestion, math, and service boundaries."""

    INVALID_INPUT = "INVALID_INPUT"
    INVALID_PRICE = "INVALID_PRICE"
    MISSING_CAPABILITY = "MISSING_CAPABILITY"
    STALE_INPUT = "STALE_INPUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    CONFIGURATION_ERROR = "CONFIGURATION_ERROR"
    EXTRAPOLATION_REJECTED = "EXTRAPOLATION_REJECTED"
    SPARSE_EXPIRY = "SPARSE_EXPIRY"
    CALIBRATION_FAILED = "CALIBRATION_FAILED"
    ARBITRAGE_VIOLATION = "ARBITRAGE_VIOLATION"
    SURFACE_NOT_FOUND = "SURFACE_NOT_FOUND"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"


class SurfaceEngineError(Exception):
    """Base structured exception with stable code, HTTP status hint, and safe details."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        http_status: int = 400,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details: Dict[str, Any] = details or {}

    def to_payload(self, correlation_id: Optional[str] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "error_code": self.code.value,
            "message": self.message,
            "details": self.details,
        }
        if correlation_id is not None:
            payload["correlation_id"] = correlation_id
        return payload


class InvalidInputError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.INVALID_INPUT, message, http_status=422, details=details)


class InvalidPriceError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.INVALID_PRICE, message, http_status=422, details=details)


class StaleInputError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.STALE_INPUT, message, http_status=422, details=details)


class MissingCapabilityError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.MISSING_CAPABILITY, message, http_status=501, details=details)


class PermissionDeniedError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.PERMISSION_DENIED, message, http_status=403, details=details)


class SourceUnavailableError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.SOURCE_UNAVAILABLE, message, http_status=503, details=details)


class ConfigurationError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.CONFIGURATION_ERROR, message, http_status=500, details=details)


class ExtrapolationRejectedError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(
            ErrorCode.EXTRAPOLATION_REJECTED, message, http_status=422, details=details
        )


class CalibrationFailedError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.CALIBRATION_FAILED, message, http_status=422, details=details)


class ArbitrageViolationError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.ARBITRAGE_VIOLATION, message, http_status=422, details=details)


class SurfaceNotFoundError(SurfaceEngineError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCode.SURFACE_NOT_FOUND, message, http_status=404, details=details)

"""Explicit domain error taxonomy and error codes."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    CAPABILITY_MISSING = "CAPABILITY_MISSING"
    STALE_INPUT = "STALE_INPUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    MISSING_RATE = "MISSING_RATE"
    SCHEDULE_NOT_FOUND = "SCHEDULE_NOT_FOUND"
    AMBIGUOUS_SCHEDULE = "AMBIGUOUS_SCHEDULE"
    LOT_SHORTFALL = "LOT_SHORTFALL"
    RECONCILIATION_ERROR = "RECONCILIATION_ERROR"


class EngineError(Exception):
    """Base structured error with machine-readable code and safe details."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        http_status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.code.value,
            "message": self.message,
            "details": self.details,
        }


class InvalidInputError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.INVALID_INPUT, message, http_status=422, details=details)


class CapabilityMissingError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.CAPABILITY_MISSING, message, http_status=501, details=details)


class StaleInputError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.STALE_INPUT, message, http_status=409, details=details)


class PermissionDeniedError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.PERMISSION_DENIED, message, http_status=403, details=details)


class SourceUnavailableError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.SOURCE_UNAVAILABLE, message, http_status=503, details=details)


class MissingRateError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.MISSING_RATE, message, http_status=422, details=details)


class ScheduleNotFoundError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.SCHEDULE_NOT_FOUND, message, http_status=404, details=details)


class AmbiguousScheduleError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.AMBIGUOUS_SCHEDULE, message, http_status=409, details=details)


class LotShortfallError(EngineError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.LOT_SHORTFALL, message, http_status=422, details=details)

"""Stable machine-readable error codes shared by the CLI, the API and stored job summaries."""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    INVALID_INPUT = "invalid_input"
    UNSUPPORTED_SCHEMA_VERSION = "unsupported_schema_version"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    STALE_INPUT = "stale_input"
    PERMISSION_DENIED = "permission_denied"
    SOURCE_NOT_ALLOWLISTED = "source_not_allowlisted"
    SOURCE_UNAVAILABLE = "source_unavailable"
    INTEGRITY_ERROR = "integrity_error"
    AMBIGUOUS_INSTRUMENT = "ambiguous_instrument"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    STORAGE_UNAVAILABLE = "storage_unavailable"


HTTP_STATUS = {
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.UNSUPPORTED_SCHEMA_VERSION: 400,
    ErrorCode.UNSUPPORTED_CAPABILITY: 501,
    ErrorCode.STALE_INPUT: 409,
    ErrorCode.PERMISSION_DENIED: 403,
    ErrorCode.SOURCE_NOT_ALLOWLISTED: 403,
    ErrorCode.SOURCE_UNAVAILABLE: 502,
    ErrorCode.INTEGRITY_ERROR: 409,
    ErrorCode.AMBIGUOUS_INSTRUMENT: 409,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.STORAGE_UNAVAILABLE: 503,
}


class ResearchError(Exception):
    """A handled failure with a stable code. `details` must never contain secrets."""

    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS[self.code]

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code.value, "message": self.message}
        if self.details:
            body["details"] = self.details
        return body


def require(condition: Any, code: ErrorCode, message: str, **details: Any) -> None:
    if not condition:
        raise ResearchError(code, message, details or None)

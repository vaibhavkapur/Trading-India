"""Error codes and the engine's single exception type.

The first block covers the boundary categories every project in this
portfolio must distinguish (invalid input, missing capability, stale input,
permissions, unavailable source). The remaining codes are position- and
metric-level diagnostics that explain why a number is flagged or unknown.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional


class ErrorCode(str, Enum):
    # Boundary categories
    INVALID_INPUT = "INVALID_INPUT"
    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    CAPABILITY_MISSING = "CAPABILITY_MISSING"
    STALE_INPUT = "STALE_INPUT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    CONFIG_INVALID = "CONFIG_INVALID"
    INTERNAL_INCONSISTENCY = "INTERNAL_INCONSISTENCY"

    # Account coverage
    ACCOUNT_PARTIAL = "ACCOUNT_PARTIAL"
    SNAPSHOT_STALE = "SNAPSHOT_STALE"

    # Position identity and quantity
    UNKNOWN_INSTRUMENT = "UNKNOWN_INSTRUMENT"
    UNSUPPORTED_INSTRUMENT = "UNSUPPORTED_INSTRUMENT"
    LOT_QUANTITY_MISMATCH = "LOT_QUANTITY_MISMATCH"
    MULTIPLIER_MISMATCH = "MULTIPLIER_MISMATCH"
    INSTRUMENT_EXPIRED = "INSTRUMENT_EXPIRED"

    # Valuation
    PRICE_MISSING = "PRICE_MISSING"
    PRICE_STALE = "PRICE_STALE"
    UNDERLYING_PRICE_MISSING = "UNDERLYING_PRICE_MISSING"
    UNDERLYING_PRICE_STALE = "UNDERLYING_PRICE_STALE"
    UNCERTAINTY_UNKNOWN = "UNCERTAINTY_UNKNOWN"
    GREEKS_UNAVAILABLE = "GREEKS_UNAVAILABLE"

    # Aggregation and metrics
    SECTOR_UNCLASSIFIED = "SECTOR_UNCLASSIFIED"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"


class RiskEngineError(Exception):
    """A failure that prevents a result from being produced at all.

    Problems confined to one account or one position do not raise; they are
    carried in the report as warnings so the rest of the aggregate survives
    and is labelled partial.
    """

    def __init__(
        self, code: ErrorCode, message: str, details: Optional[dict[str, Any]] = None
    ) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}

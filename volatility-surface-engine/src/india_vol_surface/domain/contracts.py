"""Versioned domain contracts for the Indian Volatility Surface Engine.

All monetary amounts, strikes, and tick sizes use exact Decimal values.
All persisted timestamps are UTC; Asia/Kolkata (IST) helpers are provided for
Indian market session and expiry presentation. Missing/unknown values are
preserved as None rather than coerced to zero.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "vse.india/v1"
IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def ensure_utc(ts: datetime) -> datetime:
    """Normalize an aware datetime to UTC; reject naive timestamps."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware (UTC or explicit offset).")
    return ts.astimezone(timezone.utc)


def format_ist(ts: datetime) -> str:
    """Format a UTC/aware timestamp in Asia/Kolkata (+05:30) for presentation."""
    return ensure_utc(ts).astimezone(IST).isoformat()


class OptionRight(str, Enum):
    CE = "CE"
    PE = "PE"

    @property
    def black76_type(self) -> str:
        return "call" if self == OptionRight.CE else "put"


class SmileModel(str, Enum):
    SVI = "svi"
    PCHIP = "pchip"


class ArbitrageKind(str, Enum):
    BUTTERFLY_DENSITY = "butterfly_density"
    BUTTERFLY_CALL_CONVEXITY = "butterfly_call_convexity"
    RAW_QUOTE_BUTTERFLY = "raw_quote_butterfly"
    RAW_QUOTE_MONOTONICITY = "raw_quote_monotonicity"
    CALENDAR_VARIANCE = "calendar_variance"
    RAW_QUOTE_CALENDAR = "raw_quote_calendar"
    PUT_CALL_PARITY = "put_call_parity"


class InstrumentContract(BaseModel):
    """Canonical Indian index option contract metadata (Instrument Master compatible)."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    instrument_id: str = Field(min_length=1)
    exchange: Literal["NSE", "BSE"] = "NSE"
    segment: Literal["NFO", "BFO"] = "NFO"
    underlying: str = Field(default="NSE:NIFTY", min_length=1)
    tradingsymbol: str = Field(min_length=1)
    expiry_date: date
    strike: Decimal = Field(gt=Decimal("0"))
    right: OptionRight
    exercise_style: Literal["european"] = "european"
    currency: Literal["INR"] = "INR"
    tick_size: Decimal = Field(default=Decimal("0.05"), gt=Decimal("0"))
    lot_size: int = Field(gt=0)
    effective_from: date
    effective_until: Optional[date] = None
    source: str = Field(default="fixture:instrument-master")


class OptionQuoteRecord(BaseModel):
    """Timestamped option quote with exact decimal prices and explicit provenance."""

    model_config = ConfigDict(frozen=True)

    quote_id: str = Field(min_length=1)
    instrument_id: str = Field(min_length=1)
    expiry_date: date
    strike: Decimal
    right: OptionRight
    bid: Optional[Decimal] = None
    ask: Optional[Decimal] = None
    last: Optional[Decimal] = None
    volume: Optional[int] = Field(default=None, ge=0)
    open_interest: Optional[int] = Field(default=None, ge=0)
    observation_time: datetime
    ingestion_time: datetime
    source: str = Field(default="fixture:market-data")
    currency: Literal["INR"] = "INR"
    price_unit: Literal["INR_per_unit"] = "INR_per_unit"

    @field_validator("observation_time", "ingestion_time")
    @classmethod
    def _validate_tz(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @property
    def mid(self) -> Optional[Decimal]:
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / Decimal("2")


class ExpiryCurveInput(BaseModel):
    """Per-expiry market inputs supplied alongside an option chain snapshot."""

    model_config = ConfigDict(frozen=True)

    expiry_date: date
    forward: Optional[Decimal] = Field(default=None, gt=Decimal("0"))
    risk_free_rate: Optional[Decimal] = None
    dividend_yield: Optional[Decimal] = None


class ChainSnapshot(BaseModel):
    """Versioned synthetic or read-only Indian index option chain snapshot."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    snapshot_id: str = Field(min_length=1)
    underlying: str = Field(default="NSE:NIFTY", min_length=1)
    exchange: Literal["NSE", "BSE"] = "NSE"
    source: str = Field(default="fixture:market-data")
    execution_mode: str = Field(default="fixture")
    effective_date: date
    as_of: datetime
    ingestion_time: datetime
    spot: Decimal = Field(gt=Decimal("0"))
    currency: Literal["INR"] = "INR"
    default_risk_free_rate: Decimal = Field(default=Decimal("0.0650"))
    default_dividend_yield: Decimal = Field(default=Decimal("0.0120"))
    expiries: List[ExpiryCurveInput] = Field(default_factory=list)
    quotes: List[OptionQuoteRecord] = Field(default_factory=list)

    @field_validator("as_of", "ingestion_time")
    @classmethod
    def _validate_tz(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_non_empty(self) -> ChainSnapshot:
        if not self.expiries:
            raise ValueError("ChainSnapshot must include at least one expiry entry.")
        if not self.quotes:
            raise ValueError("ChainSnapshot must include at least one option quote.")
        return self


class SurfaceInput(BaseModel):
    """Key plan contract: per-expiry normalized surface construction input."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    surface_input_id: str = Field(min_length=1)
    underlying: str = Field(default="NSE:NIFTY")
    expiry_date: date
    expiry_timestamp_utc: datetime
    expiry_timestamp_ist: str
    as_of: datetime
    as_of_ist: str
    effective_date: date
    time_to_expiry_years: float = Field(gt=0.0)
    day_count: Literal["ACT/365F"] = "ACT/365F"
    spot: Decimal = Field(gt=Decimal("0"))
    forward: Decimal = Field(gt=Decimal("0"))
    supplied_forward: Optional[Decimal] = None
    parity_estimated_forward: Optional[Decimal] = None
    forward_source: str
    parity_pairs_used: int = Field(ge=0)
    rate: Decimal
    dividend_yield: Optional[Decimal] = None
    discount_factor: float = Field(gt=0.0)
    source: str
    execution_mode: str
    currency: Literal["INR"] = "INR"

    @field_validator("as_of", "expiry_timestamp_utc")
    @classmethod
    def _validate_tz(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class QuoteRejectionRecord(BaseModel):
    """Explicit audit record for every filtered or rejected option quote."""

    model_config = ConfigDict(frozen=True)

    quote_id: str
    instrument_id: str
    expiry_date: date
    strike: Decimal
    right: OptionRight
    error_code: str
    reason: str
    detail: str


class IVPoint(BaseModel):
    """Key plan contract: solved implied-volatility point with pricing consistency metadata."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    quote_id: str
    instrument_id: str
    expiry_date: date
    time_to_expiry_years: float = Field(gt=0.0)
    strike: Decimal = Field(gt=Decimal("0"))
    right: OptionRight
    forward: Decimal = Field(gt=Decimal("0"))
    log_moneyness: float
    bid: Decimal
    ask: Decimal
    mid: Decimal
    bid_iv: Optional[float] = None
    ask_iv: Optional[float] = None
    implied_vol: float = Field(gt=0.0)
    total_variance: float = Field(gt=0.0)
    iv_spread: float = Field(ge=0.0)
    vega: float = Field(ge=0.0)
    weight: float = Field(gt=0.0)
    reprice_error_inr: float = Field(ge=0.0)
    is_otm_preferred: bool = True
    observation_time: datetime
    ingestion_time: datetime
    source: str

    @field_validator("observation_time", "ingestion_time")
    @classmethod
    def _validate_tz(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class SparseExpiryDiagnostic(BaseModel):
    """Sparse-data detection and uncertainty quantification for one expiry slice."""

    model_config = ConfigDict(frozen=True)

    expiry_date: date
    time_to_expiry_years: float
    quote_count: int
    min_recommended_quotes: int
    k_min: float
    k_max: float
    k_span: float
    max_k_gap: float
    has_left_wing: bool
    has_right_wing: bool
    is_sparse: bool
    sparse_reasons: List[str] = Field(default_factory=list)
    uncertainty_level: Literal["low", "medium", "high"]
    median_iv_spread: float
    bootstrap_iv_std_atm: Optional[float] = None
    bootstrap_iv_ci95_halfwidth_max: Optional[float] = None
    bootstrap_samples: int = 0


class SurfaceFit(BaseModel):
    """Key plan contract: per-expiry calibrated smile fit with parameters and quality metrics."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    fit_id: str
    expiry_date: date
    time_to_expiry_years: float = Field(gt=0.0)
    forward: Decimal = Field(gt=Decimal("0"))
    discount_factor: float = Field(gt=0.0)
    model: SmileModel
    params: Dict[str, Any]
    k_min: float
    k_max: float
    quote_count: int = Field(ge=1)
    weighted_rmse_iv: float = Field(ge=0.0)
    unweighted_rmse_iv: float = Field(ge=0.0)
    max_abs_err_iv: float = Field(ge=0.0)
    converged: bool
    nfev: int = Field(ge=0)
    is_sparse: bool
    uncertainty: SparseExpiryDiagnostic
    iv_points: List[IVPoint] = Field(default_factory=list)
    fallback_note: Optional[str] = None


class ArbitrageDiagnostic(BaseModel):
    """Key plan contract: explicit arbitrage violation diagnostic (reported, never hidden)."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    diagnostic_id: str
    stage: Literal["market_quotes", "fitted_surface"]
    kind: ArbitrageKind
    severity: Literal["warning", "violation"] = "violation"
    expiry_date: Optional[date] = None
    time_to_expiry_years: float
    strike: Optional[Decimal] = None
    log_moneyness: float
    magnitude: float
    threshold: float
    detail: str


class SurfaceQueryResponse(BaseModel):
    """Result of querying a fitted surface with mandatory extrapolation labelling."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    surface_id: str
    underlying: str
    expiry_years: float
    strike: Decimal
    forward: Decimal
    log_moneyness: float
    implied_vol: float
    total_variance: float
    model: str
    extrapolated: bool
    extrapolation_axes: List[Literal["maturity", "strike"]] = Field(default_factory=list)
    extrapolation_warning: Optional[str] = None
    uncertainty_halfwidth_iv: Optional[float] = None
    is_sparse_region: bool = False
    is_arbitrage_free: bool


class SurfaceBuildResult(BaseModel):
    """Complete reproducible surface output including fits, diagnostics, and provenance."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default=SCHEMA_VERSION)
    surface_id: str
    snapshot_id: str
    correlation_id: str
    underlying: str
    exchange: Literal["NSE", "BSE"]
    source: str
    execution_mode: str
    effective_date: date
    as_of: datetime
    as_of_ist: str
    ingestion_time: datetime
    spot: Decimal
    surface_inputs: List[SurfaceInput]
    fits: List[SurfaceFit]
    arbitrage_diagnostics: List[ArbitrageDiagnostic]
    sparse_diagnostics: List[SparseExpiryDiagnostic]
    rejections: List[QuoteRejectionRecord]
    rejection_counts: Dict[str, int]
    is_arbitrage_free: bool
    has_arbitrage_violations: bool
    has_sparse_expiries: bool
    total_input_quotes: int
    accepted_quotes: int
    rejected_quotes: int
    overall_weighted_rmse_iv: float
    min_butterfly_density: Optional[float] = None
    min_call_convexity: Optional[float] = None
    min_calendar_variance_diff: Optional[float] = None
    warnings: List[str] = Field(default_factory=list)
    assumptions: Dict[str, Any] = Field(default_factory=dict)
    runtime_metadata: Dict[str, Any] = Field(default_factory=dict)

"""Versioned domain contracts for the Indian Portfolio Intelligence Agent.

Monetary values are stored as exact ``Decimal`` in INR (quantized to paise ``0.01``
when derived). Missing values (such as unknown cost basis or missing quotes) stay
``None`` and are never coerced to zero. All persisted timestamps are UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from portfolio_intel.errors import ErrorCode

IST = ZoneInfo("Asia/Kolkata")
PAISE = Decimal("0.01")
PCT_Q = Decimal("0.0001")

SCHEMA_VERSIONS: dict[str, str] = {
    "holding_snapshot": "pia.holding_snapshot.v1",
    "position_snapshot": "pia.position_snapshot.v1",
    "cash_snapshot": "pia.cash_snapshot.v1",
    "account_snapshot": "pia.account_snapshot.v1",
    "instrument_master": "pia.instrument_master.v1",
    "quote_bundle": "pia.quote_bundle.v1",
    "valuation": "pia.valuation.v1",
    "exposure_breakdown": "pia.exposure_breakdown.v1",
    "explanation": "pia.explanation.v1",
    "portfolio_report": "pia.portfolio_report.v1",
}


def quantize_inr(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def quantize_pct(value: Decimal) -> Decimal:
    return value.quantize(PCT_Q, rounding=ROUND_HALF_UP)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Timestamps must be timezone-aware UTC.")
    return dt.astimezone(UTC)


def format_ist(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(IST).isoformat()


class StrictModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TradingMode(StrEnum):
    FIXTURE = "fixture"
    LIVE_READ_ONLY = "live_read_only"


class BrokerName(StrEnum):
    ZERODHA = "zerodha"
    GROWW = "groww"
    UPSTOX = "upstox"
    DHAN = "dhan"


class Venue(StrEnum):
    NSE = "NSE"
    BSE = "BSE"
    NFO = "NFO"
    BFO = "BFO"


class InstrumentType(StrEnum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    FUTURE = "FUTURE"
    OPTION = "OPTION"
    INDEX = "INDEX"


class OptionRight(StrEnum):
    CE = "CE"
    PE = "PE"


class QuantityUnit(StrEnum):
    SHARES = "SHARES"
    UNITS = "UNITS"
    LOTS = "LOTS"


class AssetBucket(StrEnum):
    EQUITY_FREE = "EQUITY_FREE"
    EQUITY_PLEDGED = "EQUITY_PLEDGED"
    CASH = "CASH"
    DERIVATIVES_NOTIONAL = "DERIVATIVES_NOTIONAL"


class ConfidenceLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNAVAILABLE = "UNAVAILABLE"


class CoverageStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    UNAVAILABLE = "UNAVAILABLE"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AccountRef(StrictModel):
    broker: BrokerName
    alias: str = Field(min_length=1, max_length=64)

    @property
    def key(self) -> str:
        return f"{self.broker.value}:{self.alias}"


class InstrumentRecord(StrictModel):
    instrument_id: str
    exchange: Venue
    segment: str
    instrument_type: InstrumentType
    symbol: str
    lot_size: int = Field(ge=1)
    isin: str | None = None
    sector: str = "Unclassified"
    asset_class: str = "Cash Equity"
    underlying_id: str | None = None
    expiry: date | None = None
    strike: Decimal | None = None
    right: OptionRight | None = None
    tick_size: Decimal = Decimal("0.05")
    aliases: tuple[str, ...] = ()


class QuoteRecord(StrictModel):
    instrument_id: str
    isin: str | None = None
    last_price_inr: Decimal | None = None
    bid_inr: Decimal | None = None
    ask_inr: Decimal | None = None
    as_of: datetime | None = None
    observed_at: datetime
    source: str

    @field_validator("as_of")
    @classmethod
    def _validate_as_of(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None

    @field_validator("observed_at")
    @classmethod
    def _validate_observed_at(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class HoldingSnapshot(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["holding_snapshot"]
    holding_id: str = Field(min_length=1)
    account: AccountRef
    raw_instrument_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    venue: Venue
    isin: str | None = None
    free_quantity: Decimal = Field(ge=Decimal("0"))
    pledged_quantity: Decimal = Field(ge=Decimal("0"))
    quantity_unit: QuantityUnit = QuantityUnit.SHARES
    average_cost_inr: Decimal | None = None
    source: str
    effective_date: date
    observed_at: datetime
    ingested_at: datetime
    execution_mode: TradingMode = TradingMode.FIXTURE

    @property
    def total_quantity(self) -> Decimal:
        return self.free_quantity + self.pledged_quantity

    @field_validator("average_cost_inr")
    @classmethod
    def _validate_cost(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value < Decimal("0"):
            raise ValueError("average_cost_inr cannot be negative")
        return value

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class PositionSnapshot(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["position_snapshot"]
    position_id: str = Field(min_length=1)
    account: AccountRef
    raw_instrument_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    venue: Venue
    instrument_type: InstrumentType
    quantity: Decimal
    quantity_unit: QuantityUnit
    lot_size: int = Field(ge=1)
    average_price_inr: Decimal | None = None
    underlying_symbol: str | None = None
    expiry: date | None = None
    strike: Decimal | None = None
    right: OptionRight | None = None
    source: str
    effective_date: date
    observed_at: datetime
    ingested_at: datetime
    execution_mode: TradingMode = TradingMode.FIXTURE

    @property
    def signed_units(self) -> Decimal:
        if self.quantity_unit is QuantityUnit.LOTS:
            return self.quantity * Decimal(self.lot_size)
        return self.quantity

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CashSnapshot(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["cash_snapshot"]
    cash_id: str = Field(min_length=1)
    account: AccountRef
    available_cash_inr: Decimal
    utilized_margin_inr: Decimal = Decimal("0")
    collateral_credit_inr: Decimal | None = None
    source: str
    effective_date: date
    observed_at: datetime
    ingested_at: datetime
    execution_mode: TradingMode = TradingMode.FIXTURE

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class AccountSnapshot(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["account_snapshot"]
    snapshot_id: str
    account: AccountRef
    available: bool
    status: str
    error_code: ErrorCode | None = None
    error_detail: str | None = None
    source: str
    effective_date: date
    as_of: datetime | None = None
    observed_at: datetime
    ingested_at: datetime
    execution_mode: TradingMode = TradingMode.FIXTURE
    holdings: tuple[HoldingSnapshot, ...] = ()
    positions: tuple[PositionSnapshot, ...] = ()
    cash: CashSnapshot | None = None

    @field_validator("as_of")
    @classmethod
    def _validate_as_of(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class Valuation(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["valuation"]
    valuation_id: str
    as_of: datetime | None
    confidence: ConfidenceLevel
    unit_price_inr: Decimal | None
    market_value_inr: Decimal | None
    free_market_value_inr: Decimal | None = None
    pledged_market_value_inr: Decimal | None = None
    price_basis: str | None = None
    age_seconds: int | None = None
    stale: bool = False
    source: str | None = None
    missing_reason: ErrorCode | None = None

    @field_validator("as_of")
    @classmethod
    def _validate_as_of(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class LineageEntry(StrictModel):
    holding_id: str
    account_key: str
    broker: BrokerName
    account_alias: str
    venue: Venue
    symbol: str
    raw_instrument_id: str
    free_quantity: Decimal
    pledged_quantity: Decimal
    total_quantity: Decimal
    average_cost_inr: Decimal | None
    source: str
    observed_at: datetime


class ConsolidatedHolding(StrictModel):
    consolidated_id: str
    isin: str
    primary_symbol: str
    sector: str
    asset_class: str
    free_quantity: Decimal
    pledged_quantity: Decimal
    total_quantity: Decimal
    known_cost_quantity: Decimal
    unknown_cost_quantity: Decimal
    weighted_average_cost_inr: Decimal | None
    total_cost_basis_inr: Decimal | None
    cost_basis_complete: bool
    valuation: Valuation
    unrealized_pnl_inr: Decimal | None
    unrealized_pnl_pct: Decimal | None
    weight_of_equity_pct: Decimal | None
    weight_of_net_worth_pct: Decimal | None
    venues: tuple[Venue, ...]
    accounts: tuple[str, ...]
    lineage: tuple[LineageEntry, ...]


class OverlapEntry(StrictModel):
    isin: str
    primary_symbol: str
    account_count: int
    accounts: tuple[str, ...]
    venues: tuple[Venue, ...]
    total_quantity: Decimal
    total_market_value_inr: Decimal | None
    per_account_quantities: dict[str, Decimal]
    per_account_weights_pct: dict[str, Decimal]


class ConsolidatedDerivativePosition(StrictModel):
    position_id: str
    account_key: str
    broker: BrokerName
    venue: Venue
    instrument_id: str
    symbol: str
    instrument_type: InstrumentType
    signed_units: Decimal
    lot_size: int
    average_price_inr: Decimal | None
    valuation: Valuation
    gross_notional_inr: Decimal | None
    signed_notional_inr: Decimal | None
    unrealized_pnl_inr: Decimal | None
    expiry: date | None = None
    strike: Decimal | None = None
    right: OptionRight | None = None


class BrokerCashSummary(StrictModel):
    account_key: str
    broker: BrokerName
    available_cash_inr: Decimal
    utilized_margin_inr: Decimal
    collateral_credit_inr: Decimal | None


class AccountCoverageSummary(StrictModel):
    account_key: str
    broker: BrokerName
    status: CoverageStatus
    error_code: ErrorCode | None = None
    detail: str
    snapshot_as_of: datetime | None = None
    snapshot_stale: bool = False
    holdings_count: int = 0
    deduplicated_holdings_count: int = 0
    positions_count: int = 0
    has_cash: bool = False


class AllocationSlice(StrictModel):
    key: str
    label: str
    market_value_inr: Decimal
    weight_pct: Decimal
    item_count: int


class ConcentrationMetrics(StrictModel):
    top_1_isin: str | None
    top_1_symbol: str | None
    top_1_weight_pct: Decimal | None
    top_3_weight_pct: Decimal | None
    top_5_weight_pct: Decimal | None
    hhi: Decimal | None
    effective_positions: Decimal | None
    single_stock_warning_isins: tuple[str, ...] = ()
    sector_warning_sectors: tuple[str, ...] = ()


class PnLSummary(StrictModel):
    known_cost_basis_inr: Decimal
    known_cost_market_value_inr: Decimal
    known_unrealized_pnl_inr: Decimal
    known_unrealized_pnl_pct: Decimal | None
    holdings_with_known_cost: int
    holdings_with_missing_cost: int
    holdings_with_partial_cost: int
    missing_cost_basis_isins: tuple[str, ...]
    pnl_value_coverage_pct: Decimal | None


class RiskSignal(StrictModel):
    signal_id: str
    category: str
    severity: Severity
    message: str
    metric_value: str | None = None
    threshold: str | None = None


class DataGap(StrictModel):
    gap_id: str
    code: ErrorCode
    severity: Severity
    scope: str
    description: str
    impact: str


class ExposureBreakdown(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["exposure_breakdown"]
    breakdown_id: str
    as_of: datetime
    as_of_ist: str
    coverage_status: CoverageStatus
    expected_accounts: int
    available_accounts: int
    unavailable_accounts: tuple[str, ...]
    account_coverage: tuple[AccountCoverageSummary, ...]
    # Strict separation of capital buckets (INR)
    total_free_equity_inr: Decimal
    total_pledged_equity_inr: Decimal
    total_equity_holdings_inr: Decimal
    total_available_cash_inr: Decimal
    total_utilized_margin_inr: Decimal
    total_cash_and_equity_inr: Decimal
    total_derivatives_gross_notional_inr: Decimal
    total_derivatives_net_notional_inr: Decimal
    pledged_ratio_of_equity_pct: Decimal | None
    # Consolidated tables
    holdings: tuple[ConsolidatedHolding, ...]
    holdings_overlap: tuple[OverlapEntry, ...]
    derivative_positions: tuple[ConsolidatedDerivativePosition, ...]
    cash_by_account: tuple[BrokerCashSummary, ...]
    # Analytics
    allocation_by_asset_bucket: tuple[AllocationSlice, ...]
    allocation_by_sector: tuple[AllocationSlice, ...]
    allocation_by_broker: tuple[AllocationSlice, ...]
    concentration: ConcentrationMetrics
    pnl_summary: PnLSummary
    risk_signals: tuple[RiskSignal, ...]
    data_gaps: tuple[DataGap, ...]
    polars_sector_summary: tuple[dict[str, Any], ...] = ()


class EvidenceFact(StrictModel):
    fact_id: str
    category: str
    label: str
    value: str
    unit: str
    source_scope: str


class ExplanationClaim(StrictModel):
    claim_id: str
    category: str
    statement: str
    evidence_fact_ids: tuple[str, ...]
    confidence: ConfidenceLevel


class Explanation(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["explanation"]
    explanation_id: str
    generated_at: datetime
    generated_at_ist: str
    provider: str
    coverage_status: CoverageStatus
    headline: str
    summary_paragraphs: tuple[str, ...]
    claims: tuple[ExplanationClaim, ...]
    evidence_facts: tuple[EvidenceFact, ...]
    data_gaps: tuple[DataGap, ...]
    grounded_verified: bool
    disclaimer: str


class ScenarioShock(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    default_equity_shock_pct: Decimal = Decimal("0")
    sector_shocks_pct: dict[str, Decimal] = Field(default_factory=dict)
    isin_shocks_pct: dict[str, Decimal] = Field(default_factory=dict)


class ScenarioHoldingImpact(StrictModel):
    isin: str
    symbol: str
    sector: str
    applied_shock_pct: Decimal
    base_value_inr: Decimal | None
    shocked_value_inr: Decimal | None
    pnl_impact_inr: Decimal | None


class ScenarioResult(StrictModel):
    scenario_name: str
    base_equity_value_inr: Decimal
    shocked_equity_value_inr: Decimal
    total_equity_impact_inr: Decimal
    total_equity_impact_pct: Decimal | None
    unvalued_isins_excluded: tuple[str, ...]
    impacts: tuple[ScenarioHoldingImpact, ...]
    note: str


class PortfolioReport(StrictModel):
    schema_version: str = SCHEMA_VERSIONS["portfolio_report"]
    report_id: str
    correlation_id: str
    scenario: str
    execution_mode: TradingMode
    generated_at: datetime
    generated_at_ist: str
    exposure: ExposureBreakdown
    explanation: Explanation
    observability: dict[str, Any] = Field(default_factory=dict)

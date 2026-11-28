"""Versioned domain contracts using exact Decimal arithmetic and UTC/IST discipline."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import (
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Decimal,
)
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from tax_cost_engine import SCHEMA_VERSION

ROUNDING_MODE_MAP: dict[str, str] = {
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_CEILING": ROUND_CEILING,
    "ROUND_FLOOR": ROUND_FLOOR,
    "ROUND_DOWN": ROUND_DOWN,
}

NOT_TAX_ADVICE_NOTICE = (
    "Outputs represent deterministic fee calculations and tax-reporting inputs derived from "
    "effective-dated fixtures. They are NOT tax advice or a statutory tax filing. Confirm "
    "applicable slabs, exemptions, surcharges, cess, turnover rules, and audit obligations "
    "with a qualified Chartered Accountant (CA)."
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def _reject_float(value: Any) -> Any:
    if isinstance(value, float):
        raise ValueError("Float inputs are rejected for monetary/rate fields; pass Decimal or str.")
    return value


class ExecutionMode(StrEnum):
    FIXTURE = "fixture"
    PAPER = "paper"
    SANDBOX = "sandbox"
    LIVE_READ_ONLY = "live_read_only"


class Exchange(StrEnum):
    NSE = "NSE"
    BSE = "BSE"


class Segment(StrEnum):
    EQ_DELIVERY = "EQ_DELIVERY"
    EQ_INTRADAY = "EQ_INTRADAY"
    FNO_FUT = "FNO_FUT"
    FNO_OPT = "FNO_OPT"


class Product(StrEnum):
    CNC = "CNC"
    MIS = "MIS"
    NRML = "NRML"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class BrokerageModel(StrEnum):
    ZERO = "ZERO"
    FLAT = "FLAT"
    PERCENT = "PERCENT"
    MIN_PERCENT_OR_FLAT = "MIN_PERCENT_OR_FLAT"
    CLAMPED_PERCENT = "CLAMPED_PERCENT"


class LotMethod(StrEnum):
    FIFO = "FIFO"
    LIFO = "LIFO"
    WEIGHTED_AVERAGE = "WEIGHTED_AVERAGE"


class TaxBucket(StrEnum):
    LTCG_EQUITY_CANDIDATE = "LTCG_EQUITY_CANDIDATE"
    STCG_EQUITY_CANDIDATE = "STCG_EQUITY_CANDIDATE"
    SPECULATIVE_BUSINESS_INCOME_CANDIDATE = "SPECULATIVE_BUSINESS_INCOME_CANDIDATE"
    NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE = "NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE"
    UNCLASSIFIED_REVIEW_REQUIRED = "UNCLASSIFIED_REVIEW_REQUIRED"


class ReconciliationStatus(StrEnum):
    MATCHED = "MATCHED"
    WITHIN_TOLERANCE = "WITHIN_TOLERANCE"
    DISCREPANCY = "DISCREPANCY"
    MISSING_IN_ENGINE = "MISSING_IN_ENGINE"
    MISSING_IN_CONTRACT_NOTE = "MISSING_IN_CONTRACT_NOTE"
    BLOCKED_MISSING_RATE = "BLOCKED_MISSING_RATE"


class ExactModel(BaseModel):
    """Base contract model enforcing strict fields and string Decimal serialization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize_decimals(self, value: Any) -> Any:
        if isinstance(value, Decimal):
            return format(value, "f")
        return value


class SourceRegisterEntry(ExactModel):
    source_id: str
    category: str
    provider: str
    title: str
    url: str
    effective_from: date
    effective_to: date | None = None
    verified_on: date
    verification_method: str
    verification_status: str
    notes: str = ""


class SourceRegister(ExactModel):
    schema_version: str = SCHEMA_VERSION
    register_id: str
    mode: ExecutionMode = ExecutionMode.FIXTURE
    generated_at_utc: datetime
    disclaimer: str
    entries: list[SourceRegisterEntry]


class RoundingRule(ExactModel):
    precision: int = Field(default=2, ge=0, le=6)
    mode: str = "ROUND_HALF_UP"

    @field_validator("mode")
    @classmethod
    def _validate_mode(cls, v: str) -> str:
        if v not in ROUNDING_MODE_MAP:
            raise ValueError(f"Unsupported rounding mode: {v}")
        return v

    def quantize(self, value: Decimal) -> Decimal:
        quantum = Decimal("1") if self.precision == 0 else Decimal(f"1e-{self.precision}")
        rounded = value.quantize(quantum, rounding=ROUNDING_MODE_MAP[self.mode])
        if self.precision == 0:
            return rounded.quantize(Decimal("0.01"))
        return rounded


class BrokerageRule(ExactModel):
    model: BrokerageModel
    rate: Decimal | None = None
    flat: Decimal | None = None
    min_fee: Decimal | None = None
    max_fee: Decimal | None = None

    @field_validator("rate", "flat", "min_fee", "max_fee", mode="before")
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)


class GSTConfig(ExactModel):
    rate: Decimal | None = Decimal("0.18")
    base_components: list[str] = Field(
        default_factory=lambda: ["brokerage", "exchange_txn", "ipft", "sebi_fee", "dp_charges"]
    )
    rounding: RoundingRule = Field(default_factory=RoundingRule)

    @field_validator("rate", mode="before")
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)


class FeeSchedule(ExactModel):
    """Effective-dated tariff and statutory rate schedule.

    Missing/unknown rates MUST remain None and are never coerced to zero.
    """

    schema_version: str = SCHEMA_VERSION
    schedule_id: str
    broker: str
    exchange: Exchange
    segment: Segment
    product: Product
    side: Side
    effective_date: date
    effective_to: date | None = None
    source: str
    source_refs: list[str] = Field(default_factory=list)
    brokerage_rule: BrokerageRule | None = None
    stt_rate: Decimal | None = None
    exchange_txn_rate: Decimal | None = None
    ipft_rate: Decimal | None = None
    sebi_fee_rate: Decimal | None = None
    stamp_duty_rate: Decimal | None = None
    dp_charge_flat: Decimal | None = None
    gst_config: GSTConfig = Field(default_factory=GSTConfig)
    rounding_rules: dict[str, RoundingRule] = Field(default_factory=dict)
    notes: str = ""

    @field_validator(
        "stt_rate",
        "exchange_txn_rate",
        "ipft_rate",
        "sebi_fee_rate",
        "stamp_duty_rate",
        "dp_charge_flat",
        mode="before",
    )
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)

    def applies_on(self, trade_date_ist: date) -> bool:
        if trade_date_ist < self.effective_date:
            return False
        return not (self.effective_to is not None and trade_date_ist > self.effective_to)


class InstrumentRef(ExactModel):
    schema_version: str = SCHEMA_VERSION
    instrument_id: str
    symbol: str
    exchange: Exchange
    segment: Segment
    instrument_type: str
    isin: str | None = None
    tick_size: Decimal
    lot_size: int = Field(ge=1)
    expiry_date: date | None = None
    strike: Decimal | None = None
    broker_tokens: dict[str, str] = Field(default_factory=dict)

    @field_validator("tick_size", "strike", mode="before")
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)


class TradeExecution(ExactModel):
    schema_version: str = SCHEMA_VERSION
    trade_id: str
    order_id: str
    account_ref: str
    broker: str
    exchange: Exchange
    segment: Segment
    product: Product
    side: Side
    instrument_id: str
    symbol: str
    quantity: Decimal = Field(gt=Decimal("0"))
    price: Decimal = Field(gt=Decimal("0"))
    trade_date_ist: date
    executed_at_utc: datetime
    ingested_at_utc: datetime = Field(default_factory=utc_now)
    execution_mode: ExecutionMode = ExecutionMode.FIXTURE
    is_option_exercised: bool = False
    intrinsic_value_per_unit: Decimal | None = None
    source: str = "synthetic_fixture"

    @field_validator("quantity", "price", "intrinsic_value_per_unit", mode="before")
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)

    @property
    def turnover(self) -> Decimal:
        return (self.quantity * self.price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class ChargeLineItem(ExactModel):
    component: str
    amount: Decimal | None
    rate_applied: Decimal | None = None
    taxable_base: Decimal | None = None
    rounding_rule: RoundingRule | None = None
    status: str = "COMPUTED"  # COMPUTED | MISSING_RATE | NOT_APPLICABLE
    notes: str = ""


class ChargeBreakdown(ExactModel):
    schema_version: str = SCHEMA_VERSION
    breakdown_id: str
    trade_id: str
    order_id: str
    schedule_id: str
    schedule_effective_date: date
    schedule_source: str
    execution_mode: ExecutionMode = ExecutionMode.FIXTURE
    currency: str = "INR"
    trade_date_ist: date
    observed_at_utc: datetime
    ingested_at_utc: datetime
    turnover: Decimal
    brokerage: Decimal | None
    stt: Decimal | None
    exchange_txn: Decimal | None
    ipft: Decimal | None
    sebi_fee: Decimal | None
    stamp_duty: Decimal | None
    dp_charges: Decimal | None
    gst: Decimal | None
    gst_base: Decimal | None
    gst_base_components: list[str]
    total_charges: Decimal | None
    authoritative: bool
    missing_components: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    lines: list[ChargeLineItem] = Field(default_factory=list)


class Lot(ExactModel):
    schema_version: str = SCHEMA_VERSION
    lot_id: str
    trade_id: str
    account_ref: str
    broker: str
    exchange: Exchange
    segment: Segment
    product: Product
    instrument_id: str
    symbol: str
    acquired_date_ist: date
    acquired_at_utc: datetime
    original_quantity: Decimal
    remaining_quantity: Decimal
    unit_price: Decimal
    total_buy_charges: Decimal
    buy_stt: Decimal
    buy_allowable_charges: Decimal
    currency: str = "INR"


class LotConsumption(ExactModel):
    lot_id: str
    open_trade_id: str
    acquired_date_ist: date
    matched_quantity: Decimal
    cost_basis: Decimal
    allocated_buy_charges: Decimal
    allocated_buy_stt: Decimal
    allocated_buy_allowable_charges: Decimal
    holding_days: int


class TaxClassificationCandidate(ExactModel):
    """Explicit tax-reporting classification input (not tax advice)."""

    schema_version: str = SCHEMA_VERSION
    bucket: TaxBucket
    indian_tax_section_hint: str
    holding_days: int
    is_tax_reporting_input: bool = True
    is_authoritative_tax_advice: bool = False
    requires_professional_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    rationale: str


class RealizedPnL(ExactModel):
    schema_version: str = SCHEMA_VERSION
    realized_id: str
    close_trade_id: str
    account_ref: str
    broker: str
    exchange: Exchange
    segment: Segment
    product: Product
    instrument_id: str
    symbol: str
    lot_method: LotMethod
    close_date_ist: date
    closed_quantity: Decimal
    gross_proceeds: Decimal
    cost_basis: Decimal
    gross_pnl: Decimal
    allocated_buy_charges: Decimal
    sell_charges: Decimal
    total_charges: Decimal
    stt_paid: Decimal
    allowable_transfer_and_acquisition_charges: Decimal
    net_pnl_after_all_charges: Decimal
    tax_input_net_gain_excluding_stt: Decimal
    holding_days_min: int
    holding_days_max: int
    consumptions: list[LotConsumption]
    tax_classification: TaxClassificationCandidate
    currency: str = "INR"
    authoritative: bool = True


class ContractNoteLine(ExactModel):
    trade_id: str
    order_id: str
    brokerage: Decimal | None = None
    stt: Decimal | None = None
    exchange_txn: Decimal | None = None
    ipft: Decimal | None = None
    sebi_fee: Decimal | None = None
    stamp_duty: Decimal | None = None
    dp_charges: Decimal | None = None
    gst: Decimal | None = None
    total_charges: Decimal | None = None
    notes: str = ""

    @field_validator(
        "brokerage",
        "stt",
        "exchange_txn",
        "ipft",
        "sebi_fee",
        "stamp_duty",
        "dp_charges",
        "gst",
        "total_charges",
        mode="before",
    )
    @classmethod
    def _no_float(cls, v: Any) -> Any:
        return _reject_float(v)


class ContractNote(ExactModel):
    schema_version: str = SCHEMA_VERSION
    contract_note_id: str
    broker: str
    trade_date_ist: date
    account_ref: str
    redacted: bool = True
    source_format: str = "synthetic_json_v1"
    lines: list[ContractNoteLine]


class ComponentVariance(ExactModel):
    component: str
    engine_amount: Decimal | None
    contract_note_amount: Decimal | None
    difference: Decimal | None
    within_tolerance: bool


class ReconciliationDiff(ExactModel):
    trade_id: str
    contract_note_id: str | None = None
    status: ReconciliationStatus
    engine_total: Decimal | None
    contract_note_total: Decimal | None
    total_difference: Decimal | None
    component_variances: list[ComponentVariance] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ReconciliationReport(ExactModel):
    schema_version: str = SCHEMA_VERSION
    reconciliation_id: str
    generated_at_utc: datetime = Field(default_factory=utc_now)
    tolerance_inr: Decimal
    stt_tolerance_inr: Decimal
    total_lines_compared: int
    matched_count: int
    within_tolerance_count: int
    discrepancy_count: int
    missing_count: int
    blocked_count: int
    diffs: list[ReconciliationDiff]


class TaxInputBucketSummary(ExactModel):
    bucket: TaxBucket
    indian_tax_section_hint: str
    trade_count: int
    gross_turnover: Decimal
    gross_pnl: Decimal
    total_charges: Decimal
    stt_paid: Decimal
    net_pnl_after_all_charges: Decimal
    tax_input_net_gain_excluding_stt: Decimal
    requires_professional_review: bool
    review_reasons: list[str] = Field(default_factory=list)


class IllustrativeLiabilityEstimate(ExactModel):
    """Clearly separated non-authoritative illustrative tax estimate."""

    bucket: TaxBucket
    is_illustrative_estimate: bool = True
    authoritative_tax_liability: bool = False
    taxable_base_input: Decimal
    assumed_statutory_rate: Decimal | None
    assumed_exemption_applied: Decimal | None = None
    estimated_base_tax_inr: Decimal | None
    rate_basis_note: str
    caveat: str


class FYSummaryReport(ExactModel):
    schema_version: str = SCHEMA_VERSION
    report_id: str
    financial_year: str
    fy_start_ist: date
    fy_end_ist: date
    generated_at_utc: datetime = Field(default_factory=utc_now)
    execution_mode: ExecutionMode = ExecutionMode.FIXTURE
    lot_method: LotMethod = LotMethod.FIFO
    currency: str = "INR"
    not_tax_advice_notice: str = NOT_TAX_ADVICE_NOTICE
    trade_count: int
    realized_event_count: int
    open_lot_count: int
    total_turnover: Decimal
    charges_summary: dict[str, Decimal]
    tax_reporting_inputs: list[TaxInputBucketSummary]
    illustrative_liability_estimates: list[IllustrativeLiabilityEstimate]
    reconciliation_summary: dict[str, Any] | None = None
    professional_review_flags: list[str]
    assumptions: list[str]
    source_register_ids: list[str]
    authoritative_charges_only: bool

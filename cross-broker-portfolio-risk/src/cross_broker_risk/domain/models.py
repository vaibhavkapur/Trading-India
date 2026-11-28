"""Domain contracts.

Conventions used throughout:

* ``qty`` is signed and counted in shares for cash equities and in *lots* for
  derivatives. ``multiplier`` is the number of underlying units per one
  ``qty`` (1 for cash, the contract lot size for derivatives). Therefore
  ``units = qty * multiplier`` and every notional is ``units * price``.
* Money is INR as ``Decimal`` quantised to paise. ``None`` means unknown or
  not applicable; it is never replaced by zero.
* Timestamps are timezone-aware UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional

from cross_broker_risk.errors import ErrorCode


class TradingMode(str, Enum):
    FIXTURE = "fixture"
    PAPER = "paper"
    SANDBOX = "sandbox"
    LIVE_READ_ONLY = "live_read_only"


class InstrumentType(str, Enum):
    EQUITY = "EQUITY"
    INDEX = "INDEX"
    FUTURE = "FUTURE"
    OPTION = "OPTION"


class OptionRight(str, Enum):
    CALL = "CE"
    PUT = "PE"


class PositionKind(str, Enum):
    HOLDING = "HOLDING"
    PLEDGED_COLLATERAL = "PLEDGED_COLLATERAL"
    CASH_POSITION = "CASH_POSITION"
    FUTURE = "FUTURE"
    OPTION = "OPTION"


class QuantityUnit(str, Enum):
    UNITS = "UNITS"
    LOTS = "LOTS"


class Section(str, Enum):
    HOLDINGS = "holdings"
    POSITIONS = "positions"


class PriceStatus(str, Enum):
    FRESH = "FRESH"
    STALE = "STALE"
    MISSING = "MISSING"


class CoverageStatus(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    MISSING = "MISSING"


class LimitStatus(str, Enum):
    OK = "OK"
    BREACH = "BREACH"
    INDETERMINATE = "INDETERMINATE"


class HistoricalStatus(str, Enum):
    COMPUTED = "COMPUTED"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_REQUESTED = "NOT_REQUESTED"


# --------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Instrument:
    instrument_id: str
    exchange: str
    segment: str
    instrument_type: InstrumentType
    symbol: str
    lot_size: int
    isin: Optional[str] = None
    underlying_id: Optional[str] = None
    expiry: Optional[date] = None
    strike: Optional[Decimal] = None
    right: Optional[OptionRight] = None

    @property
    def is_derivative(self) -> bool:
        return self.instrument_type in (InstrumentType.FUTURE, InstrumentType.OPTION)

    @property
    def economic_key(self) -> str:
        """Key under which positions are economically equivalent.

        The same ISIN listed on NSE and BSE is one fungible share, so cash
        equities key on ISIN. A derivative is equivalent only to the very same
        contract (exchange, underlying, expiry, strike, right), which is what
        its canonical instrument id encodes.
        """
        if self.instrument_type is InstrumentType.EQUITY:
            return f"EQ:{self.isin}"
        if self.instrument_type is InstrumentType.INDEX:
            return f"IDX:{self.symbol}"
        return self.instrument_id


@dataclass(frozen=True)
class AccountRef:
    """A brokerage account, identified by a user-chosen alias.

    The alias is not the broker's client id; adapters must never pass real
    account identifiers into the engine.
    """

    broker: str
    alias: str

    @property
    def key(self) -> str:
        return f"{self.broker}:{self.alias}"


# --------------------------------------------------------------------------
# Broker snapshots (normalised input)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class HoldingLine:
    instrument_id: str
    free_quantity: int
    pledged_quantity: int


@dataclass(frozen=True)
class NetPositionLine:
    instrument_id: str
    quantity: int
    quantity_unit: QuantityUnit
    reported_lot_size: Optional[int] = None


@dataclass(frozen=True)
class BrokerSnapshot:
    snapshot_id: str
    account: AccountRef
    source: str
    mode: TradingMode
    as_of: datetime
    ingested_at: datetime
    available: bool
    error_code: Optional[ErrorCode]
    scope: frozenset[Section]
    partial: bool
    holdings: tuple[HoldingLine, ...]
    positions: tuple[NetPositionLine, ...]


@dataclass(frozen=True)
class SourceFailure:
    code: ErrorCode
    message: str


@dataclass(frozen=True)
class AccountInput:
    """What the provider obtained for one expected account."""

    account: AccountRef
    snapshot: Optional[BrokerSnapshot] = None
    failure: Optional[SourceFailure] = None


# --------------------------------------------------------------------------
# Positions
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Position:
    account: AccountRef
    instrument: Instrument
    underlying: Instrument
    kind: PositionKind
    qty: Decimal
    multiplier: Decimal
    source: str
    as_of: datetime

    @property
    def position_id(self) -> str:
        return f"{self.account.key}/{self.kind.value}/{self.instrument.instrument_id}"

    @property
    def units(self) -> Decimal:
        return self.qty * self.multiplier


@dataclass(frozen=True)
class RejectedPosition:
    """A snapshot line that could not be turned into a Position."""

    account: AccountRef
    section: Section
    instrument_id: str
    reported_quantity: str
    code: ErrorCode
    detail: str


@dataclass(frozen=True)
class AccountCoverage:
    account: AccountRef
    status: CoverageStatus
    reasons: tuple[ErrorCode, ...]
    detail: str
    sections_included: tuple[Section, ...]
    snapshot_as_of: Optional[datetime]
    snapshot_age_seconds: Optional[int]
    snapshot_stale: bool
    position_count: int
    rejected_count: int


# --------------------------------------------------------------------------
# Valuation
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    instrument_id: str
    last: Optional[Decimal]
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    exchange_ts: Optional[datetime]
    receive_ts: datetime
    source: str


@dataclass(frozen=True)
class PriceMark:
    instrument_id: str
    status: PriceStatus
    price: Optional[Decimal] = None
    basis: Optional[str] = None  # LAST | MID
    timestamp_basis: Optional[str] = None  # EXCHANGE | RECEIVE
    age_seconds: Optional[int] = None
    unit_uncertainty: Optional[Decimal] = None
    source: Optional[str] = None
    detail: Optional[str] = None


@dataclass(frozen=True)
class Valuation:
    position: Position
    mark: PriceMark
    underlying_mark: Optional[PriceMark]
    notional: Optional[Decimal]
    market_value: Optional[Decimal]
    delta: Optional[Decimal]
    delta_exposure: Optional[Decimal]
    implied_vol: Optional[Decimal]
    time_to_expiry_years: Optional[Decimal]
    value_uncertainty: Optional[Decimal]
    exclusion_reasons: tuple[ErrorCode, ...]
    flags: tuple[ErrorCode, ...]

    @property
    def valued(self) -> bool:
        return not self.exclusion_reasons

    @property
    def stale(self) -> bool:
        return ErrorCode.PRICE_STALE in self.flags or ErrorCode.UNDERLYING_PRICE_STALE in self.flags


# --------------------------------------------------------------------------
# Exposure
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Bucket:
    """Signed long/short amounts for one key. ``short`` is zero or negative."""

    key: str
    long: Decimal
    short: Decimal
    position_count: int

    @property
    def gross(self) -> Decimal:
        return self.long - self.short

    @property
    def net(self) -> Decimal:
        return self.long + self.short


@dataclass(frozen=True)
class ContractGroup:
    """Positions that are economically equivalent and therefore net."""

    key: str
    instrument_type: InstrumentType
    net_units: Decimal
    notional: Bucket
    accounts: tuple[str, ...]

    @property
    def fully_offset(self) -> bool:
        return self.net_units == 0 and self.notional.gross > 0


@dataclass(frozen=True)
class UnderlyingExposure:
    key: str
    sector: str
    delta_exposure: Bucket
    share_of_netted_delta: Optional[Decimal]


@dataclass(frozen=True)
class SectorExposure:
    sector: str
    delta_exposure: Bucket
    abs_net_by_underlying: Decimal
    share_of_netted_delta: Optional[Decimal]


@dataclass(frozen=True)
class RiskExposure:
    gross_notional: Decimal
    net_notional: Decimal
    gross_notional_after_contract_netting: Decimal
    gross_delta_exposure: Decimal
    net_delta_exposure: Decimal
    netted_delta_by_underlying: Decimal
    pledged_collateral_value: Decimal
    valuation_uncertainty_known: Decimal
    valuation_uncertainty_unknown_positions: int
    contract_groups: tuple[ContractGroup, ...]
    by_underlying: tuple[UnderlyingExposure, ...]
    by_sector: tuple[SectorExposure, ...]
    by_kind: tuple[Bucket, ...]
    by_account: tuple[Bucket, ...]
    valued_positions: int
    excluded_positions: int
    unclassified_underlyings: tuple[str, ...]


# --------------------------------------------------------------------------
# Stress
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class StressScenario:
    """A deterministic, instantaneous shock.

    Spot shocks are relative (-0.10 is -10%). Precedence is underlying,
    then sector, then default. ``iv_shift`` is an absolute shift in implied
    volatility (0.05 is +5 vol points) applied to options.
    """

    scenario_id: str
    version: str
    name: str
    default_spot_shock: Decimal
    sector_spot_shocks: dict[str, Decimal]
    underlying_spot_shocks: dict[str, Decimal]
    iv_shift: Decimal

    def spot_shock_for(self, underlying_key: str, sector: str) -> Decimal:
        if underlying_key in self.underlying_spot_shocks:
            return self.underlying_spot_shocks[underlying_key]
        if sector in self.sector_spot_shocks:
            return self.sector_spot_shocks[sector]
        return self.default_spot_shock


@dataclass(frozen=True)
class StressResult:
    scenario_id: str
    version: str
    name: str
    total_pnl: Decimal
    linear_pnl: Decimal
    option_pnl: Decimal
    by_underlying: dict[str, Decimal]
    by_account: dict[str, Decimal]
    position_pnl: dict[str, Decimal]
    positions_included: int
    positions_excluded: int

    @property
    def complete(self) -> bool:
        return self.positions_excluded == 0


# --------------------------------------------------------------------------
# Limits
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LimitCheck:
    limit_id: str
    metric: str
    scope: str
    observed: Optional[Decimal]
    threshold: Decimal
    status: LimitStatus
    evaluated_on_partial_data: bool


@dataclass(frozen=True)
class LimitBreach:
    limit_id: str
    metric: str
    scope: str
    observed: Decimal
    threshold: Decimal
    excess: Decimal
    evaluated_on_partial_data: bool


# --------------------------------------------------------------------------
# Historical risk and warnings
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TailMetric:
    confidence: Decimal
    tail_observations: int
    var: Decimal
    expected_shortfall: Decimal


@dataclass(frozen=True)
class HistoricalRisk:
    status: HistoricalStatus
    reason: Optional[ErrorCode] = None
    detail: Optional[str] = None
    method: Optional[str] = None
    observations: Optional[int] = None
    window_start: Optional[date] = None
    window_end: Optional[date] = None
    dates_dropped_in_alignment: Optional[int] = None
    daily_volatility: Optional[Decimal] = None
    annualised_volatility: Optional[Decimal] = None
    tail_metrics: tuple[TailMetric, ...] = ()
    underlyings: tuple[str, ...] = ()
    based_on_partial_data: bool = False


@dataclass(frozen=True)
class ReportWarning:
    code: ErrorCode
    scope: str
    message: str
    affects_completeness: bool

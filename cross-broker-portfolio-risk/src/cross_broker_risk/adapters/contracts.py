"""Versioned wire contracts, validated at the ingestion boundary.

These are the fixture contracts that stand in for the prerequisite projects
(multi-broker MCP gateway, instrument master, market data aggregator) until
those exist. Every document carries an explicit ``schema_version``. Unknown
fields are rejected, numbers that represent money or prices must be decimal
strings (never JSON floats), and timestamps must carry a timezone.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional, TypeVar

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from cross_broker_risk.domain import models as dm
from cross_broker_risk.errors import ErrorCode, RiskEngineError

BROKER_SNAPSHOT_V1 = "cbpr.broker_snapshot.v1"
INSTRUMENT_MASTER_V1 = "cbpr.instrument_master.v1"
QUOTE_SET_V1 = "cbpr.quote_set.v1"
SECTOR_MAP_V1 = "cbpr.sector_map.v1"
SCENARIO_MANIFEST_V1 = "cbpr.scenario_manifest.v1"
STRESS_LIBRARY_V1 = "cbpr.stress_library.v1"
RISK_CONFIG_V1 = "cbpr.risk_config.v1"

_DECIMAL_RE = re.compile(r"-?\d+(\.\d+)?")


def _parse_decimal(value: Any) -> Any:
    if isinstance(value, (bool, float)):
        raise ValueError("decimal values must be JSON strings or integers, not floats")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        if not _DECIMAL_RE.fullmatch(value):
            raise ValueError("not a plain decimal string")
        return Decimal(value)
    return value


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


DecimalStr = Annotated[Decimal, BeforeValidator(_parse_decimal)]
PositiveDecimal = Annotated[Decimal, BeforeValidator(_parse_decimal), Field(gt=0)]
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
InstrumentId = Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9:._-]{2,63}$")]
BrokerName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]
AccountAlias = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{2,31}$")]
Label = Annotated[str, Field(min_length=1, max_length=120)]


class _Doc(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# --------------------------------------------------------------------------
# Broker snapshot (stand-in for the multi-broker MCP gateway's BrokerResult)
# --------------------------------------------------------------------------


class HoldingV1(_Doc):
    """Settled holdings. Free and pledged quantities are disjoint."""

    instrument_id: InstrumentId
    free_quantity: int = Field(ge=0)
    pledged_quantity: int = Field(ge=0)


class NetPositionV1(_Doc):
    """One net open position. ``quantity_unit`` is mandatory because brokers
    differ on whether derivative quantities are units or lots."""

    instrument_id: InstrumentId
    quantity: int
    quantity_unit: dm.QuantityUnit
    reported_lot_size: Optional[int] = Field(default=None, ge=1)


class BrokerSnapshotV1(_Doc):
    schema_version: Literal["cbpr.broker_snapshot.v1"]
    snapshot_id: Label
    broker: BrokerName
    account_alias: AccountAlias
    mode: dm.TradingMode
    source: Label
    as_of: UtcDatetime
    ingested_at: UtcDatetime
    status: Literal["OK", "UNAVAILABLE"]
    error_code: Optional[ErrorCode] = None
    scope: list[dm.Section]
    partial: bool
    holdings: list[HoldingV1]
    positions: list[NetPositionV1]

    @model_validator(mode="after")
    def _consistent(self) -> BrokerSnapshotV1:
        if self.ingested_at < self.as_of:
            raise ValueError("ingested_at is earlier than as_of")
        if len(set(self.scope)) != len(self.scope):
            raise ValueError("scope lists a section more than once")
        if self.status == "UNAVAILABLE":
            if self.error_code is None:
                raise ValueError("an unavailable snapshot must carry an error_code")
            if self.holdings or self.positions or self.scope:
                raise ValueError("an unavailable snapshot must not carry data")
        elif self.error_code is not None:
            raise ValueError("error_code is only valid when status is UNAVAILABLE")
        if self.holdings and dm.Section.HOLDINGS not in self.scope:
            raise ValueError("holdings supplied but 'holdings' is not in scope")
        if self.positions and dm.Section.POSITIONS not in self.scope:
            raise ValueError("positions supplied but 'positions' is not in scope")
        for name, lines in (("holdings", self.holdings), ("positions", self.positions)):
            ids = [line.instrument_id for line in lines]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name} must contain one net line per instrument")
        return self

    def to_domain(self) -> dm.BrokerSnapshot:
        return dm.BrokerSnapshot(
            snapshot_id=self.snapshot_id,
            account=dm.AccountRef(self.broker, self.account_alias),
            source=self.source,
            mode=self.mode,
            as_of=self.as_of,
            ingested_at=self.ingested_at,
            available=self.status == "OK",
            error_code=self.error_code,
            scope=frozenset(self.scope),
            partial=self.partial,
            holdings=tuple(
                dm.HoldingLine(h.instrument_id, h.free_quantity, h.pledged_quantity)
                for h in self.holdings
            ),
            positions=tuple(
                dm.NetPositionLine(
                    p.instrument_id, p.quantity, p.quantity_unit, p.reported_lot_size
                )
                for p in self.positions
            ),
        )


# --------------------------------------------------------------------------
# Instrument master (stand-in for the instrument master service)
# --------------------------------------------------------------------------


class InstrumentV1(_Doc):
    instrument_id: InstrumentId
    exchange: Literal["NSE", "BSE"]
    segment: Label
    instrument_type: dm.InstrumentType
    symbol: Label
    lot_size: int = Field(ge=1)
    isin: Optional[Annotated[str, Field(pattern=r"^IN[A-Z0-9]{10}$")]] = None
    series: Optional[Label] = None
    underlying_id: Optional[InstrumentId] = None
    expiry: Optional[date] = None
    strike: Optional[PositiveDecimal] = None
    right: Optional[dm.OptionRight] = None
    tick_size: Optional[PositiveDecimal] = None

    @model_validator(mode="after")
    def _shape(self) -> InstrumentV1:
        kind = self.instrument_type
        derivative = kind in (dm.InstrumentType.FUTURE, dm.InstrumentType.OPTION)
        if kind is dm.InstrumentType.EQUITY and self.isin is None:
            raise ValueError("an equity requires an ISIN")
        if not derivative and (self.underlying_id or self.expiry or self.strike or self.right):
            raise ValueError("only derivatives carry underlying, expiry, strike or right")
        if not derivative and self.lot_size != 1:
            raise ValueError("cash and index instruments must have lot_size 1")
        if derivative and (self.underlying_id is None or self.expiry is None):
            raise ValueError("a derivative requires underlying_id and expiry")
        if kind is dm.InstrumentType.OPTION and (self.strike is None or self.right is None):
            raise ValueError("an option requires strike and right")
        if kind is dm.InstrumentType.FUTURE and (self.strike or self.right):
            raise ValueError("a future has no strike or right")
        return self

    def to_domain(self) -> dm.Instrument:
        return dm.Instrument(
            instrument_id=self.instrument_id,
            exchange=self.exchange,
            segment=self.segment,
            instrument_type=self.instrument_type,
            symbol=self.symbol,
            lot_size=self.lot_size,
            isin=self.isin,
            underlying_id=self.underlying_id,
            expiry=self.expiry,
            strike=self.strike,
            right=self.right,
        )


class InstrumentMasterV1(_Doc):
    schema_version: Literal["cbpr.instrument_master.v1"]
    source: Label
    effective_date: date
    ingested_at: UtcDatetime
    instruments: list[InstrumentV1]

    @model_validator(mode="after")
    def _references(self) -> InstrumentMasterV1:
        by_id = {i.instrument_id: i for i in self.instruments}
        if len(by_id) != len(self.instruments):
            raise ValueError("instrument ids must be unique")
        for instrument in self.instruments:
            if instrument.underlying_id is None:
                continue
            underlying = by_id.get(instrument.underlying_id)
            if underlying is None:
                raise ValueError(f"{instrument.instrument_id}: underlying is not in the master")
            if underlying.instrument_type not in (
                dm.InstrumentType.EQUITY,
                dm.InstrumentType.INDEX,
            ):
                raise ValueError(f"{instrument.instrument_id}: underlying must be cash or index")
        return self

    def to_domain(self) -> dict[str, dm.Instrument]:
        return {i.instrument_id: i.to_domain() for i in self.instruments}


# --------------------------------------------------------------------------
# Quotes (stand-in for the market data aggregator)
# --------------------------------------------------------------------------


class QuoteV1(_Doc):
    instrument_id: InstrumentId
    last: Optional[PositiveDecimal] = None
    bid: Optional[PositiveDecimal] = None
    ask: Optional[PositiveDecimal] = None
    exchange_ts: Optional[UtcDatetime] = None
    receive_ts: UtcDatetime
    source: Label

    @model_validator(mode="after")
    def _market(self) -> QuoteV1:
        if self.bid is not None and self.ask is not None and self.bid > self.ask:
            raise ValueError("bid is above ask")
        return self

    def to_domain(self) -> dm.Quote:
        return dm.Quote(
            instrument_id=self.instrument_id,
            last=self.last,
            bid=self.bid,
            ask=self.ask,
            exchange_ts=self.exchange_ts,
            receive_ts=self.receive_ts,
            source=self.source,
        )


class QuoteSetV1(_Doc):
    schema_version: Literal["cbpr.quote_set.v1"]
    source: Label
    ingested_at: UtcDatetime
    quotes: list[QuoteV1]

    @model_validator(mode="after")
    def _unique(self) -> QuoteSetV1:
        ids = [q.instrument_id for q in self.quotes]
        if len(set(ids)) != len(ids):
            raise ValueError("one quote per instrument is allowed")
        return self

    def to_domain(self) -> dict[str, dm.Quote]:
        return {q.instrument_id: q.to_domain() for q in self.quotes}


class SectorMapV1(_Doc):
    """Sector by underlying economic key (``EQ:<ISIN>`` or ``IDX:<symbol>``)."""

    schema_version: Literal["cbpr.sector_map.v1"]
    source: Label
    effective_date: date
    sectors: dict[str, Label]


# --------------------------------------------------------------------------
# Scenario manifest, stress library, configuration
# --------------------------------------------------------------------------


class ManifestAccountV1(_Doc):
    broker: BrokerName
    account_alias: AccountAlias
    snapshot: Label


class ScenarioManifestV1(_Doc):
    """Which inputs make up one run. Paths are relative to the fixture root."""

    schema_version: Literal["cbpr.scenario_manifest.v1"]
    scenario_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")]
    description: str
    mode: dm.TradingMode
    valuation_time: UtcDatetime
    accounts: list[ManifestAccountV1] = Field(min_length=1)
    instruments: Label
    quotes: Label
    sectors: Label
    history: Optional[Label] = None

    @model_validator(mode="after")
    def _unique_accounts(self) -> ScenarioManifestV1:
        keys = [(a.broker, a.account_alias) for a in self.accounts]
        if len(set(keys)) != len(keys):
            raise ValueError("each account may be listed once")
        return self


class StressScenarioV1(_Doc):
    scenario_id: Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9-]{2,47}$")]
    version: Label
    name: Label
    description: str
    default_spot_shock: DecimalStr
    sector_spot_shocks: dict[str, DecimalStr] = Field(default_factory=dict)
    underlying_spot_shocks: dict[str, DecimalStr] = Field(default_factory=dict)
    iv_shift: DecimalStr = Decimal("0")

    @model_validator(mode="after")
    def _domain(self) -> StressScenarioV1:
        shocks = [
            self.default_spot_shock,
            *self.sector_spot_shocks.values(),
            *self.underlying_spot_shocks.values(),
        ]
        if any(s <= -1 for s in shocks):
            raise ValueError("a spot shock of -100% or worse leaves no positive price")
        return self

    def to_domain(self) -> dm.StressScenario:
        return dm.StressScenario(
            scenario_id=self.scenario_id,
            version=self.version,
            name=self.name,
            default_spot_shock=self.default_spot_shock,
            sector_spot_shocks=dict(self.sector_spot_shocks),
            underlying_spot_shocks=dict(self.underlying_spot_shocks),
            iv_shift=self.iv_shift,
        )


class StressLibraryV1(_Doc):
    schema_version: Literal["cbpr.stress_library.v1"]
    library_id: Label
    scenarios: list[StressScenarioV1] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> StressLibraryV1:
        ids = [s.scenario_id for s in self.scenarios]
        if len(set(ids)) != len(ids):
            raise ValueError("scenario ids must be unique")
        return self


class ValuationConfigV1(_Doc):
    quote_stale_after_seconds: int = Field(ge=1)
    snapshot_stale_after_seconds: int = Field(ge=1)
    risk_free_rate: DecimalStr
    expiry_time_ist: time

    @model_validator(mode="after")
    def _rate(self) -> ValuationConfigV1:
        if not (Decimal("-0.05") <= self.risk_free_rate <= Decimal("0.5")):
            raise ValueError("risk_free_rate must be an annual decimal such as 0.065")
        return self


class LimitsConfigV1(_Doc):
    max_gross_notional: Optional[PositiveDecimal] = None
    max_abs_net_delta_exposure: Optional[PositiveDecimal] = None
    max_underlying_share: Optional[PositiveDecimal] = None
    max_sector_share: Optional[PositiveDecimal] = None
    max_stress_loss: Optional[PositiveDecimal] = None


class HistoricalConfigV1(_Doc):
    enabled: bool
    lookback_observations: int = Field(ge=30)
    confidence_levels: list[DecimalStr] = Field(min_length=1)
    max_history_age_days: int = Field(ge=0)
    trading_days_per_year: int = Field(ge=200, le=366)

    @model_validator(mode="after")
    def _levels(self) -> HistoricalConfigV1:
        if any(not (Decimal("0.5") < c < Decimal("1")) for c in self.confidence_levels):
            raise ValueError("confidence levels must lie strictly between 0.5 and 1")
        return self


class InputBoundsV1(_Doc):
    max_positions_per_snapshot: int = Field(ge=1)
    max_input_file_bytes: int = Field(ge=1024)


class RiskConfigV1(_Doc):
    schema_version: Literal["cbpr.risk_config.v1"]
    config_id: Label
    base_currency: Literal["INR"]
    valuation: ValuationConfigV1
    limits: LimitsConfigV1
    historical: HistoricalConfigV1
    input_bounds: InputBoundsV1


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

_M = TypeVar("_M", bound=BaseModel)


def parse_document(raw: bytes, model: type[_M], expected_version: str, label: str) -> _M:
    """Validate one JSON document.

    A wrong ``schema_version`` is reported separately from a malformed body
    so a consumer can tell "upgrade needed" from "bad data". Validation
    messages never echo input values, so payloads cannot leak into logs.
    """
    try:
        probe = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise RiskEngineError(ErrorCode.INVALID_INPUT, f"{label}: not valid JSON") from exc
    if not isinstance(probe, dict):
        raise RiskEngineError(ErrorCode.INVALID_INPUT, f"{label}: expected a JSON object")
    version = probe.get("schema_version")
    if version != expected_version:
        raise RiskEngineError(
            ErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            f"{label}: schema_version {version!r} is not supported (expected {expected_version!r})",
        )
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in err['loc']) or '<document>'}: {err['msg']}"
            for err in exc.errors(include_input=False, include_url=False)
        ]
        shown = "; ".join(problems[:5])
        more = f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""
        raise RiskEngineError(
            ErrorCode.INVALID_INPUT,
            f"{label}: {shown}{more}",
            {"problem_count": len(problems)},
        ) from exc

"""Version 1 wire contracts. Money uses integer INR paise throughout."""

import json
from datetime import date, datetime, time, timezone
from enum import StrEnum
from hashlib import sha256
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

IST = ZoneInfo("Asia/Kolkata")
Money = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
PositiveMoney = Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)]
Lots = Annotated[int, Field(strict=True, ge=-1000, le=1000)]
Right = Literal["CE", "PE"]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._-]{1,80}$")]


class Code(StrEnum):
    INVALID = "INVALID_INPUT"
    CONTRACT = "CONTRACT_NOT_LISTED"
    EXPIRED = "EXPIRED_CONTRACT"
    CAPABILITY = "UNSUPPORTED_CAPABILITY"
    STALE = "STALE_INPUT"
    PERMISSION = "PERMISSION_DENIED"
    SOURCE = "SOURCE_UNAVAILABLE"


class Problem(Exception):
    def __init__(self, code: Code, message: str):
        super().__init__(message)
        self.code = code


def stable_id(kind: str, data) -> str:
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return f"{kind}-{sha256(encoded).hexdigest()[:24]}"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Versioned(Model):
    schema_version: Literal["1.0"]


class OptionLeg(Model):
    expiry: date
    strike_paise: PositiveMoney
    right: Right
    signed_lots: Lots

    @field_validator("expiry", mode="before")
    @classmethod
    def iso_date(cls, value):
        if type(value) is not date and not isinstance(value, str):
            raise ValueError("ISO date required")
        return value

    @field_validator("signed_lots")
    @classmethod
    def nonzero(cls, value):
        if value == 0:
            raise ValueError("signed_lots must be nonzero")
        return value


class Strategy(Versioned):
    underlying: Literal["NIFTY"]
    legs: Annotated[tuple[OptionLeg, ...], Field(min_length=1, max_length=12)]


class ExitAssumptions(Model):
    minutes_forward: Annotated[int, Field(strict=True, ge=1, le=525600)]
    spot_paise: PositiveMoney


class ScenarioRequest(Versioned):
    early_exit: ExitAssumptions | None = None
    strategy: Strategy | None = None
    text: Annotated[str, Field(min_length=1, max_length=1600)] | None = None
    as_of: AwareDatetime | None = None

    @field_validator("as_of", mode="before")
    @classmethod
    def timestamp(cls, value):
        if value is not None and not isinstance(value, (str, datetime)):
            raise ValueError("ISO timestamp required")
        return value

    @model_validator(mode="after")
    def one_input(self):
        if (self.strategy is None) == (self.text is None):
            raise ValueError("supply exactly one of strategy and text")
        return self


class Liquidity(Model):
    half_spread_paise: Money
    depth_lots_per_side: Annotated[int, Field(strict=True, ge=0, le=10000)]


class Contract(Model):
    liquidity: Liquidity | None = None
    instrument_id: Identifier
    expiry: date
    strike_paise: PositiveMoney
    right: Right
    lot_units: Annotated[int, Field(strict=True, ge=1, le=10000)]
    premium_paise: Money | None = None
    iv_bps: Annotated[int, Field(strict=True, ge=1, le=50000)] | None = None


class Snapshot(Versioned):
    snapshot_id: Identifier
    source: Identifier
    mode: Literal["fixture"]
    underlying: Literal["NIFTY"]
    effective_date: date
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    replay_at: AwareDatetime
    valid_for_seconds: Annotated[int, Field(strict=True, ge=1, le=86400)]
    spot_paise: PositiveMoney
    annual_rate_bps: Annotated[int, Field(strict=True, ge=0, le=10000)]
    fee_paise_per_lot: Money | None = None
    short_margin_bps: Annotated[int, Field(strict=True, ge=1, le=10000)] | None = None
    contracts: Annotated[tuple[Contract, ...], Field(min_length=1, max_length=4096)]

    @model_validator(mode="after")
    def consistent(self):
        if self.observed_at.astimezone(IST).date() != self.effective_date:
            raise ValueError("effective date mismatch")
        if not self.observed_at <= self.ingested_at <= self.replay_at:
            raise ValueError("inconsistent fixture timestamps")
        keys = {(c.expiry, c.strike_paise, c.right) for c in self.contracts}
        if len(keys) != len(self.contracts) or len(
            {c.instrument_id for c in self.contracts}
        ) != len(keys):
            raise ValueError("ambiguous instrument master")
        return self


def expires_at(expiry: date) -> datetime:
    return datetime.combine(expiry, time(15, 30), IST)


class ResolvedLeg(OptionLeg):
    instrument_id: Identifier
    lot_units: int
    signed_units: int
    premium_paise: int


class Point(Model):
    spot_paise: int
    pnl_paise: int


class PayoffGrid(Versioned):
    points: tuple[Point, ...]
    fees_paise: int
    net_premium_debit_paise: int
    loss_type: Literal["bounded", "unbounded"]
    max_loss_paise: int | None


class Greeks(Model):
    delta_units: float
    gamma_units_per_inr: float
    vega_inr_per_vol_point: float
    theta_inr_per_day: float
    rho_inr_per_rate_point: float


class MarginEstimate(Versioned):
    method: Literal["fixture-gross-v1"]
    estimated_paise: int | None


class Shock(Model):
    spot_change_bps: int
    spot_paise: int
    expiry_pnl_paise: int
    estimated_margin_paise: int | None


class Provenance(Model):
    snapshot_id: str
    source: str
    mode: Literal["fixture"]
    effective_date: date
    observed_at: datetime
    ingested_at: datetime
    as_of: datetime
    age_seconds: float


class HypotheticalFill(Model):
    instrument_id: Identifier
    net_position_units: int
    mark_paise_per_unit: int | None
    closing_price_paise_per_unit: int | None
    filled_units: int | None
    remaining_units: int | None


class ExitResult(Model):
    at: AwareDatetime
    spot_paise: int
    mark_pnl_paise: int | None
    full_close_pnl_paise: int | None
    fills: tuple[HypotheticalFill, ...]


class ScenarioResult(Versioned):
    early_exit: ExitResult | None = None
    scenario_id: str
    strategy_id: str
    provenance: Provenance
    underlying: Literal["NIFTY"]
    currency: Literal["INR"]
    legs: tuple[ResolvedLeg, ...]
    payoff: PayoffGrid
    greeks: Greeks | None
    margin: MarginEstimate
    shocks: tuple[Shock, ...]
    explanation: str
    warnings: tuple[str, ...]


def utc(timestamp):
    return timestamp.astimezone(timezone.utc)

"""Version 1 contracts. All monetary fields are integer INR paise."""

import json
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

IST = ZoneInfo("Asia/Kolkata")
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Paise = Annotated[int, Field(strict=True, ge=0, le=10**18)]
Quantity = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
Mode = Literal["fixture", "live_read_only"]


class Error(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Versioned(Record):
    schema_version: Literal["1.0"]


class Leg(Record):
    instrument_id: Id
    side: Literal["BUY", "SELL"]
    quantity: Quantity


class Constraint(Record):
    max_added_lots: Annotated[int, Field(strict=True, ge=0, le=4)] = 1
    max_added_premium_paise: Paise = 500_000
    max_gross_units: Quantity = 1000


class MarginRequest(Versioned):
    account_mode: Literal["flat", "existing"]
    legs: Annotated[list[Leg], Field(min_length=1, max_length=8)]
    constraint: Constraint = Field(default_factory=Constraint)

    @field_validator("legs")
    @classmethod
    def unique_contracts(cls, legs):
        if len({leg.instrument_id for leg in legs}) != len(legs):
            raise ValueError("combine repeated instruments before quoting")
        return legs


class Contract(Record):
    instrument_id: Id
    underlying: Literal["NIFTY"]
    exchange: Literal["NFO"]
    kind: Literal["CE", "PE"]
    strike_paise: Annotated[int, Field(strict=True, gt=0, le=10**10)]
    premium_paise: Annotated[int, Field(strict=True, ge=0, le=10**10)]
    lot_units: Quantity
    expiry: date
    kite_symbol: (
        Annotated[str, StringConstraints(pattern=r"^NIFTY[A-Z0-9]{1,28}(CE|PE)$")] | None
    ) = None


class Snapshot(Versioned):
    snapshot_id: Id
    mode: Mode
    source: Id
    effective_date: date
    observed_at: datetime
    ingested_at: datetime

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def utc_only(cls, value):
        if value.utcoffset() != timedelta():
            raise ValueError("UTC timestamp required")
        return value

    @model_validator(mode="after")
    def chronological(self):
        if self.observed_at > self.ingested_at:
            raise ValueError("ingestion precedes observation")
        return self

    def check_fresh(self, now):
        age = now - self.observed_at
        if (
            self.ingested_at > now
            or age > timedelta(minutes=5)
            or self.effective_date != now.astimezone(IST).date()
        ):
            raise Error(
                "STALE_INPUT", "snapshot outside its effective date or five-minute freshness window"
            )


class Market(Snapshot):
    spot_paise: Annotated[int, Field(strict=True, gt=0, le=10**10)]
    contracts: Annotated[list[Contract], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def unique(self):
        ids = [c.instrument_id for c in self.contracts]
        economics = [(c.kind, c.strike_paise, c.expiry) for c in self.contracts]
        symbols = [c.kite_symbol for c in self.contracts if c.kite_symbol]
        if any(len(set(keys)) != len(keys) for keys in (ids, economics, symbols)):
            raise ValueError("duplicate contract or broker mapping")
        if self.mode == "fixture" and symbols:
            raise ValueError("fixture contracts cannot route to Kite")
        return self

    def validate_request(self, request, now):
        if request.account_mode != "flat":
            raise Error("UNSUPPORTED_CAPABILITY", "existing holdings baseline unavailable")
        self.check_fresh(now)
        contracts = {c.instrument_id: c for c in self.contracts}
        for leg in request.legs:
            c = contracts.get(leg.instrument_id)
            if c is None:
                raise Error(
                    "UNSUPPORTED_CAPABILITY", "contract outside the supplied NIFTY universe"
                )
            if c.expiry <= now.astimezone(IST).date():
                raise Error("STALE_INPUT", "expired and expiry-day contracts are outside scope")
            if leg.quantity % c.lot_units:
                raise Error("INVALID_LOT", "quantity must be a whole multiple of the contract lot")
        return contracts


def stable_id(prefix, value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return prefix + "-" + sha256(encoded).hexdigest()[:24]


class MarginQuote(Versioned):
    quote_id: str
    source: str
    mode: Mode
    as_of: datetime | None
    ingested_at: datetime | None
    effective_date: date | None
    status: Literal["ok", "unavailable"]
    error_code: str | None = None
    gross_paise: Paise | None = None
    required_paise: Paise | None = None
    incremental_paise: Paise | None = None
    available_paise: Paise | None = None
    offset_paise: Paise | None = None
    initial_paise: Paise | None = None
    peak_paise: Paise | None = None
    ordering: str
    evidence: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def supported_amounts(self):
        if self.status == "ok":
            if self.required_paise is None or self.error_code is not None:
                raise ValueError("successful quote requires a requirement and no error")
        elif not self.error_code or any(
            getattr(self, key) is not None
            for key in type(self).model_fields
            if key.endswith("_paise")
        ):
            raise ValueError("unavailable quote must have an error and unknown amounts")
        return self


class MarginScenario(Versioned):
    scenario_id: str
    added_leg: Leg | None
    gross_units: int
    added_premium_paise: Paise
    required_paise: Paise
    change_from_baseline_paise: int
    peak_paise: Paise

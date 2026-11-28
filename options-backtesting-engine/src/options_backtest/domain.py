"""Version 1 wire contracts. Prices and cash are integer Indian paise."""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from typing import Optional, Union, get_args, get_origin, get_type_hints


class Fault(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def require(condition, detail, code="INVALID_INPUT"):
    if not condition:
        raise Fault(code, detail)


def stamp(value):
    require(isinstance(value, str), "timestamp must be a UTC string")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise Fault("INVALID_INPUT", "expected UTC timestamp with second precision") from exc
    require(parsed.strftime("%Y-%m-%dT%H:%M:%SZ") == value, "noncanonical timestamp")
    return parsed


def identifier(value):
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", value), "invalid identifier")


def record(cls, data):
    require(
        type(data) is dict and set(data) == {f.name for f in fields(cls)},
        f"invalid {cls.__name__} fields",
    )
    for name, kind in get_type_hints(cls).items():
        types = get_args(kind) if get_origin(kind) is Union else (kind,)
        require(type(data[name]) in types, f"invalid type for {name}")
        if type(data[name]) is int:
            require(-(2**63) <= data[name] < 2**63, f"integer out of range for {name}")
    obj = cls(**data)
    obj.validate()
    return obj


@dataclass(frozen=True)
class Observation:
    id: str
    observed_at: str
    ingested_at: str

    def validate(self):
        identifier(self.id)
        require(
            stamp(self.observed_at) <= stamp(self.ingested_at), "ingestion precedes observation"
        )


@dataclass(frozen=True)
class ContractVersion(Observation):
    contract_id: str
    underlying: str
    segment: str
    right: str
    effective_at: str
    expiry: str
    strike: int
    lot: int
    tick: int

    def validate(self):
        super().validate()
        identifier(self.contract_id)
        identifier(self.underlying)
        require(self.segment in ("index", "stock"), "unsupported segment", "MISSING_CAPABILITY")
        require(self.right in ("CE", "PE"), "invalid option right")
        require(stamp(self.effective_at) < stamp(self.expiry), "invalid contract lifetime")
        require(min(self.strike, self.lot, self.tick) > 0, "invalid contract units")


@dataclass(frozen=True)
class HistoricalOptionQuote(Observation):
    version_id: str
    bid: Optional[int]
    ask: Optional[int]
    bid_lots: Optional[int]
    ask_lots: Optional[int]

    def validate(self):
        super().validate()
        identifier(self.version_id)
        for value in (self.bid, self.ask, self.bid_lots, self.ask_lots):
            require(value is None or value >= 0, "negative quote field")
        require(
            self.bid is None or self.ask is None or self.bid < self.ask, "locked or crossed spread"
        )


@dataclass(frozen=True)
class Fixing(Observation):
    underlying: str
    expiry: str
    spot: int

    def validate(self):
        super().validate()
        identifier(self.underlying)
        require(stamp(self.expiry) <= stamp(self.observed_at), "early fixing")
        require(self.spot >= 0, "negative fixing")


@dataclass(frozen=True)
class Leg:
    contract_id: str
    side: str
    lots: int

    def validate(self):
        identifier(self.contract_id)
        require(self.side in ("buy", "sell") and self.lots > 0, "invalid leg")


@dataclass(frozen=True)
class StrikeLeg:
    underlying: str
    right: str
    strike: int
    side: str
    lots: int

    def validate(self):
        identifier(self.underlying)
        require(self.right in ("CE", "PE") and self.strike > 0, "invalid strike selector")
        require(self.side in ("buy", "sell") and self.lots > 0, "invalid leg")


def leg_key(leg):
    if "contract_id" in leg:
        return leg["contract_id"]
    return f"{leg['underlying']}/{leg['right']}/{leg['strike']}"


@dataclass(frozen=True)
class MultiLegIntent:
    id: str
    decision_at: str
    exit_at: str
    expiry: str
    legs: list

    def validate(self):
        identifier(self.id)
        require(
            stamp(self.decision_at) < stamp(self.exit_at) < stamp(self.expiry),
            "invalid episode times",
        )
        for leg in self.legs:
            require(type(leg) is dict, "invalid leg")
            record(Leg if "contract_id" in leg else StrikeLeg, leg)
        require(
            self.legs and len({leg_key(leg) for leg in self.legs}) == len(self.legs),
            "empty or repeated leg",
        )


@dataclass(frozen=True)
class FeeRule:
    effective_at: str
    per_fill: int
    per_unit: int
    short_margin_per_unit: int

    def validate(self):
        stamp(self.effective_at)
        require(
            min(self.per_fill, self.per_unit) >= 0 and self.short_margin_per_unit > 0,
            "invalid fee or margin rule",
        )


@dataclass(frozen=True)
class Strategy:
    id: str
    policy: str
    exit: str
    walk_forward_candidate: bool
    adverse_ticks: int
    depth_percent: int

    def validate(self):
        identifier(self.id)
        require(
            self.policy in ("atomic", "partial") and self.exit in ("expiry", "early"),
            "unsupported strategy",
            "MISSING_CAPABILITY",
        )
        require(
            self.adverse_ticks >= 0 and 0 <= self.depth_percent <= 100, "invalid stress parameters"
        )


@dataclass(frozen=True)
class LegFill:
    id: str
    at: str
    version_id: str
    quote_id: str
    quote_age_seconds: int
    side: str
    lots: int
    units: int
    price: int
    fee: int
    cash: int
    margin: int


@dataclass(frozen=True)
class ExpirySettlement:
    id: str
    version_id: str
    fixing_id: str
    available_at: str
    method: str
    shares: int
    cash: int
    economic_value: int

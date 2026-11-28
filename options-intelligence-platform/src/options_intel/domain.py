"""Version-one contracts, time and unit validation at the fixture boundary."""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
IST = timezone(timedelta(hours=5, minutes=30))
VERSION = "options-intelligence/v1"
YEAR = 365 * 86400
D = Decimal


class Fault(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, message):
    if not condition:
        raise Fault("invalid_input", message)


def version(data):
    require(isinstance(data, dict), "expected a JSON object")
    if data.get("schema_version") != VERSION:
        raise Fault("unsupported_schema", "unsupported schema version")


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise Fault("source_unavailable", "fixture source unavailable") from exc
    except (ValueError, UnicodeError) as exc:
        raise Fault("invalid_input", "malformed fixture JSON") from exc


def decimal(value, places=2):
    require(
        isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,10}(\.[0-9]{1,%d})?" % places, value),
        "invalid fixed-point decimal",
    )
    return D(value)


def integer(value, low, high):
    require(type(value) is int and low <= value <= high, "integer outside supported range")
    return value


def day(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "invalid date")
    try:
        parsed = date.fromisoformat(value)
        require(2000 <= parsed.year <= 2100, "date outside fixture horizon")
        return parsed
    except ValueError as exc:
        raise Fault("invalid_input", "invalid date") from exc


def timestamp(value):
    require(isinstance(value, str) and "T" in value, "expected ISO timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(dt.utcoffset() is not None, "timezone required")
        result = dt.astimezone(timezone.utc)
        require(2000 <= result.year <= 2100, "timestamp outside fixture horizon")
        return result
    except (ValueError, OverflowError) as exc:
        raise Fault("invalid_input", "invalid timestamp or timezone") from exc


def utc(dt):
    return dt.isoformat().replace("+00:00", "Z") if dt else None


@dataclass(frozen=True)
class OptionContract:
    expiry: date
    strike: Decimal
    right: str
    listed: date
    lot: int
    lot_from: date

    @property
    def id(self):
        return f"OPT:NIFTY:{self.expiry:%Y%m%d}:{self.right}:{self.strike:.4f}"

    @property
    def closes(self):
        return datetime.combine(self.expiry, time(15, 30), IST)


@dataclass(frozen=True)
class Quote:
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    oi: Optional[int]
    observed: Optional[datetime]
    ingested: datetime
    vendor: dict


@dataclass(frozen=True)
class ChainSnapshot:
    source: str
    as_of: datetime
    spot: Optional[Decimal]
    spot_time: Optional[datetime]
    oi_unit: str
    quotes: dict

    @property
    def id(self):
        return f"{self.source}/NIFTY/{utc(self.as_of)}"


@dataclass(frozen=True)
class Settings:
    rate: Decimal
    yield_rate: Decimal
    age_seconds: int
    parity_tolerance: Decimal


@dataclass(frozen=True)
class Bundle:
    settings: Settings
    contracts: dict
    current: ChainSnapshot
    previous: Optional[ChainSnapshot]


def parse_contracts(rows, rules):
    require(isinstance(rows, list) and 0 < len(rows) <= 2000, "invalid contract list")
    require(isinstance(rules, list), "invalid lot history")
    schedule = sorted(
        (day(r["from"]), day(r["until"]), integer(r["lot"], 1, 100000)) for r in rules
    )
    for i, (start, end, _) in enumerate(schedule):
        require(
            start < end and (i == 0 or schedule[i - 1][1] <= start),
            "invalid or overlapping lot intervals",
        )
    result = {}
    ids = set()
    for row in rows:
        key, listed, expiry = row["key"], day(row["listed"]), day(row["expiry"])
        right = {"CE": "C", "PE": "P", "C": "C", "P": "P"}.get(row["right"])
        strike = decimal(row["strike"])
        require(
            isinstance(key, str) and re.fullmatch(r"[A-Z0-9_-]{1,64}", key), "invalid provider key"
        )
        require(right and strike > 0 and listed <= expiry, "invalid option terms")
        rule = next((r for r in schedule if r[0] <= listed < r[1]), None)
        require(rule is not None, "no lot rule at listing date")
        contract = OptionContract(expiry, strike, right, listed, rule[2], rule[0])
        require(key not in result and contract.id not in ids, "duplicate contract")
        ids.add(contract.id)
        result[key] = contract
    return result


def optional(value, parse):
    return None if value is None else parse(value)


def parse_snapshot(raw, contracts):
    version(raw)
    as_of = timestamp(raw["as_of"])
    spot = optional(raw["spot_inr"], decimal)
    spot_time = optional(raw["spot_observed_at"], timestamp)
    require(spot is None or spot > 0, "spot must be positive")
    require(spot_time is None or spot_time <= as_of, "future spot observation")
    source = raw["source"]
    require(
        isinstance(source, str) and re.fullmatch(r"fixture-[a-z0-9-]{1,40}", source),
        "invalid fixture source",
    )
    require(raw["oi_unit"] in ("contracts", "underlying_units"), "unknown OI unit")
    require(isinstance(raw["quotes"], list), "invalid quote list")
    quotes = {}
    for row in raw["quotes"]:
        key = row["key"]
        require(key in contracts and key not in quotes, "unknown or duplicate quote key")
        ingested = timestamp(row["ingested_at"])
        observed = optional(row["observed_at"], timestamp)
        require(
            ingested <= as_of and (observed is None or observed <= ingested),
            "invalid observation or ingestion order",
        )
        require(
            contracts[key].listed <= (observed or ingested).astimezone(IST).date(),
            "quote precedes listing",
        )
        vendor = row.get("vendor", {})
        require(
            isinstance(vendor, dict)
            and set(vendor) <= {"iv_pct", "delta", "gamma", "vega", "theta", "rho"},
            "invalid vendor fields",
        )
        vendor = {k: optional(v, lambda x: str(decimal(x, 8))) for k, v in vendor.items()}
        quotes[key] = Quote(
            optional(row["bid_inr"], decimal),
            optional(row["ask_inr"], decimal),
            optional(row["oi"], lambda x: integer(x, 0, 10**14)),
            observed,
            ingested,
            vendor,
        )
    return ChainSnapshot(source, as_of, spot, spot_time, raw["oi_unit"], quotes)


def parse_bundle(data):
    version(data)
    try:
        if data["mode"] != "fixture":
            raise Fault("permission_denied", "only fixture mode is available")
        if data["universe"] != "NSE:NIFTY":
            raise Fault("unsupported_capability", "unsupported index universe")
        cfg = data["settings"]
        settings = Settings(
            decimal(cfg["rate"], 6),
            decimal(cfg["dividend_yield"], 6),
            integer(cfg["max_age_seconds"], 0, 3600),
            decimal(cfg["parity_tolerance_inr"]),
        )
        require(
            abs(settings.rate) <= 1
            and abs(settings.yield_rate) <= 1
            and settings.parity_tolerance >= 0,
            "invalid model settings",
        )
        contracts = parse_contracts(data["contracts"], data["lot_history"])
        current = parse_snapshot(data["current"], contracts)
        prior = data.get("previous")
        return Bundle(
            settings,
            contracts,
            current,
            parse_snapshot(prior, contracts) if prior is not None else None,
        )
    except (KeyError, TypeError) as exc:
        raise Fault("invalid_input", "missing or malformed fixture field") from exc


def load_bundle(path=None, mode="fixture"):
    if mode != "fixture":
        raise Fault("permission_denied", "only fixture mode is available")
    return parse_bundle(read_json(path or ROOT / "fixtures/nifty.json"))

"""Loads the effective-dated cost schedule JSON into the domain cost model."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

from factor_engine.domain.costs import CostModel, CostRates
from factor_engine.domain.money import to_decimal
from factor_engine.errors import EngineError, ErrorCode

SUPPORTED_SCHEMA_MAJOR = "1"
_RATE_FIELDS = (
    "brokerage",
    "stt_buy",
    "stt_sell",
    "exchange_txn",
    "sebi_fee",
    "stamp_duty_buy",
    "gst_on_fees",
    "slippage",
)


def _invalid(message: str, **details: Any) -> EngineError:
    return EngineError(ErrorCode.INVALID_INPUT, message, details)


def _date(value: Any, name: str, nullable: bool = False) -> Optional[date]:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise _invalid(f"cost schedule {name} must be an ISO date string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise _invalid(f"cost schedule {name} is not an ISO date", value=value) from exc


def parse_cost_schedule(document: Any, multiplier: Decimal = Decimal(1)) -> CostModel:
    if not isinstance(document, dict):
        raise _invalid("cost schedule must be a JSON object")
    version = document.get("schema_version")
    if not isinstance(version, str) or version.split(".")[0] != SUPPORTED_SCHEMA_MAJOR:
        raise EngineError(
            ErrorCode.SCHEMA_MISMATCH,
            "cost schedule schema_version is not supported",
            {"declared": version},
        )
    if document.get("currency") != "INR":
        raise _invalid("cost schedule currency must be INR")
    entries = document.get("entries")
    if not isinstance(entries, list) or not entries:
        raise _invalid("cost schedule needs a non-empty 'entries' list")

    parsed = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise _invalid("cost schedule entries must be objects")
        missing = [name for name in _RATE_FIELDS if name not in entry]
        if missing:
            raise _invalid("cost schedule entry is missing rates", missing=missing)
        rates: Dict[str, Decimal] = {}
        for name in _RATE_FIELDS:
            if not isinstance(entry[name], str):
                raise _invalid(f"cost rate '{name}' must be a decimal string, not a number")
            rates[name] = to_decimal(entry[name], f"cost rate '{name}'")
        effective_from = _date(entry.get("effective_from"), "effective_from")
        assert effective_from is not None  # noqa: S101 - non-nullable above; narrows the type
        parsed.append(
            CostRates(
                effective_from=effective_from,
                effective_to=_date(entry.get("effective_to"), "effective_to", nullable=True),
                **rates,
            )
        )
    parsed.sort(key=lambda e: e.effective_from)
    return CostModel(
        schedule_id=str(document.get("schedule_id", "unnamed")),
        entries=tuple(parsed),
        multiplier=multiplier,
    ).validate()


def load_cost_schedule(path: Path, multiplier: Decimal = Decimal(1)) -> CostModel:
    if not path.is_file():
        raise EngineError(
            ErrorCode.SOURCE_UNAVAILABLE, "cost schedule file not found", {"path": str(path)}
        )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _invalid("cost schedule is not valid JSON", path=str(path)) from exc
    return parse_cost_schedule(document, multiplier)

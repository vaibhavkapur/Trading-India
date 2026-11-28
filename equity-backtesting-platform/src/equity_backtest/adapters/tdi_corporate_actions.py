"""Adapter for corporate action events written by the Trading-Data-Infrastructure
``financial-corporate-actions-engine`` (its ``CorporateActionEvent`` contract, schema
1.0.0, as documented in that project's ``docs/contracts.md``).

That engine keeps a bi-temporal history: each action has versions, and a later version
can correct or cancel an earlier one. This adapter resolves that history as of a chosen
instant and maps the surviving events onto this platform's ``CorporateAction``. It reads
the record format only. It does not import the engine, so this project still runs when
the engine is not installed.

Anything that cannot be represented faithfully is quarantined with a reason rather than
approximated: mergers and spin-offs (which that engine also refuses to apply), dividends
in a currency other than INR, and split ratios that are not whole numbers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..domain.contracts import ActionType, CorporateAction
from ..domain.money import to_e4
from ..domain.timeutil import parse_date, parse_ts
from ..errors import BacktestError, ErrorCode, invalid

TDI_SCHEMA_VERSION = "1.0.0"
_SPLITS = ("SPLIT", "REVERSE_SPLIT")
_DIVIDENDS = ("CASH_DIVIDEND", "SPECIAL_DIVIDEND")
_UNSUPPORTED = ("MERGER", "SPINOFF")
_REVISIONS = ("NEW", "CORRECTION", "CANCELLATION")


@dataclass(frozen=True)
class TdiImport:
    """The outcome of importing a batch of events."""

    actions: tuple[CorporateAction, ...]
    quarantined: tuple[Mapping[str, Any], ...]
    ignored: tuple[Mapping[str, Any], ...]
    warnings: tuple[str, ...]


def _note(record: Mapping[str, Any], code: str, message: str) -> dict[str, Any]:
    return {
        "action_id": record.get("action_id"),
        "version": record.get("version"),
        "action_type": record.get("action_type"),
        "security_id": record.get("security_id"),
        "code": code,
        "message": message,
    }


def _whole(value: Any, what: str) -> int | None:
    """A positive whole number from a decimal string, or None if it is not one."""
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise invalid(f"{what} is not a number", value=repr(value)) from exc
    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        return None
    return int(number)


def import_tdi_events(
    records: Iterable[Mapping[str, Any]],
    security_to_instrument: Mapping[str, str],
    *,
    as_of: datetime | None = None,
    strict: bool = False,
) -> TdiImport:
    """Resolve and map TDI corporate action events.

    ``security_to_instrument`` maps that engine's ``security_id`` to this platform's
    ``instrument_id``. With ``as_of`` set, only versions published by then are seen.
    With ``strict`` set, an unsupported action raises ``MISSING_CAPABILITY`` instead of
    being quarantined.
    """
    latest: dict[str, tuple[int, datetime, Mapping[str, Any]]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            raise invalid("a TDI corporate action record must be an object")
        found = record.get("schema_version")
        if found != TDI_SCHEMA_VERSION:
            raise BacktestError(
                ErrorCode.SCHEMA_VERSION_MISMATCH,
                f"TDI corporate action has schema_version {found!r}; this adapter reads "
                f"{TDI_SCHEMA_VERSION!r}",
                action_id=record.get("action_id"),
                found=found,
                expected=TDI_SCHEMA_VERSION,
            )
        for name in (
            "action_id",
            "version",
            "revision_type",
            "action_type",
            "security_id",
            "ex_date",
            "availability_time",
            "source",
            "lineage_id",
        ):
            if record.get(name) is None:
                raise invalid(
                    f"TDI corporate action is missing {name!r}", action_id=record.get("action_id")
                )
        action_id, version = str(record["action_id"]), record["version"]
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise invalid("TDI version must be an integer >= 1", action_id=action_id)
        if record["revision_type"] not in _REVISIONS:
            raise invalid(
                "unknown TDI revision_type",
                action_id=action_id,
                revision_type=record["revision_type"],
            )
        published = parse_ts(record["availability_time"], "availability_time")
        if as_of is not None and published > as_of:
            continue
        current = latest.get(action_id)
        if current is not None and current[0] == version:
            raise invalid("two TDI records share an action_id and version", action_id=action_id)
        if current is None or version > current[0]:
            latest[action_id] = (version, published, record)

    actions: list[CorporateAction] = []
    quarantined: list[dict[str, Any]] = []
    ignored: list[dict[str, Any]] = []
    warnings: list[str] = []
    for action_id in sorted(latest):
        version, published, record = latest[action_id]
        kind = str(record["action_type"])
        if record["revision_type"] == "CANCELLATION":
            ignored.append(_note(record, "CANCELLED", "the latest visible version cancels it"))
            continue
        if kind in _UNSUPPORTED:
            message = f"{kind} needs deal terms and lot allocation that are not modelled"
            if strict:
                raise BacktestError(
                    ErrorCode.MISSING_CAPABILITY, message, action_id=action_id, action_type=kind
                )
            quarantined.append(_note(record, ErrorCode.MISSING_CAPABILITY.value, message))
            continue
        if kind == "SYMBOL_CHANGE":
            ignored.append(
                _note(
                    record,
                    "NO_ECONOMIC_EFFECT",
                    "instrument IDs here do not change when a symbol does",
                )
            )
            continue
        instrument_id = security_to_instrument.get(str(record["security_id"]))
        if instrument_id is None:
            quarantined.append(
                _note(record, "UNKNOWN_SECURITY", "security_id has no instrument mapping")
            )
            continue
        common = {
            "action_id": f"TDI:{action_id}@v{version}",
            "instrument_id": instrument_id,
            "ex_date": parse_date(record["ex_date"], "ex_date"),
            "available_at": published,
            "source": f"tdi:{record['source']}:{record['lineage_id']}",
        }
        if kind in _SPLITS:
            num = _whole(record.get("ratio_numerator"), "ratio_numerator")
            den = _whole(record.get("ratio_denominator"), "ratio_denominator")
            if num is None or den is None:
                quarantined.append(
                    _note(
                        record,
                        "NON_INTEGER_RATIO",
                        "split ratio terms must be positive whole numbers",
                    )
                )
                continue
            actions.append(
                CorporateAction(
                    action_type=ActionType.SPLIT, ratio_num=num, ratio_den=den, **common
                )
            )
        elif kind in _DIVIDENDS:
            if record.get("currency") != "INR":
                quarantined.append(
                    _note(
                        record,
                        "UNSUPPORTED_CURRENCY",
                        "only INR dividends are modelled; no FX conversion is applied",
                    )
                )
                continue
            if record.get("dividend_basis") == "pre_split":
                # Here a same-day split is applied before the dividend, so a per-share
                # amount stated on the pre-split share count would be paid on too many.
                quarantined.append(
                    _note(
                        record,
                        "UNSUPPORTED_DIVIDEND_BASIS",
                        "dividends stated per pre-split share are not modelled",
                    )
                )
                continue
            try:
                amount = to_e4(record.get("cash_amount"), "cash_amount")
            except BacktestError as exc:
                quarantined.append(_note(record, "UNREPRESENTABLE_AMOUNT", exc.message))
                continue
            withholding = Decimal(str(record.get("tax_withholding_rate", "0")))
            if withholding != 0:
                warnings.append(
                    f"{action_id}: tax_withholding_rate {withholding} ignored; dividends are "
                    "credited gross"
                )
            pay_date = record.get("pay_date")
            actions.append(
                CorporateAction(
                    action_type=ActionType.DIVIDEND,
                    cash_amount_e4=amount,
                    pay_date=None if pay_date is None else parse_date(pay_date, "pay_date"),
                    **common,
                )
            )
        else:
            raise invalid("unknown TDI action_type", action_id=action_id, action_type=kind)
    return TdiImport(
        actions=tuple(actions),
        quarantined=tuple(quarantined),
        ignored=tuple(ignored),
        warnings=tuple(warnings),
    )

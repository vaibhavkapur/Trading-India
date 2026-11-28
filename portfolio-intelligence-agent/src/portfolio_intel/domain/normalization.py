"""M1: Account snapshot normalization and strict separation of holdings, F&O, and cash."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from portfolio_intel.domain.models import (
    SCHEMA_VERSIONS,
    AccountRef,
    AccountSnapshot,
    BrokerName,
    CashSnapshot,
    HoldingSnapshot,
    InstrumentType,
    OptionRight,
    PositionSnapshot,
    QuantityUnit,
    TradingMode,
    Venue,
    ensure_utc,
)
from portfolio_intel.errors import ErrorCode, ValidationError


def _parse_decimal(raw: Any, *, field_name: str, allow_none: bool = False) -> Decimal | None:
    if raw is None:
        if allow_none:
            return None
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Required numeric field '{field_name}' is missing.",
        )
    if isinstance(raw, bool):
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Field '{field_name}' must be a numeric string/number, not boolean.",
        )
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Invalid decimal value for '{field_name}': {raw!r}",
        ) from exc


def _parse_datetime(raw: Any, *, field_name: str, allow_none: bool = False) -> datetime | None:
    if raw is None:
        if allow_none:
            return None
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Required timestamp field '{field_name}' is missing.",
        )
    if isinstance(raw, datetime):
        return ensure_utc(raw)
    if not isinstance(raw, str):
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Timestamp field '{field_name}' must be ISO-8601 string.",
        )
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return ensure_utc(dt)
    except ValueError as exc:
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Invalid ISO-8601 UTC timestamp for '{field_name}': {raw!r}",
        ) from exc


def _parse_date(raw: Any, *, field_name: str, allow_none: bool = False) -> date | None:
    if raw is None:
        if allow_none:
            return None
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Required date field '{field_name}' is missing.",
        )
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if not isinstance(raw, str):
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Date field '{field_name}' must be YYYY-MM-DD string.",
        )
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Invalid ISO date for '{field_name}': {raw!r}",
        ) from exc


def _parse_enum(enum_cls: type, raw: Any, *, field_name: str) -> Any:
    try:
        return enum_cls(raw)
    except ValueError as exc:
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Invalid value for '{field_name}': {raw!r}",
        ) from exc


def normalize_account_snapshot(
    payload: dict[str, Any],
    *,
    ingested_at: datetime,
    expected_mode: TradingMode = TradingMode.FIXTURE,
) -> AccountSnapshot:
    """Validate and normalize a raw broker snapshot payload into an immutable AccountSnapshot.

    Guarantees:
    - Schema version is validated explicitly (`pia.account_snapshot.v1`).
    - Holdings (free + pledged), open derivatives positions, and cash are strictly separated.
    - Missing cost basis (`average_cost_inr: null` or omitted) remains ``None`` and is never
      coerced to ``Decimal("0")``.
    - Derivative contracts in the holdings array are rejected (they belong in ``positions``).
    - Unavailable brokers are preserved as explicit ``available=False`` snapshots.
    """
    if not isinstance(payload, dict):
        raise ValidationError(
            ErrorCode.INVALID_INPUT, "Account snapshot payload must be an object."
        )

    schema_version = payload.get("schema_version")
    if schema_version != SCHEMA_VERSIONS["account_snapshot"]:
        raise ValidationError(
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"Expected schema_version '{SCHEMA_VERSIONS['account_snapshot']}', "
            f"got {schema_version!r}.",
        )

    broker = _parse_enum(BrokerName, payload.get("broker"), field_name="broker")
    account_alias = payload.get("account_alias")
    if not isinstance(account_alias, str) or not account_alias.strip():
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            "account_alias must be a non-empty synthetic alias string.",
        )
    account = AccountRef(broker=broker, alias=account_alias.strip())

    mode = _parse_enum(
        TradingMode,
        payload.get("execution_mode", expected_mode.value),
        field_name="execution_mode",
    )
    snapshot_id = str(payload.get("snapshot_id") or "").strip()
    if not snapshot_id:
        raise ValidationError(ErrorCode.INVALID_INPUT, "snapshot_id is required.")

    source = str(payload.get("source") or f"{mode.value}:{broker.value}").strip()
    effective_date = _parse_date(payload.get("effective_date"), field_name="effective_date")
    if effective_date is None:
        raise ValidationError(ErrorCode.INVALID_INPUT, "effective_date is required.")
    as_of = _parse_datetime(payload.get("as_of"), field_name="as_of", allow_none=True)
    observed_at = _parse_datetime(
        payload.get("observed_at") or payload.get("as_of") or ingested_at,
        field_name="observed_at",
    )
    if observed_at is None:
        raise ValidationError(ErrorCode.INVALID_INPUT, "observed_at is required.")
    ingested_utc = ensure_utc(ingested_at)

    available = bool(payload.get("available", True))
    status = str(payload.get("status", "OK" if available else "UNAVAILABLE")).upper()
    raw_err = payload.get("error_code")
    error_code = _parse_enum(ErrorCode, raw_err, field_name="error_code") if raw_err else None
    error_detail = payload.get("error_detail")

    if not available:
        return AccountSnapshot(
            snapshot_id=snapshot_id,
            account=account,
            available=False,
            status=status,
            error_code=error_code or ErrorCode.BROKER_UNAVAILABLE,
            error_detail=str(error_detail or f"Broker {broker.value} snapshot unavailable."),
            source=source,
            effective_date=effective_date,
            as_of=as_of,
            observed_at=observed_at,
            ingested_at=ingested_utc,
            execution_mode=mode,
            holdings=(),
            positions=(),
            cash=None,
        )

    holdings: list[HoldingSnapshot] = []
    for idx, row in enumerate(payload.get("holdings", [])):
        if not isinstance(row, dict):
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Holding entry #{idx} in {account.key} must be an object.",
            )
        if row.get("instrument_type") in ("FUTURE", "OPTION"):
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Derivative contract found in holdings array for {account.key}; "
                "derivatives must be reported under positions.",
            )
        free_qty = _parse_decimal(row.get("free_quantity", "0"), field_name="free_quantity")
        pledged_qty = _parse_decimal(
            row.get("pledged_quantity", "0"), field_name="pledged_quantity"
        )
        if free_qty is None or pledged_qty is None:
            raise ValidationError(ErrorCode.INVALID_INPUT, "Holding quantities are required.")
        if free_qty < 0 or pledged_qty < 0:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Negative holding quantity in {account.key} for {row.get('holding_id')}.",
            )
        if free_qty == 0 and pledged_qty == 0:
            continue

        # Missing cost basis MUST remain None — never coerce None to 0.
        avg_cost = _parse_decimal(
            row.get("average_cost_inr"),
            field_name="average_cost_inr",
            allow_none=True,
        )
        if avg_cost is not None and avg_cost < 0:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Negative average_cost_inr in {account.key} for {row.get('holding_id')}.",
            )

        venue = _parse_enum(Venue, row.get("venue"), field_name="venue")
        if venue in (Venue.NFO, Venue.BFO):
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Derivatives venue {venue.value} is not valid for cash holdings.",
            )
        holding_id = str(row.get("holding_id") or "").strip()
        raw_inst_id = str(row.get("raw_instrument_id") or "").strip()
        symbol = str(row.get("symbol") or "").strip()
        if not holding_id or not raw_inst_id or not symbol:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Holding entry #{idx} in {account.key} requires holding_id, "
                "raw_instrument_id, and symbol.",
            )

        holdings.append(
            HoldingSnapshot(
                holding_id=holding_id,
                account=account,
                raw_instrument_id=raw_inst_id,
                symbol=symbol,
                venue=venue,
                isin=str(row["isin"]).strip().upper() if row.get("isin") else None,
                free_quantity=free_qty,
                pledged_quantity=pledged_qty,
                quantity_unit=_parse_enum(
                    QuantityUnit,
                    row.get("quantity_unit", QuantityUnit.SHARES.value),
                    field_name="quantity_unit",
                ),
                average_cost_inr=avg_cost,
                source=source,
                effective_date=effective_date,
                observed_at=observed_at,
                ingested_at=ingested_utc,
                execution_mode=mode,
            )
        )

    positions: list[PositionSnapshot] = []
    for idx, row in enumerate(payload.get("positions", [])):
        if not isinstance(row, dict):
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Position entry #{idx} in {account.key} must be an object.",
            )
        qty = _parse_decimal(row.get("quantity"), field_name="quantity")
        if qty is None:
            raise ValidationError(ErrorCode.INVALID_INPUT, "Position quantity is required.")
        if qty == 0:
            continue
        lot_size = int(row.get("lot_size", 1))
        if lot_size < 1:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Invalid lot_size {lot_size} in position #{idx} for {account.key}.",
            )
        pos_id = str(row.get("position_id") or "").strip()
        raw_inst_id = str(row.get("raw_instrument_id") or "").strip()
        symbol = str(row.get("symbol") or "").strip()
        if not pos_id or not raw_inst_id or not symbol:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Position entry #{idx} in {account.key} requires position_id, "
                "raw_instrument_id, and symbol.",
            )

        right_raw = row.get("right")
        positions.append(
            PositionSnapshot(
                position_id=pos_id,
                account=account,
                raw_instrument_id=raw_inst_id,
                symbol=symbol,
                venue=_parse_enum(Venue, row.get("venue"), field_name="venue"),
                instrument_type=_parse_enum(
                    InstrumentType, row.get("instrument_type"), field_name="instrument_type"
                ),
                quantity=qty,
                quantity_unit=_parse_enum(
                    QuantityUnit,
                    row.get("quantity_unit", QuantityUnit.UNITS.value),
                    field_name="quantity_unit",
                ),
                lot_size=lot_size,
                average_price_inr=_parse_decimal(
                    row.get("average_price_inr"),
                    field_name="average_price_inr",
                    allow_none=True,
                ),
                underlying_symbol=row.get("underlying_symbol"),
                expiry=_parse_date(row.get("expiry"), field_name="expiry", allow_none=True),
                strike=_parse_decimal(row.get("strike"), field_name="strike", allow_none=True),
                right=_parse_enum(OptionRight, right_raw, field_name="right")
                if right_raw
                else None,
                source=source,
                effective_date=effective_date,
                observed_at=observed_at,
                ingested_at=ingested_utc,
                execution_mode=mode,
            )
        )

    cash: CashSnapshot | None = None
    raw_cash = payload.get("cash")
    if raw_cash is not None:
        if not isinstance(raw_cash, dict):
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"cash field in {account.key} must be an object.",
            )
        avail_cash = _parse_decimal(
            raw_cash.get("available_cash_inr"), field_name="available_cash_inr"
        )
        util_margin = _parse_decimal(
            raw_cash.get("utilized_margin_inr", "0"), field_name="utilized_margin_inr"
        )
        collat_credit = _parse_decimal(
            raw_cash.get("collateral_credit_inr"),
            field_name="collateral_credit_inr",
            allow_none=True,
        )
        if avail_cash is None or util_margin is None:
            raise ValidationError(ErrorCode.INVALID_INPUT, "Cash fields are required.")
        cash = CashSnapshot(
            cash_id=str(raw_cash.get("cash_id") or f"{account.key}:cash"),
            account=account,
            available_cash_inr=avail_cash,
            utilized_margin_inr=util_margin,
            collateral_credit_inr=collat_credit,
            source=source,
            effective_date=effective_date,
            observed_at=observed_at,
            ingested_at=ingested_utc,
            execution_mode=mode,
        )

    return AccountSnapshot(
        snapshot_id=snapshot_id,
        account=account,
        available=True,
        status=status,
        error_code=error_code,
        error_detail=error_detail,
        source=source,
        effective_date=effective_date,
        as_of=as_of,
        observed_at=observed_at,
        ingested_at=ingested_utc,
        execution_mode=mode,
        holdings=tuple(holdings),
        positions=tuple(positions),
        cash=cash,
    )

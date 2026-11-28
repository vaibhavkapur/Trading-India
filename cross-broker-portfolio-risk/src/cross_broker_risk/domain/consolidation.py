"""M1: turn per-broker snapshots into one consolidated position book.

Holdings, pledged collateral and futures/options are kept as distinct
position kinds. Anything that cannot be resolved is rejected with a reason
instead of being guessed, and each expected account gets a coverage record so
the aggregate can be labelled partial.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from cross_broker_risk.domain.models import (
    AccountCoverage,
    AccountInput,
    AccountRef,
    BrokerSnapshot,
    CoverageStatus,
    Instrument,
    InstrumentType,
    Position,
    PositionKind,
    QuantityUnit,
    RejectedPosition,
    Section,
    TradingMode,
)
from cross_broker_risk.errors import ErrorCode

REQUIRED_SECTIONS = (Section.HOLDINGS, Section.POSITIONS)


@dataclass(frozen=True)
class ConsolidationRules:
    mode: TradingMode
    snapshot_stale_after_seconds: int


@dataclass(frozen=True)
class Consolidation:
    positions: tuple[Position, ...]
    rejected: tuple[RejectedPosition, ...]
    coverage: tuple[AccountCoverage, ...]


def consolidate(
    account_inputs: Sequence[AccountInput],
    instruments: Mapping[str, Instrument],
    valuation_time: datetime,
    rules: ConsolidationRules,
) -> Consolidation:
    positions: list[Position] = []
    rejected: list[RejectedPosition] = []
    coverage: list[AccountCoverage] = []

    for account_input in account_inputs:
        account = account_input.account
        problem = _unusable_reason(account_input, valuation_time, rules)
        if problem is not None:
            code, detail = problem
            coverage.append(_missing(account, code, detail))
            continue

        snapshot = account_input.snapshot
        assert snapshot is not None  # guaranteed by _unusable_reason
        account_positions, account_rejected = _normalise(snapshot, instruments)
        positions.extend(account_positions)
        rejected.extend(account_rejected)

        age = int((valuation_time - snapshot.as_of).total_seconds())
        stale = age > rules.snapshot_stale_after_seconds
        missing_sections = [s for s in REQUIRED_SECTIONS if s not in snapshot.scope]
        partial = snapshot.partial or bool(missing_sections)

        reasons: list[ErrorCode] = []
        details: list[str] = []
        if partial:
            reasons.append(ErrorCode.ACCOUNT_PARTIAL)
            if missing_sections:
                names = ", ".join(s.value for s in missing_sections)
                details.append(f"sections not included: {names}")
            else:
                details.append("source marked the snapshot as partial")
        if stale:
            reasons.append(ErrorCode.SNAPSHOT_STALE)
            details.append(f"snapshot is {age}s old (limit {rules.snapshot_stale_after_seconds}s)")

        coverage.append(
            AccountCoverage(
                account=account,
                status=CoverageStatus.PARTIAL if partial else CoverageStatus.COMPLETE,
                reasons=tuple(reasons),
                detail="; ".join(details),
                sections_included=tuple(s for s in REQUIRED_SECTIONS if s in snapshot.scope),
                snapshot_as_of=snapshot.as_of,
                snapshot_age_seconds=age,
                snapshot_stale=stale,
                position_count=len(account_positions),
                rejected_count=len(account_rejected),
            )
        )

    positions.sort(key=lambda p: p.position_id)
    return Consolidation(tuple(positions), tuple(rejected), tuple(coverage))


def _unusable_reason(
    account_input: AccountInput, valuation_time: datetime, rules: ConsolidationRules
) -> Optional[tuple[ErrorCode, str]]:
    if account_input.failure is not None:
        return account_input.failure.code, account_input.failure.message
    snapshot = account_input.snapshot
    if snapshot is None:
        return ErrorCode.SOURCE_UNAVAILABLE, "no snapshot was supplied for this account"
    if snapshot.account != account_input.account:
        return ErrorCode.INVALID_INPUT, "snapshot belongs to a different account"
    if snapshot.mode is not rules.mode:
        return (
            ErrorCode.CAPABILITY_MISSING,
            f"snapshot mode '{snapshot.mode.value}' is not supported "
            f"while running in '{rules.mode.value}' mode",
        )
    if not snapshot.available:
        return (
            snapshot.error_code or ErrorCode.SOURCE_UNAVAILABLE,
            "broker source reported the account as unavailable",
        )
    if snapshot.as_of > valuation_time:
        return ErrorCode.INVALID_INPUT, "snapshot is dated after the valuation time"
    return None


def _missing(account: AccountRef, code: ErrorCode, detail: str) -> AccountCoverage:
    return AccountCoverage(
        account=account,
        status=CoverageStatus.MISSING,
        reasons=(code,),
        detail=detail,
        sections_included=(),
        snapshot_as_of=None,
        snapshot_age_seconds=None,
        snapshot_stale=False,
        position_count=0,
        rejected_count=0,
    )


def _normalise(
    snapshot: BrokerSnapshot, instruments: Mapping[str, Instrument]
) -> tuple[list[Position], list[RejectedPosition]]:
    positions: list[Position] = []
    rejected: list[RejectedPosition] = []

    def reject(
        section: Section, instrument_id: str, quantity: str, code: ErrorCode, detail: str
    ) -> None:
        rejected.append(
            RejectedPosition(snapshot.account, section, instrument_id, quantity, code, detail)
        )

    def add(instrument: Instrument, underlying: Instrument, kind: PositionKind, qty: int) -> None:
        positions.append(
            Position(
                account=snapshot.account,
                instrument=instrument,
                underlying=underlying,
                kind=kind,
                qty=Decimal(qty),
                multiplier=Decimal(instrument.lot_size),
                source=snapshot.source,
                as_of=snapshot.as_of,
            )
        )

    for holding in snapshot.holdings:
        reported = f"free={holding.free_quantity}, pledged={holding.pledged_quantity}"
        instrument = instruments.get(holding.instrument_id)
        if instrument is None:
            reject(
                Section.HOLDINGS,
                holding.instrument_id,
                reported,
                ErrorCode.UNKNOWN_INSTRUMENT,
                "instrument id is not in the instrument master",
            )
            continue
        if instrument.instrument_type is not InstrumentType.EQUITY:
            reject(
                Section.HOLDINGS,
                holding.instrument_id,
                reported,
                ErrorCode.UNSUPPORTED_INSTRUMENT,
                "holdings must be cash equities",
            )
            continue
        if holding.free_quantity > 0:
            add(instrument, instrument, PositionKind.HOLDING, holding.free_quantity)
        if holding.pledged_quantity > 0:
            add(instrument, instrument, PositionKind.PLEDGED_COLLATERAL, holding.pledged_quantity)

    for line in snapshot.positions:
        if line.quantity == 0:
            continue
        reported = f"{line.quantity} {line.quantity_unit.value}"
        instrument = instruments.get(line.instrument_id)
        if instrument is None:
            reject(
                Section.POSITIONS,
                line.instrument_id,
                reported,
                ErrorCode.UNKNOWN_INSTRUMENT,
                "instrument id is not in the instrument master",
            )
            continue
        if instrument.instrument_type is InstrumentType.EQUITY:
            add(instrument, instrument, PositionKind.CASH_POSITION, line.quantity)
            continue
        if instrument.instrument_type is InstrumentType.INDEX:
            reject(
                Section.POSITIONS,
                line.instrument_id,
                reported,
                ErrorCode.UNSUPPORTED_INSTRUMENT,
                "an index is not a tradable position",
            )
            continue

        lot = instrument.lot_size
        if line.reported_lot_size is not None and line.reported_lot_size != lot:
            reject(
                Section.POSITIONS,
                line.instrument_id,
                reported,
                ErrorCode.MULTIPLIER_MISMATCH,
                f"broker reported lot size {line.reported_lot_size}, instrument master has {lot}",
            )
            continue
        if line.quantity_unit is QuantityUnit.UNITS:
            if line.quantity % lot != 0:
                reject(
                    Section.POSITIONS,
                    line.instrument_id,
                    reported,
                    ErrorCode.LOT_QUANTITY_MISMATCH,
                    f"{line.quantity} units is not a whole number of lots of {lot}",
                )
                continue
            lots = line.quantity // lot
        else:
            lots = line.quantity

        underlying = instruments.get(instrument.underlying_id or "")
        if underlying is None:
            reject(
                Section.POSITIONS,
                line.instrument_id,
                reported,
                ErrorCode.UNKNOWN_INSTRUMENT,
                "underlying is not in the instrument master",
            )
            continue
        kind = (
            PositionKind.FUTURE
            if instrument.instrument_type is InstrumentType.FUTURE
            else PositionKind.OPTION
        )
        add(instrument, underlying, kind, lots)

    return positions, rejected

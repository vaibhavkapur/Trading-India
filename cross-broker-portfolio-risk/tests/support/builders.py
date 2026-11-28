"""Small hand-built universe for unit tests, independent of the fixture files."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Optional

from cross_broker_risk.adapters.option_model import SharedBsmOptionModel
from cross_broker_risk.domain.consolidation import ConsolidationRules
from cross_broker_risk.domain.models import (
    AccountInput,
    AccountRef,
    BrokerSnapshot,
    HoldingLine,
    Instrument,
    InstrumentType,
    NetPositionLine,
    OptionRight,
    Position,
    PositionKind,
    QuantityUnit,
    Quote,
    Section,
    TradingMode,
)
from cross_broker_risk.domain.valuation import ValuationRules

NOW = datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)
EXPIRY = date(2026, 12, 29)
LATER_EXPIRY = date(2027, 1, 28)

VALUATION_RULES = ValuationRules(
    quote_stale_after_seconds=120,
    risk_free_rate=Decimal("0.065"),
    expiry_time_ist=time(15, 30),
)
CONSOLIDATION_RULES = ConsolidationRules(TradingMode.FIXTURE, snapshot_stale_after_seconds=300)
MODEL = SharedBsmOptionModel()

ZR = AccountRef("zerodha", "zr-main")
UX = AccountRef("upstox", "ux-main")

ALPHA_NSE = Instrument(
    "NSE:EQ:ALPHA", "NSE", "NSE_EQ", InstrumentType.EQUITY, "ALPHA", 1, isin="INE0ALPHA011"
)
ALPHA_BSE = Instrument(
    "BSE:EQ:ALPHA", "BSE", "BSE_EQ", InstrumentType.EQUITY, "ALPHA", 1, isin="INE0ALPHA011"
)
BETA = Instrument(
    "NSE:EQ:BETA", "NSE", "NSE_EQ", InstrumentType.EQUITY, "BETA", 1, isin="INE0BETAA011"
)
IDX = Instrument("NSE:IDX:IDX50", "NSE", "NSE_INDEX", InstrumentType.INDEX, "IDX50", 1)
FUT_NEAR = Instrument(
    "NSE:FUT:IDX50:2026-12-29",
    "NSE",
    "NSE_FO",
    InstrumentType.FUTURE,
    "IDX50",
    50,
    underlying_id=IDX.instrument_id,
    expiry=EXPIRY,
)
FUT_FAR = Instrument(
    "NSE:FUT:IDX50:2027-01-28",
    "NSE",
    "NSE_FO",
    InstrumentType.FUTURE,
    "IDX50",
    50,
    underlying_id=IDX.instrument_id,
    expiry=LATER_EXPIRY,
)
CALL = Instrument(
    "NSE:OPT:IDX50:2026-12-29:24500:CE",
    "NSE",
    "NSE_FO",
    InstrumentType.OPTION,
    "IDX50",
    50,
    underlying_id=IDX.instrument_id,
    expiry=EXPIRY,
    strike=Decimal("24500"),
    right=OptionRight.CALL,
)
PUT = Instrument(
    "NSE:OPT:IDX50:2026-12-29:23500:PE",
    "NSE",
    "NSE_FO",
    InstrumentType.OPTION,
    "IDX50",
    50,
    underlying_id=IDX.instrument_id,
    expiry=EXPIRY,
    strike=Decimal("23500"),
    right=OptionRight.PUT,
)

UNIVERSE = {
    i.instrument_id: i for i in (ALPHA_NSE, ALPHA_BSE, BETA, IDX, FUT_NEAR, FUT_FAR, CALL, PUT)
}
SECTORS = {"EQ:INE0ALPHA011": "FINANCIALS", "EQ:INE0BETAA011": "ENERGY", "IDX:IDX50": "INDEX"}


def quote(
    instrument: Instrument,
    last: Optional[str] = "100.00",
    bid: Optional[str] = None,
    ask: Optional[str] = None,
    age_seconds: int = 5,
    with_exchange_ts: bool = True,
) -> Quote:
    observed = NOW - timedelta(seconds=age_seconds)
    return Quote(
        instrument_id=instrument.instrument_id,
        last=None if last is None else Decimal(last),
        bid=None if bid is None else Decimal(bid),
        ask=None if ask is None else Decimal(ask),
        exchange_ts=observed if with_exchange_ts else None,
        receive_ts=observed,
        source="test",
    )


def quotes(*items: Quote) -> dict[str, Quote]:
    return {q.instrument_id: q for q in items}


DEFAULT_QUOTES = quotes(
    quote(ALPHA_NSE, "1500.00", "1499.50", "1500.50"),
    quote(ALPHA_BSE, "1499.00", "1498.00", "1500.00"),
    quote(BETA, "800.00"),
    quote(IDX, "24000.00"),
    quote(FUT_NEAR, "24100.00", "24099.00", "24101.00"),
    quote(FUT_FAR, "24220.00", "24218.00", "24222.00"),
    quote(CALL, "210.00", "209.00", "211.00"),
    quote(PUT, "150.00", "149.00", "151.00"),
)


def holding(instrument: Instrument, free: int, pledged: int = 0) -> HoldingLine:
    return HoldingLine(instrument.instrument_id, free, pledged)


def net(
    instrument: Instrument,
    quantity: int,
    unit: QuantityUnit = QuantityUnit.LOTS,
    reported_lot_size: Optional[int] = None,
) -> NetPositionLine:
    return NetPositionLine(instrument.instrument_id, quantity, unit, reported_lot_size)


def snapshot(
    account: AccountRef = ZR,
    holdings: tuple[HoldingLine, ...] = (),
    positions: tuple[NetPositionLine, ...] = (),
    *,
    age_seconds: int = 30,
    available: bool = True,
    error_code=None,
    scope: frozenset = frozenset({Section.HOLDINGS, Section.POSITIONS}),
    partial: bool = False,
    mode: TradingMode = TradingMode.FIXTURE,
) -> BrokerSnapshot:
    as_of = NOW - timedelta(seconds=age_seconds)
    return BrokerSnapshot(
        snapshot_id=f"{account.key}-test",
        account=account,
        source="test",
        mode=mode,
        as_of=as_of,
        ingested_at=as_of,
        available=available,
        error_code=error_code,
        scope=scope,
        partial=partial,
        holdings=holdings,
        positions=positions,
    )


def account_input(snap: BrokerSnapshot) -> AccountInput:
    return AccountInput(snap.account, snapshot=snap)


def position(
    instrument: Instrument,
    qty: int,
    account: AccountRef = ZR,
    kind: Optional[PositionKind] = None,
) -> Position:
    if kind is None:
        kind = {
            InstrumentType.EQUITY: PositionKind.HOLDING,
            InstrumentType.FUTURE: PositionKind.FUTURE,
            InstrumentType.OPTION: PositionKind.OPTION,
        }[instrument.instrument_type]
    underlying = UNIVERSE[instrument.underlying_id] if instrument.underlying_id else instrument
    return Position(
        account=account,
        instrument=instrument,
        underlying=underlying,
        kind=kind,
        qty=Decimal(qty),
        multiplier=Decimal(instrument.lot_size),
        source="test",
        as_of=NOW,
    )

"""Versioned data contracts.

``Bar``, ``CorporateAction``, ``Signal``, ``SimOrder``, ``Fill`` and ``BacktestRun`` are
the contracts named in the plan. ``Instrument`` and ``ChargeBreakdown`` are local fixture
versions of contracts owned by the instrument master and the tax and cost engine, which
are not built yet.

Conventions that hold for every contract:

* money is an integer in units of 10^-4 INR (fields ending ``_e4``); quantities are
  whole shares;
* a value that is not known is ``None``, never zero;
* timestamps are UTC; ``as_of`` says what moment a record describes and ``available_at``
  says when a consumer could first have known it;
* every record carries the schema version it was written under.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from .._version import SCHEMA_VERSION
from ..errors import BacktestError, ErrorCode, invalid, require
from .money import fmt_e4, to_e4
from .timeutil import fmt_ts, parse_date, parse_ts


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class ActionType(str, Enum):
    SPLIT = "SPLIT"
    BONUS = "BONUS"
    DIVIDEND = "DIVIDEND"
    DELISTING = "DELISTING"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class FillPolicy(str, Enum):
    NEXT_OPEN = "next_open"
    NEXT_CLOSE = "next_close"
    NEXT_OHLC4 = "next_ohlc4"


class OrderStatus(str, Enum):
    WORKING = "WORKING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


SUPPORTED_EXCHANGES = ("NSE", "BSE")
SUPPORTED_SEGMENTS = ("EQ",)
RATIO_ACTIONS = (ActionType.SPLIT, ActionType.BONUS)


def check_schema_version(data: Mapping[str, Any], what: str) -> None:
    """Refuse a record whose declared schema version this build does not read."""
    found = data.get("schema_version")
    if found != SCHEMA_VERSION:
        raise BacktestError(
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"{what} has schema_version {found!r}; this build reads {SCHEMA_VERSION!r}",
            found=found,
            expected=SCHEMA_VERSION,
        )


def _field(data: Mapping[str, Any], name: str, what: str) -> Any:
    if name not in data:
        raise invalid(f"{what} is missing field {name!r}", field=name)
    return data[name]


def _positive_int(value: Any, what: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise invalid(f"{what} must be an integer >= {minimum}", value=repr(value))
    return value


# -- instruments ------------------------------------------------------------------


@dataclass(frozen=True)
class Instrument:
    """A listed cash equity, identified by an ID that survives symbol changes.

    ``delisted_on`` is the first date on which the instrument no longer trades. A delisted
    instrument stays in the master forever: history must be able to name it.
    """

    instrument_id: str
    exchange: str
    segment: str
    symbol: str
    series: str
    tick_size_e4: int
    lot_size: int
    listed_from: date
    source: str
    isin: str | None = None
    delisted_on: date | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        require(bool(self.instrument_id), "instrument_id is empty")
        require(bool(self.symbol), "instrument symbol is empty", instrument_id=self.instrument_id)
        require(
            self.exchange in SUPPORTED_EXCHANGES,
            "unknown exchange",
            instrument_id=self.instrument_id,
            exchange=self.exchange,
        )
        if self.segment not in SUPPORTED_SEGMENTS:
            raise BacktestError(
                ErrorCode.MISSING_CAPABILITY,
                f"segment {self.segment!r} is not supported; only cash equities (EQ) are",
                instrument_id=self.instrument_id,
                segment=self.segment,
            )
        _positive_int(self.tick_size_e4, f"tick size of {self.instrument_id}")
        _positive_int(self.lot_size, f"lot size of {self.instrument_id}")
        if self.delisted_on is not None:
            require(
                self.delisted_on > self.listed_from,
                "instrument is delisted on or before its listing date",
                instrument_id=self.instrument_id,
            )

    def is_listed(self, day: date) -> bool:
        """True while the instrument trades: listed, and not yet delisted."""
        return self.listed_from <= day and (self.delisted_on is None or day < self.delisted_on)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "instrument_id": self.instrument_id,
            "exchange": self.exchange,
            "segment": self.segment,
            "symbol": self.symbol,
            "series": self.series,
            "isin": self.isin,
            "tick_size": fmt_e4(self.tick_size_e4),
            "lot_size": self.lot_size,
            "listed_from": self.listed_from.isoformat(),
            "delisted_on": self.delisted_on.isoformat() if self.delisted_on else None,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Instrument:
        what = "instrument"
        check_schema_version(data, what)
        delisted = data.get("delisted_on")
        return cls(
            instrument_id=str(_field(data, "instrument_id", what)),
            exchange=str(_field(data, "exchange", what)),
            segment=str(_field(data, "segment", what)),
            symbol=str(_field(data, "symbol", what)),
            series=str(_field(data, "series", what)),
            isin=None if data.get("isin") is None else str(data["isin"]),
            tick_size_e4=to_e4(_field(data, "tick_size", what), "tick_size"),
            lot_size=_positive_int(_field(data, "lot_size", what), "lot_size"),
            listed_from=parse_date(_field(data, "listed_from", what), "listed_from"),
            delisted_on=None if delisted is None else parse_date(delisted, "delisted_on"),
            source=str(_field(data, "source", what)),
        )


# -- market data ------------------------------------------------------------------


@dataclass(frozen=True)
class Bar:
    """One session's OHLCV for one instrument, as traded (never adjusted).

    ``as_of`` is the instant the bar describes, the session close. ``available_at`` is
    when the bar, or this revision of it, could first have been known. A correction is a
    new revision of the same ``(instrument_id, session_date)`` with a later
    ``available_at``; the earlier revision is kept.
    """

    instrument_id: str
    session_date: date
    open_e4: int
    high_e4: int
    low_e4: int
    close_e4: int
    volume: int
    as_of: datetime
    available_at: datetime
    source: str
    revision: int = 0
    ingested_at: datetime | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        where = {"instrument_id": self.instrument_id, "session_date": self.session_date.isoformat()}
        for name in ("open_e4", "high_e4", "low_e4", "close_e4"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise invalid(f"bar {name} must be a positive integer", value=repr(value), **where)
        if isinstance(self.volume, bool) or not isinstance(self.volume, int) or self.volume < 0:
            raise invalid("bar volume must be a non-negative integer", **where)
        require(
            self.high_e4 >= max(self.open_e4, self.close_e4)
            and self.low_e4 <= min(self.open_e4, self.close_e4),
            "bar high/low do not contain its open and close",
            **where,
        )
        require(self.revision >= 0, "bar revision is negative", **where)
        require(
            self.available_at >= self.as_of,
            "bar claims to be available before the moment it describes",
            as_of=fmt_ts(self.as_of),
            available_at=fmt_ts(self.available_at),
            **where,
        )

    @property
    def bar_id(self) -> str:
        return f"{self.instrument_id}|{self.session_date.isoformat()}|r{self.revision}"

    def to_row(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "session_date": self.session_date.isoformat(),
            "revision": self.revision,
            "open_e4": self.open_e4,
            "high_e4": self.high_e4,
            "low_e4": self.low_e4,
            "close_e4": self.close_e4,
            "volume": self.volume,
            "as_of": fmt_ts(self.as_of),
            "available_at": fmt_ts(self.available_at),
            "ingested_at": fmt_ts(self.ingested_at) if self.ingested_at else None,
            "source": self.source,
            "schema_version": self.schema_version,
        }


@dataclass(frozen=True)
class BenchmarkPoint:
    session_date: date
    level_e4: int
    as_of: datetime
    available_at: datetime

    def __post_init__(self) -> None:
        require(self.level_e4 > 0, "benchmark level must be positive")
        require(
            self.available_at >= self.as_of,
            "benchmark level claims to be available before the moment it describes",
            session_date=self.session_date.isoformat(),
        )

    def to_row(self) -> dict[str, Any]:
        return {
            "session_date": self.session_date.isoformat(),
            "level_e4": self.level_e4,
            "as_of": fmt_ts(self.as_of),
            "available_at": fmt_ts(self.available_at),
        }


@dataclass(frozen=True)
class Benchmark:
    """A reference series. ``kind`` records what it measures, e.g. a price index."""

    benchmark_id: str
    name: str
    kind: str
    source: str
    points: tuple[BenchmarkPoint, ...]
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        require(bool(self.benchmark_id), "benchmark_id is empty")
        dates = [point.session_date for point in self.points]
        require(dates == sorted(set(dates)), "benchmark points are unordered or duplicated")

    def describe(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "benchmark_id": self.benchmark_id,
            "name": self.name,
            "kind": self.kind,
            "source": self.source,
        }


# -- corporate actions ------------------------------------------------------------


@dataclass(frozen=True)
class CorporateAction:
    """A split, bonus issue, cash dividend or delisting.

    ``ex_date`` is the first session on which the action is in effect. For a split or a
    bonus, a holder of ``ratio_den`` shares holds ``ratio_num`` afterwards. For a
    delisting, ``terminal_value_e4`` is what a holder received per share, or None when
    that is not known.
    """

    action_id: str
    instrument_id: str
    action_type: ActionType
    ex_date: date
    available_at: datetime
    source: str
    ratio_num: int | None = None
    ratio_den: int | None = None
    cash_amount_e4: int | None = None
    pay_date: date | None = None
    terminal_value_e4: int | None = None
    reason: str | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        where = {"action_id": self.action_id}
        require(bool(self.action_id), "corporate action has no action_id")
        require(bool(self.instrument_id), "corporate action has no instrument_id", **where)
        kind = self.action_type
        if kind in RATIO_ACTIONS:
            num = _positive_int(self.ratio_num, f"ratio_num of {self.action_id}")
            den = _positive_int(self.ratio_den, f"ratio_den of {self.action_id}")
            require(num != den, "a 1:1 ratio changes nothing", **where)
            if kind is ActionType.BONUS:
                require(num > den, "a bonus issue must increase the share count", **where)
            require(
                self.cash_amount_e4 is None and self.terminal_value_e4 is None,
                f"{kind.value} carries a cash field it has no use for",
                **where,
            )
        elif kind is ActionType.DIVIDEND:
            _positive_int(self.cash_amount_e4, f"cash_amount of {self.action_id}")
            require(
                self.pay_date is None or self.pay_date >= self.ex_date,
                "dividend pay_date is before its ex_date",
                **where,
            )
            require(
                self.ratio_num is None and self.ratio_den is None,
                "a dividend carries a ratio it has no use for",
                **where,
            )
        elif kind is ActionType.DELISTING:
            if self.terminal_value_e4 is not None:
                _positive_int(
                    self.terminal_value_e4, f"terminal_value of {self.action_id}", minimum=0
                )
            require(
                self.ratio_num is None and self.cash_amount_e4 is None,
                "a delisting carries a ratio or dividend field it has no use for",
                **where,
            )
        else:  # pragma: no cover - the enum is closed
            raise invalid("unknown corporate action type", **where)

    def to_dict(self) -> dict[str, Any]:
        def money(value: int | None) -> str | None:
            return None if value is None else fmt_e4(value)

        return {
            "schema_version": self.schema_version,
            "action_id": self.action_id,
            "instrument_id": self.instrument_id,
            "action_type": self.action_type.value,
            "ex_date": self.ex_date.isoformat(),
            "available_at": fmt_ts(self.available_at),
            "ratio_num": self.ratio_num,
            "ratio_den": self.ratio_den,
            "cash_amount": money(self.cash_amount_e4),
            "pay_date": self.pay_date.isoformat() if self.pay_date else None,
            "terminal_value": money(self.terminal_value_e4),
            "reason": self.reason,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CorporateAction:
        what = "corporate action"
        check_schema_version(data, what)
        raw_type = str(_field(data, "action_type", what))
        try:
            action_type = ActionType(raw_type)
        except ValueError:
            raise BacktestError(
                ErrorCode.MISSING_CAPABILITY,
                f"corporate action type {raw_type!r} is not supported",
                action_id=data.get("action_id"),
                supported=[item.value for item in ActionType],
            ) from None

        def money(name: str) -> int | None:
            value = data.get(name)
            return None if value is None else to_e4(value, name)

        pay_date = data.get("pay_date")
        return cls(
            action_id=str(_field(data, "action_id", what)),
            instrument_id=str(_field(data, "instrument_id", what)),
            action_type=action_type,
            ex_date=parse_date(_field(data, "ex_date", what), "ex_date"),
            available_at=parse_ts(_field(data, "available_at", what), "available_at"),
            source=str(_field(data, "source", what)),
            ratio_num=data.get("ratio_num"),
            ratio_den=data.get("ratio_den"),
            cash_amount_e4=money("cash_amount"),
            pay_date=None if pay_date is None else parse_date(pay_date, "pay_date"),
            terminal_value_e4=money("terminal_value"),
            reason=None if data.get("reason") is None else str(data["reason"]),
        )


# -- costs ------------------------------------------------------------------------


@dataclass(frozen=True)
class ChargeBreakdown:
    """Every charge on one fill, by component, plus the schedule that produced them."""

    schedule_id: str
    brokerage_e4: int = 0
    stt_e4: int = 0
    exchange_txn_e4: int = 0
    sebi_e4: int = 0
    stamp_duty_e4: int = 0
    gst_e4: int = 0

    COMPONENTS = ("brokerage", "stt", "exchange_txn", "sebi", "stamp_duty", "gst")

    @property
    def total_e4(self) -> int:
        return (
            self.brokerage_e4
            + self.stt_e4
            + self.exchange_txn_e4
            + self.sebi_e4
            + self.stamp_duty_e4
            + self.gst_e4
        )

    def to_row(self) -> dict[str, Any]:
        row: dict[str, Any] = {"schedule_id": self.schedule_id}
        for name in self.COMPONENTS:
            row[f"{name}_e4"] = getattr(self, f"{name}_e4")
        row["total_e4"] = self.total_e4
        return row


# -- signals, orders, fills -------------------------------------------------------


@dataclass(frozen=True)
class Signal:
    """What a strategy wants to hold, decided at ``decided_at`` from data visible then.

    Exactly one of ``target_weight`` (a fraction of equity) and ``target_qty`` (shares)
    is set.
    """

    signal_id: str
    strategy_id: str
    instrument_id: str
    decided_at: datetime
    decided_session: date
    target_weight: Decimal | None = None
    target_qty: int | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        require(
            (self.target_weight is None) != (self.target_qty is None),
            "a signal sets exactly one of target_weight and target_qty",
            signal_id=self.signal_id,
        )

    def to_row(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "strategy_id": self.strategy_id,
            "instrument_id": self.instrument_id,
            "decided_at": fmt_ts(self.decided_at),
            "decided_session": self.decided_session.isoformat(),
            "target_weight": None if self.target_weight is None else str(self.target_weight),
            "target_qty": self.target_qty,
        }


@dataclass(frozen=True)
class SimOrder:
    """A simulated order. It can never leave the process.

    ``eligible_session`` is the first session whose bar may fill it, which is always
    later than ``decided_session``. ``decision_price_e4`` is the last close the strategy
    could see when it decided.
    """

    order_id: str
    signal_id: str
    instrument_id: str
    side: Side
    qty: int
    order_type: OrderType
    fill_policy: FillPolicy
    decided_at: datetime
    decided_session: date
    eligible_session: date
    expires_session: date
    decision_price_e4: int
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        where = {"order_id": self.order_id}
        _positive_int(self.qty, f"quantity of order {self.order_id}")
        if self.order_type is not OrderType.MARKET:
            raise BacktestError(
                ErrorCode.MISSING_CAPABILITY,
                f"{self.order_type.value} orders are not supported; only MARKET orders are",
                **where,
            )
        if self.eligible_session <= self.decided_session:
            raise BacktestError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                "an order may not be filled by the session it was decided in",
                decided_session=self.decided_session.isoformat(),
                eligible_session=self.eligible_session.isoformat(),
                **where,
            )
        require(
            self.expires_session >= self.eligible_session,
            "order expires before it becomes eligible",
            **where,
        )


@dataclass(frozen=True)
class Fill:
    """One execution of part or all of an order against one session's bar."""

    fill_id: str
    order_id: str
    instrument_id: str
    side: Side
    qty: int
    price_e4: int
    reference_price_e4: int
    charges: ChargeBreakdown
    session_date: date
    filled_at: datetime
    fill_policy: FillPolicy
    bar_id: str
    schema_version: str = SCHEMA_VERSION

    @property
    def notional_e4(self) -> int:
        return self.qty * self.price_e4

    @property
    def slippage_e4(self) -> int:
        """Money lost to the gap between the reference price and the fill price."""
        gap = self.price_e4 - self.reference_price_e4
        return self.qty * (gap if self.side is Side.BUY else -gap)

    def to_row(self) -> dict[str, Any]:
        row = {
            "fill_id": self.fill_id,
            "order_id": self.order_id,
            "instrument_id": self.instrument_id,
            "side": self.side.value,
            "qty": self.qty,
            "price_e4": self.price_e4,
            "reference_price_e4": self.reference_price_e4,
            "notional_e4": self.notional_e4,
            "slippage_e4": self.slippage_e4,
            "session_date": self.session_date.isoformat(),
            "filled_at": fmt_ts(self.filled_at),
            "fill_policy": self.fill_policy.value,
            "bar_id": self.bar_id,
        }
        charges = self.charges.to_row()
        row["fee_schedule_id"] = charges.pop("schedule_id")
        for name, value in charges.items():
            row[f"charge_{name}"] = value
        return row


# -- runs -------------------------------------------------------------------------


@dataclass(frozen=True)
class BacktestRun:
    """The identity of a run: enough to reproduce it and to recognise its output."""

    run_id: str
    seed: int
    manifest: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION

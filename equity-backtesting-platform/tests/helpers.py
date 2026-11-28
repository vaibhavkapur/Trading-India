"""Small hand-built datasets for tests.

Prices here are chosen so that expected values can be worked out by hand. One share
price unit is 0.0001 INR, so ``P(100)`` is 100.0000 INR.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from typing import Any

from equity_backtest.domain.calendar import TradingCalendar
from equity_backtest.domain.contracts import (
    ActionType,
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Instrument,
    Side,
)
from equity_backtest.domain.costs import FeeSchedule, FeeScheduleBook, RateComponent
from equity_backtest.domain.dataset import Dataset
from equity_backtest.services.config import BacktestConfig, ExecutionSettings
from equity_backtest.services.results import BacktestResult
from equity_backtest.services.simulator import run_backtest
from equity_backtest.strategy import DecisionContext, Strategy, Target, Targets

SOURCE = "test-fixture"
A, B, C = "T-EQ-A", "T-EQ-B", "T-EQ-C"
BOTH = frozenset({Side.BUY, Side.SELL})


def P(rupees: int | str) -> int:
    """Rupees to integer price units."""
    return int(Fraction(str(rupees)) * 10_000)


def d(day: int, month: int = 1) -> date:
    """A date in 2024. January 1st 2024 is a Monday."""
    return date(2024, month, day)


def calendar(
    start: date = date(2024, 1, 1),
    end: date = date(2024, 12, 31),
    holidays: Mapping[date, str] | None = None,
) -> TradingCalendar:
    return TradingCalendar(
        calendar_id="TEST-CAL",
        version="test-v1",
        exchange="NSE",
        source=SOURCE,
        valid_from=start,
        valid_to=end,
        holidays=dict(holidays or {}),
        open_time=time(9, 15),
        close_time=time(15, 30),
    )


def instrument(
    instrument_id: str = A,
    *,
    exchange: str = "NSE",
    listed_from: date = date(2024, 1, 1),
    delisted_on: date | None = None,
    tick_e4: int = 500,
    lot_size: int = 1,
) -> Instrument:
    return Instrument(
        instrument_id=instrument_id,
        exchange=exchange,
        segment="EQ",
        symbol=instrument_id.replace("-", ""),
        series="EQ",
        tick_size_e4=tick_e4,
        lot_size=lot_size,
        listed_from=listed_from,
        delisted_on=delisted_on,
        source=SOURCE,
    )


def bar(
    cal: TradingCalendar,
    instrument_id: str,
    day: date,
    open_: int | str,
    close: int | str | None = None,
    *,
    high: int | str | None = None,
    low: int | str | None = None,
    volume: int = 1_000_000,
    revision: int = 0,
    available_at: datetime | None = None,
) -> Bar:
    """A bar in rupees. With only ``open_`` given, the bar is flat at that price."""
    o = P(open_)
    c = P(close) if close is not None else o
    h = P(high) if high is not None else max(o, c)
    lo = P(low) if low is not None else min(o, c)
    as_of = cal.close_utc(day)
    return Bar(
        instrument_id=instrument_id,
        session_date=day,
        open_e4=o,
        high_e4=h,
        low_e4=lo,
        close_e4=c,
        volume=volume,
        as_of=as_of,
        available_at=available_at or as_of + timedelta(minutes=10),
        source=SOURCE,
        revision=revision,
    )


def flat_bars(
    cal: TradingCalendar,
    instrument_id: str,
    sessions: Iterable[date],
    price: int | str,
    *,
    volume: int = 1_000_000,
) -> list[Bar]:
    return [bar(cal, instrument_id, day, price, volume=volume) for day in sessions]


def fee_schedule(
    schedule_id: str = "TEST-NSE-DELIVERY",
    *,
    exchange: str = "NSE",
    effective_from: date = date(2024, 1, 1),
    effective_to: date | None = None,
    stt_bps: str = "10",
    stamp_bps: str = "1.5",
    exchange_bps: str = "0.3",
    sebi_bps: str = "0.01",
    brokerage_bps: str = "0",
    verified: bool = False,
) -> FeeSchedule:
    """Round numbers that are easy to check by hand. They are not real rates."""

    def component(name: str, rate_bps: str, sides: frozenset = BOTH) -> RateComponent:
        return RateComponent(name=name, rate=Fraction(rate_bps) / 10_000, sides=sides)

    return FeeSchedule(
        schedule_id=schedule_id,
        broker="TEST-BROKER",
        exchange=exchange,
        segment="EQ",
        product="DELIVERY",
        effective_from=effective_from,
        effective_to=effective_to,
        source=SOURCE,
        verified=verified,
        components={
            "brokerage": component("brokerage", brokerage_bps),
            "stt": component("stt", stt_bps),
            "exchange_txn": component("exchange_txn", exchange_bps),
            "sebi": component("sebi", sebi_bps),
            "stamp_duty": component("stamp_duty", stamp_bps, frozenset({Side.BUY})),
        },
        gst_rate=Fraction(18, 100),
        gst_base=("brokerage", "exchange_txn", "sebi"),
        rounding_quantum_e4=100,
        rounding_mode="half_up",
    )


def action(
    cal: TradingCalendar,
    instrument_id: str,
    kind: ActionType,
    ex_date: date,
    *,
    available_at: datetime | None = None,
    **fields: Any,
) -> CorporateAction:
    """A corporate action announced a week ahead unless ``available_at`` says otherwise."""
    return CorporateAction(
        action_id=f"CA-{instrument_id}-{kind.value}-{ex_date.isoformat()}",
        instrument_id=instrument_id,
        action_type=kind,
        ex_date=ex_date,
        available_at=available_at or cal.close_utc(ex_date) - timedelta(days=7),
        source=SOURCE,
        **fields,
    )


def benchmark(cal: TradingCalendar, levels: Mapping[date, int | str]) -> Benchmark:
    return Benchmark(
        benchmark_id="TEST-INDEX",
        name="Test index",
        kind="price_index",
        source=SOURCE,
        points=tuple(
            BenchmarkPoint(
                session_date=day,
                level_e4=P(levels[day]),
                as_of=cal.close_utc(day),
                available_at=cal.close_utc(day) + timedelta(minutes=10),
            )
            for day in sorted(levels)
        ),
    )


def dataset(
    cal: TradingCalendar,
    instruments: Sequence[Instrument],
    bars: Iterable[Bar],
    *,
    actions: Iterable[CorporateAction] = (),
    schedules: Sequence[FeeSchedule] | None = None,
    bench: Benchmark | None = None,
) -> Dataset:
    return Dataset.build(
        dataset_id="test-dataset",
        source=SOURCE,
        calendar=cal,
        instruments=instruments,
        bars=bars,
        corporate_actions=actions,
        fee_schedules=FeeScheduleBook([fee_schedule()] if schedules is None else schedules),
        benchmark=bench,
    )


def config(
    start: date,
    end: date,
    *,
    cash: int | str = 1_000_000,
    strategy_name: str = "scripted",
    cost_model: str = "zero",
    seed: int = 1,
    delisting_unknown_value: str = "freeze",
    max_data_age_sessions: int = 5,
    **execution: Any,
) -> BacktestConfig:
    """Zero costs and zero slippage unless a test asks for them."""
    return BacktestConfig(
        start_date=start,
        end_date=end,
        initial_cash_e4=P(cash),
        strategy_name=strategy_name,
        seed=seed,
        execution=ExecutionSettings(**execution),
        cost_model=cost_model,
        delisting_unknown_value=delisting_unknown_value,
        max_data_age_sessions=max_data_age_sessions,
    )


class Scripted(Strategy):
    """Targets by decision date. A date that is not in the script changes nothing.

    Every context it is shown is kept, so a test can inspect exactly what was visible.
    """

    strategy_id = "scripted"

    def __init__(
        self, script: Mapping[date, Mapping[str, Any]], watch: Sequence[str] = (A, B, C)
    ) -> None:
        super().__init__(script=sorted(day.isoformat() for day in script))
        self._script = dict(script)
        self._watch = tuple(watch)
        self.seen: dict[date, dict[str, Any]] = {}

    def on_decision(self, ctx: DecisionContext) -> Targets:
        self.seen[ctx.session_date] = {
            "now": ctx.now,
            "tradable": ctx.tradable(),
            "positions": ctx.positions(),
            "cash_e4": ctx.cash_e4,
            "equity_e4": ctx.equity_e4,
            "history": {iid: ctx.history(iid) for iid in self._watch},
            "raw_history": {iid: ctx.history(iid, adjusted=False) for iid in self._watch},
        }
        return self._script.get(ctx.session_date)

    def closes(self, day: date, instrument_id: str, raw: bool = False) -> list[int]:
        """Closing prices visible at the decision on ``day``, oldest first."""
        key = "raw_history" if raw else "history"
        return [item.close_e4 for item in self.seen[day][key][instrument_id]]

    def sessions_seen(self, day: date, instrument_id: str) -> list[date]:
        return [item.session_date for item in self.seen[day]["history"][instrument_id]]


def qty(shares: int) -> Target:
    return Target(qty=shares)


def run(data: Dataset, strategy: Strategy, cfg: BacktestConfig) -> BacktestResult:
    return run_backtest(data, strategy, cfg)


def fills_of(result: BacktestResult) -> list[tuple[str, str, str, int, int]]:
    """(session, instrument, side, qty, price) for every fill, in order."""
    return [
        (f.session_date.isoformat(), f.instrument_id, f.side.value, f.qty, f.price_e4)
        for f in result.fills
    ]


def equity_by_day(result: BacktestResult) -> dict[date, int]:
    return {snapshot.session_date: snapshot.equity_e4 for snapshot in result.snapshots}

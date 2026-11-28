"""Seeded synthetic Indian-market fixtures.

Everything this module produces is invented: instruments, prices, volumes, corporate
actions, the benchmark, the holiday list and the fee rates. The generator uses integer
arithmetic only, so a given spec produces the same dataset, and the same content hash, on
every machine.

The data is shaped to exercise the platform rather than to resemble any real security.
With the default eight instruments it contains a split, a bonus issue, dividends, an
instrument listed part-way through, a suspension, a delisting, a corrected bar, and bars
published too late for the same evening's decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from typing import Any

from ..domain.calendar import TradingCalendar
from ..domain.contracts import (
    ActionType,
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Instrument,
)
from ..domain.costs import FeeSchedule, FeeScheduleBook
from ..domain.dataset import Dataset
from ..domain.money import div_half_even, round_to_tick
from ..domain.rng import derive_rng
from ..domain.timeutil import ist_to_utc
from ..errors import BacktestError, ErrorCode

GENERATOR = "equity_backtest.adapters.synthetic"
GENERATOR_VERSION = 1
SOURCE = "synthetic-fixture"
TICK_E4 = 500  # 0.05 INR
PUBLICATION_DELAY = timedelta(minutes=10)
BENCHMARK_BASE_E4 = 1_000 * 10_000

_NAMES = ("ALPHA", "BETA", "GAMMA", "DELTA", "EPSILON", "ZETA", "ETA", "THETA")
# Dates that are national holidays every year. The list is illustrative and is not an
# exchange holiday calendar: festival closures, which move each year, are left out.
_FIXED_HOLIDAYS = (
    (1, 26, "Republic Day"),
    (8, 15, "Independence Day"),
    (10, 2, "Gandhi Jayanti"),
    (12, 25, "Christmas"),
)


@dataclass(frozen=True)
class SyntheticSpec:
    seed: int = 7
    start: date = date(2023, 1, 2)
    end: date = date(2024, 12, 31)
    instruments: int = 8
    events: bool = True

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise BacktestError(ErrorCode.CONFIG_INVALID, "synthetic spec starts after it ends")
        if self.instruments < 1:
            raise BacktestError(ErrorCode.CONFIG_INVALID, "synthetic spec needs an instrument")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or self.seed < 0:
            raise BacktestError(ErrorCode.CONFIG_INVALID, "seed must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "instruments": self.instruments,
            "events": self.events,
        }


def build_calendar(start: date, end: date) -> TradingCalendar:
    valid_from, valid_to = date(start.year, 1, 1), date(end.year, 12, 31)
    holidays = {}
    for year in range(start.year, end.year + 1):
        for month, day, name in _FIXED_HOLIDAYS:
            holidays[date(year, month, day)] = name
    return TradingCalendar(
        calendar_id="FIXTURE-IN-EQUITY",
        version=f"fixture-{valid_from.year}-{valid_to.year}-v1",
        exchange="NSE/BSE cash equity (fixture)",
        source=f"{SOURCE}; illustrative fixed-date holidays only, not an exchange list",
        valid_from=valid_from,
        valid_to=valid_to,
        holidays=holidays,
        open_time=time(9, 15),
        close_time=time(15, 30),
    )


def build_fee_schedules(calendar: TradingCalendar) -> FeeScheduleBook:
    """Illustrative delivery charges with one rate change, to exercise effective dating.

    The rates are placeholders shaped like a discount-broker delivery tariff. They have
    not been checked against any broker, exchange or statutory source and are marked
    ``verified: false``.
    """
    years = list(range(calendar.valid_from.year, calendar.valid_to.year + 1))
    periods: list[tuple[str, date, date | None, str]] = []
    if len(years) == 1:
        periods.append(("A", calendar.valid_from, None, "0.325"))
    else:
        periods.append(("A", calendar.valid_from, date(years[0], 12, 31), "0.325"))
        periods.append(("B", date(years[1], 1, 1), None, "0.297"))
    schedules = []
    for exchange in ("NSE", "BSE"):
        for label, effective_from, effective_to, txn_bps in periods:
            schedules.append(
                FeeSchedule.from_dict(
                    {
                        "schema_version": "1.0.0",
                        "schedule_id": f"FIX-{exchange}-EQ-DELIVERY-{label}",
                        "broker": "FIXTURE-DISCOUNT-BROKER",
                        "exchange": exchange,
                        "segment": "EQ",
                        "product": "DELIVERY",
                        "effective_from": effective_from.isoformat(),
                        "effective_to": effective_to.isoformat() if effective_to else None,
                        "source": f"{SOURCE}; illustrative rates, unverified",
                        "verified": False,
                        "rounding": {"quantum": "0.01", "mode": "half_up"},
                        "components": {
                            "brokerage": {"rate_bps": "0", "sides": ["BUY", "SELL"], "cap": None},
                            "stt": {"rate_bps": "10", "sides": ["BUY", "SELL"], "cap": None},
                            "exchange_txn": {
                                "rate_bps": txn_bps,
                                "sides": ["BUY", "SELL"],
                                "cap": None,
                            },
                            "sebi": {"rate_bps": "0.01", "sides": ["BUY", "SELL"], "cap": None},
                            "stamp_duty": {"rate_bps": "1.5", "sides": ["BUY"], "cap": None},
                        },
                        "gst": {"rate_pct": "18", "base": ["brokerage", "exchange_txn", "sebi"]},
                    }
                )
            )
    return FeeScheduleBook(schedules)


def _symbol(index: int) -> str:
    return f"SYN{_NAMES[index]}" if index < len(_NAMES) else f"SYN{index + 1:04d}"


def _instrument_id(index: int) -> str:
    return f"FIX-EQ-{index + 1:04d}"


def _scale_to_tick(price_e4: int, numerator: int, denominator: int) -> int:
    scaled = div_half_even(price_e4 * numerator, denominator)
    return max(TICK_E4, div_half_even(scaled, TICK_E4) * TICK_E4)


def generate_dataset(spec: SyntheticSpec | None = None) -> Dataset:
    spec = spec or SyntheticSpec()
    calendar = build_calendar(spec.start, spec.end)
    sessions = calendar.sessions(spec.start, spec.end)
    if len(sessions) < 2:
        raise BacktestError(
            ErrorCode.CONFIG_INVALID, "synthetic spec covers fewer than two trading sessions"
        )
    count = len(sessions)
    scripted = spec.events and spec.instruments >= len(_NAMES) and count >= 60

    def at(fraction: Fraction) -> int:
        """A session index part-way through the period."""
        return min(count - 2, max(1, int(fraction * count)))

    # Scripted events, by instrument index.
    split_at = {1: (at(Fraction(2, 5)), 5, 1, ActionType.SPLIT)} if scripted else {}
    if scripted:
        split_at[2] = (at(Fraction(11, 20)), 2, 1, ActionType.BONUS)
    ipo_at = {6: at(Fraction(7, 20))} if scripted else {}
    delist_at = {7: at(Fraction(7, 10))} if scripted else {}
    suspended = {4: range(at(Fraction(3, 10)), at(Fraction(3, 10)) + 4)} if scripted else {}
    late = {3: {at(Fraction(1, 4)), at(Fraction(1, 2)), at(Fraction(3, 4))}} if scripted else {}
    corrected = {5: at(Fraction(9, 20))} if scripted else {}
    dividend_payers = {0: 120, 3: 150} if scripted else {}

    market_rng = derive_rng(spec.seed, "synthetic.market")
    market_moves = [market_rng.randrange(-80, 81) + 3 for _ in sessions]

    instruments: list[Instrument] = []
    bars: list[Bar] = []
    actions: list[CorporateAction] = []
    # Per instrument: session index -> (close, ratio applied that morning as num/den).
    closes: list[dict[int, tuple[int, Fraction]]] = []

    for index in range(spec.instruments):
        iid = _instrument_id(index)
        rng = derive_rng(spec.seed, f"synthetic.instrument.{index}")
        first = ipo_at.get(index, 0)
        last = delist_at.get(index, count) - 1  # last session with a bar
        instruments.append(
            Instrument(
                instrument_id=iid,
                exchange="BSE" if index == 5 else "NSE",
                segment="EQ",
                symbol=_symbol(index),
                series="A" if index == 5 else "EQ",
                isin=None,
                tick_size_e4=TICK_E4,
                lot_size=1,
                listed_from=sessions[first] if first else calendar.valid_from,
                delisted_on=sessions[last + 1] if index in delist_at else None,
                source=SOURCE,
            )
        )
        price = rng.randrange(2_000, 60_001) * TICK_E4
        drift = rng.randrange(-3, 9)
        spread = rng.randrange(90, 221)
        beta_tenths = rng.randrange(6, 15)
        volume_scale = Fraction(1)
        history: dict[int, tuple[int, Fraction]] = {}

        for k in range(first, last + 1):
            session = sessions[k]
            ratio = Fraction(1)
            if index in split_at and split_at[index][0] == k:
                _, num, den, kind = split_at[index]
                ratio = Fraction(num, den)
                price = _scale_to_tick(price, den, num)
                volume_scale *= ratio
                actions.append(
                    CorporateAction(
                        action_id=f"CA-{iid}-{kind.value}-{session.isoformat()}",
                        instrument_id=iid,
                        action_type=kind,
                        ex_date=session,
                        available_at=ist_to_utc(sessions[max(0, k - 10)], time(18, 0)),
                        source=SOURCE,
                        ratio_num=num,
                        ratio_den=den,
                    )
                )
            period = dividend_payers.get(index)
            if period and k > first and (k - first) % period == 0:
                # Roughly 0.8% of the previous close, in whole half-rupees.
                amount = max(5_000, (price * 8 // 1000) // 5_000 * 5_000)
                actions.append(
                    CorporateAction(
                        action_id=f"CA-{iid}-DIVIDEND-{session.isoformat()}",
                        instrument_id=iid,
                        action_type=ActionType.DIVIDEND,
                        ex_date=session,
                        available_at=ist_to_utc(sessions[max(0, k - 15)], time(18, 0)),
                        source=SOURCE,
                        cash_amount_e4=amount,
                        pay_date=session + timedelta(days=20),
                    )
                )
                price = max(TICK_E4, price - amount)

            move = (
                drift
                + market_moves[k] * beta_tenths // 10
                + (rng.randrange(-spread, spread + 1) + rng.randrange(-spread, spread + 1)) // 2
            )
            gap = rng.randrange(-30, 31)
            open_px = _scale_to_tick(price, 10_000 + gap, 10_000)
            close_px = _scale_to_tick(price, 10_000 + move, 10_000)
            high_px = round_to_tick(
                max(open_px, close_px) * (10_000 + rng.randrange(0, 81)) // 10_000,
                TICK_E4,
                up=True,
            )
            low_px = round_to_tick(
                min(open_px, close_px) * (10_000 - rng.randrange(0, 81)) // 10_000,
                TICK_E4,
                up=False,
            )
            raw_volume = rng.randrange(50_000, 2_000_001)
            volume = int(raw_volume * volume_scale)
            price = close_px
            history[k] = (close_px, ratio)
            if k in suspended.get(index, ()):
                # The price path continues, but no bar is published: a suspension.
                del history[k]
                continue

            as_of = calendar.close_utc(session)
            available = as_of + PUBLICATION_DELAY
            if k in late.get(index, ()):
                # Published the next morning, after the evening's decision has been made.
                available = ist_to_utc(session + timedelta(days=1), time(8, 30))
            bars.append(
                Bar(
                    instrument_id=iid,
                    session_date=session,
                    open_e4=open_px,
                    high_e4=high_px,
                    low_e4=low_px,
                    close_e4=close_px,
                    volume=volume,
                    as_of=as_of,
                    available_at=available,
                    source=SOURCE,
                    revision=0,
                    ingested_at=available,
                )
            )
            if corrected.get(index) == k:
                # The vendor restates the close one tick lower the next morning.
                fixed_close = max(low_px, close_px - TICK_E4)
                republished = ist_to_utc(session + timedelta(days=1), time(8, 0))
                bars.append(
                    Bar(
                        instrument_id=iid,
                        session_date=session,
                        open_e4=open_px,
                        high_e4=high_px,
                        low_e4=low_px,
                        close_e4=fixed_close,
                        volume=volume + 1_000,
                        as_of=as_of,
                        available_at=republished,
                        source=SOURCE,
                        revision=1,
                        ingested_at=republished,
                    )
                )
                price = fixed_close
                history[k] = (fixed_close, ratio)

        if index in delist_at:
            effective = sessions[last + 1]
            # Holders are paid 85% of the last close, on the tick grid.
            terminal = _scale_to_tick(price, 85, 100)
            actions.append(
                CorporateAction(
                    action_id=f"CA-{iid}-DELISTING-{effective.isoformat()}",
                    instrument_id=iid,
                    action_type=ActionType.DELISTING,
                    ex_date=effective,
                    available_at=ist_to_utc(sessions[max(0, last - 20)], time(18, 0)),
                    source=SOURCE,
                    terminal_value_e4=terminal,
                    reason="voluntary delisting (synthetic)",
                )
            )
        closes.append(history)

    benchmark = _benchmark(calendar, sessions, closes)
    return Dataset.build(
        dataset_id=f"synthetic-s{spec.seed}-{spec.start.isoformat()}-{spec.end.isoformat()}"
        f"-n{spec.instruments}",
        source=SOURCE,
        calendar=calendar,
        instruments=instruments,
        bars=bars,
        corporate_actions=actions,
        fee_schedules=build_fee_schedules(calendar),
        benchmark=benchmark,
        metadata={
            "generator": GENERATOR,
            "generator_version": GENERATOR_VERSION,
            "spec": spec.to_dict(),
            "notice": "Synthetic data. Not market data; not derived from any exchange feed.",
        },
    )


def _benchmark(
    calendar: TradingCalendar,
    sessions: tuple[date, ...],
    closes: list[dict[int, tuple[int, Fraction]]],
) -> Benchmark:
    """An equal-weight price index of the instruments, restated for splits and bonuses.

    Each session's index return is the average return of every instrument that has a
    close on that session and on the one before. Dividends are not reinvested.
    """
    level = BENCHMARK_BASE_E4
    points = []
    for k, session in enumerate(sessions):
        if k > 0:
            ratios = []
            for history in closes:
                if k in history and k - 1 in history:
                    close, ratio = history[k]
                    ratios.append(Fraction(close, history[k - 1][0]) * ratio)
            if ratios:
                growth = sum(ratios, Fraction(0)) / len(ratios)
                scaled = growth * level
                level = max(1, div_half_even(scaled.numerator, scaled.denominator))
        as_of: datetime = calendar.close_utc(session)
        points.append(
            BenchmarkPoint(
                session_date=session,
                level_e4=level,
                as_of=as_of,
                available_at=as_of + PUBLICATION_DELAY,
            )
        )
    return Benchmark(
        benchmark_id="SYNTH-EQW",
        name="Synthetic equal-weight price index",
        kind="price_index",
        source=SOURCE,
        points=tuple(points),
    )

"""The point-in-time view: what could be known at a given simulated moment.

Bars are released into the view in order of ``available_at``. A strategy reads prices
only through this view, so it cannot see a bar before it was published, and it sees a
corrected bar only from the moment the correction was published.

Prices in the view can be read as traded or restated for the splits and bonus issues
that have taken effect so far. Dividends are not restated: the view is a price history,
not a total-return history.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from datetime import date, datetime
from fractions import Fraction
from typing import NamedTuple

from ..errors import BacktestError, ErrorCode
from .contracts import Bar
from .money import div_half_even
from .timeutil import fmt_ts


class PriceBar(NamedTuple):
    """A bar as shown to a strategy."""

    session_date: date
    open_e4: int
    high_e4: int
    low_e4: int
    close_e4: int
    volume: int
    available_at: datetime
    revision: int


class PointInTimeView:
    def __init__(self, bars: Sequence[Bar]) -> None:
        self._queue = sorted(
            bars, key=lambda b: (b.available_at, b.instrument_id, b.session_date, b.revision)
        )
        self._cursor = 0
        self._now: datetime | None = None
        self._visible: dict[str, dict[date, Bar]] = {}
        self._dates: dict[str, list[date]] = {}
        self._ratios: dict[str, list[tuple[date, int, int]]] = {}
        self.released = 0
        self.revisions_seen = 0

    @property
    def now(self) -> datetime | None:
        return self._now

    def advance(self, now: datetime) -> int:
        """Release every bar published at or before ``now``; return how many."""
        if self._now is not None and now < self._now:
            raise BacktestError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                "simulated time moved backwards",
                now=fmt_ts(now),
                previous=fmt_ts(self._now),
            )
        self._now = now
        count = 0
        queue = self._queue
        while self._cursor < len(queue) and queue[self._cursor].available_at <= now:
            bar = queue[self._cursor]
            self._cursor += 1
            if bar.as_of > now:
                raise BacktestError(
                    ErrorCode.LOOKAHEAD_VIOLATION,
                    "a bar was about to be shown before the moment it describes",
                    bar_id=bar.bar_id,
                    now=fmt_ts(now),
                )
            by_date = self._visible.setdefault(bar.instrument_id, {})
            current = by_date.get(bar.session_date)
            if current is None:
                bisect.insort(self._dates.setdefault(bar.instrument_id, []), bar.session_date)
            else:
                self.revisions_seen += 1
                if current.revision > bar.revision:
                    continue
            by_date[bar.session_date] = bar
            count += 1
        self.released += count
        return count

    def apply_ratio(self, instrument_id: str, ex_date: date, num: int, den: int) -> None:
        """Record a split or bonus so that earlier bars are restated from now on."""
        self._ratios.setdefault(instrument_id, []).append((ex_date, num, den))

    def latest_session(self, instrument_id: str) -> date | None:
        dates = self._dates.get(instrument_id)
        return dates[-1] if dates else None

    def latest_close(self, instrument_id: str, adjusted: bool = True) -> int | None:
        bars = self.history(instrument_id, 1, adjusted=adjusted)
        return bars[-1].close_e4 if bars else None

    def history(
        self, instrument_id: str, n: int | None = None, adjusted: bool = True
    ) -> tuple[PriceBar, ...]:
        """The most recent ``n`` visible bars, oldest first."""
        dates = self._dates.get(instrument_id)
        if not dates or (n is not None and n <= 0):
            return ()
        chosen = dates if n is None else dates[-n:]
        by_date = self._visible[instrument_id]
        ratios = self._ratios.get(instrument_id) if adjusted else None
        out = []
        for day in chosen:
            bar = by_date[day]
            factor = Fraction(1)
            if ratios:
                for ex_date, num, den in ratios:
                    if ex_date > day:
                        factor *= Fraction(den, num)
            out.append(_price_bar(bar, factor))
        return tuple(out)


def _price_bar(bar: Bar, factor: Fraction) -> PriceBar:
    if factor == 1:
        return PriceBar(
            bar.session_date,
            bar.open_e4,
            bar.high_e4,
            bar.low_e4,
            bar.close_e4,
            bar.volume,
            bar.available_at,
            bar.revision,
        )
    num, den = factor.numerator, factor.denominator

    def scale(price: int) -> int:
        return max(1, div_half_even(price * num, den))

    return PriceBar(
        bar.session_date,
        scale(bar.open_e4),
        scale(bar.high_e4),
        scale(bar.low_e4),
        scale(bar.close_e4),
        bar.volume * den // num,
        bar.available_at,
        bar.revision,
    )

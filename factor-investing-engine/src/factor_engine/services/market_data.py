"""Exchange calendar and dense price matrices built from provider tables."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Dict, List, Sequence, Tuple

import numpy as np
import polars as pl

from factor_engine.domain.timeutil import decision_time_utc
from factor_engine.errors import EngineError, ErrorCode

# The closing price of a session is public from the close. NSE cash equities close at 15:30 IST.
SESSION_CLOSE_IST = time(15, 30)


class TradingCalendar:
    """Ordered exchange sessions. All lookbacks in the engine count sessions, not calendar days."""

    def __init__(self, sessions: Sequence[date]) -> None:
        ordered = list(sessions)
        if not ordered:
            raise EngineError(ErrorCode.INVALID_INPUT, "trading calendar has no sessions")
        if any(later <= earlier for earlier, later in zip(ordered, ordered[1:])):
            raise EngineError(
                ErrorCode.INVALID_INPUT, "trading calendar must be strictly increasing"
            )
        self._sessions: Tuple[date, ...] = tuple(ordered)
        self._index: Dict[date, int] = {day: i for i, day in enumerate(ordered)}

    def __len__(self) -> int:
        return len(self._sessions)

    @property
    def sessions(self) -> Tuple[date, ...]:
        return self._sessions

    def session(self, index: int) -> date:
        return self._sessions[index]

    def index_of(self, day: date) -> int:
        try:
            return self._index[day]
        except KeyError:
            raise EngineError(
                ErrorCode.INVALID_INPUT,
                "date is not an exchange session in this calendar",
                {"date": day.isoformat()},
            ) from None

    def first_index_on_or_after(self, day: date) -> int:
        """Index of the first session >= ``day``; ``len(self)`` if there is none."""
        return bisect_left(self._sessions, day)

    def month_end_indices(self) -> List[int]:
        """Index of the last session of every calendar month present in the calendar."""
        ends: List[int] = []
        for i, day in enumerate(self._sessions):
            is_last = i + 1 == len(self._sessions)
            if is_last or (self._sessions[i + 1].year, self._sessions[i + 1].month) != (
                day.year,
                day.month,
            ):
                ends.append(i)
        return ends

    def close_time_utc(self, index: int) -> datetime:
        """When the closing price of session ``index`` became public."""
        return decision_time_utc(self._sessions[index], SESSION_CLOSE_IST)


@dataclass(frozen=True)
class PriceMatrix:
    """Sessions x instruments arrays. Absent prices are flagged in ``has_price``, never zero-filled
    into a usable price: ``close_paise`` is 0 only where ``has_price`` is False."""

    calendar: TradingCalendar
    instruments: Tuple[str, ...]
    has_price: np.ndarray
    close_paise: np.ndarray
    traded_value_paise: np.ndarray
    last_close_paise: np.ndarray

    @classmethod
    def build(
        cls, prices: pl.DataFrame, calendar: TradingCalendar, instrument_ids: Sequence[str]
    ) -> PriceMatrix:
        ids = tuple(sorted(instrument_ids))
        n_sessions, n_instruments = len(calendar), len(ids)
        columns = pl.DataFrame({"instrument_id": list(ids), "col": list(range(n_instruments))})
        rows = pl.DataFrame(
            {"trade_date": list(calendar.sessions), "row": list(range(n_sessions))},
            schema={"trade_date": pl.Date, "row": pl.Int64},
        )
        placed = prices.join(columns, on="instrument_id", how="inner").join(
            rows, on="trade_date", how="inner"
        )
        if placed.height != prices.height:
            raise EngineError(
                ErrorCode.INVALID_INPUT,
                "prices reference instruments or dates outside the instrument master or calendar",
                {"unplaced_rows": prices.height - placed.height},
            )
        r, c = placed["row"].to_numpy(), placed["col"].to_numpy()
        has_price = np.zeros((n_sessions, n_instruments), dtype=bool)
        close = np.zeros((n_sessions, n_instruments), dtype=np.int64)
        traded = np.zeros((n_sessions, n_instruments), dtype=np.int64)
        has_price[r, c] = True
        close[r, c] = placed["close_paise"].to_numpy()
        traded[r, c] = placed["traded_value_paise"].to_numpy()

        last_close = close.copy()
        for t in range(1, n_sessions):
            gap = ~has_price[t]
            last_close[t, gap] = last_close[t - 1, gap]
        return cls(calendar, ids, has_price, close, traded, last_close)

    def column(self, instrument_id: str) -> int:
        try:
            return self.instruments.index(instrument_id)
        except ValueError:
            raise EngineError(
                ErrorCode.INVALID_INPUT, "unknown instrument", {"instrument_id": instrument_id}
            ) from None

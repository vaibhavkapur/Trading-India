"""Versioned exchange trading calendar.

A calendar knows which dates are sessions and when a session opens and closes. It is
valid for a stated date range only: asking about a date outside that range is an error,
because a calendar that silently treats unknown years as "weekdays only" would let a
backtest trade on holidays nobody has entered yet.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from .._version import SCHEMA_VERSION
from ..errors import BacktestError, ErrorCode, require
from .contracts import check_schema_version
from .timeutil import ist_to_utc, parse_date, parse_time

WEEKEND = frozenset({5, 6})


@dataclass(frozen=True)
class TradingCalendar:
    calendar_id: str
    version: str
    exchange: str
    source: str
    valid_from: date
    valid_to: date
    holidays: Mapping[date, str]
    special_sessions: Mapping[date, str] = field(default_factory=dict)
    open_time: time = time(9, 15)
    close_time: time = time(15, 30)
    schema_version: str = SCHEMA_VERSION
    _sessions: tuple[date, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        require(bool(self.calendar_id), "calendar_id is empty")
        require(bool(self.version), "calendar version is empty")
        require(self.valid_from <= self.valid_to, "calendar valid_from is after valid_to")
        require(self.open_time < self.close_time, "calendar opens at or after its close")
        for day in list(self.holidays) + list(self.special_sessions):
            require(
                self.valid_from <= day <= self.valid_to,
                "calendar entry lies outside its validity range",
                date=day.isoformat(),
            )
        for day in self.special_sessions:
            require(
                day.weekday() in WEEKEND or day in self.holidays,
                "a special session must fall on a weekend or a listed holiday",
                date=day.isoformat(),
            )
        sessions = []
        day = self.valid_from
        while day <= self.valid_to:
            if day in self.special_sessions or (
                day.weekday() not in WEEKEND and day not in self.holidays
            ):
                sessions.append(day)
            day += timedelta(days=1)
        object.__setattr__(self, "_sessions", tuple(sessions))

    # -- queries --------------------------------------------------------------------

    def _check_covered(self, day: date) -> None:
        if not self.valid_from <= day <= self.valid_to:
            raise BacktestError(
                ErrorCode.STALE_INPUT,
                f"calendar {self.calendar_id} version {self.version} does not cover "
                f"{day.isoformat()}",
                valid_from=self.valid_from.isoformat(),
                valid_to=self.valid_to.isoformat(),
            )

    def is_session(self, day: date) -> bool:
        self._check_covered(day)
        index = bisect.bisect_left(self._sessions, day)
        return index < len(self._sessions) and self._sessions[index] == day

    def closure_reason(self, day: date) -> str | None:
        """Why ``day`` has no trading, or None if it is a session."""
        if self.is_session(day):
            return None
        if day in self.holidays:
            return self.holidays[day]
        return "weekend"

    def sessions(self, start: date, end: date) -> tuple[date, ...]:
        """Sessions in ``[start, end]``."""
        self._check_covered(start)
        self._check_covered(end)
        low = bisect.bisect_left(self._sessions, start)
        high = bisect.bisect_right(self._sessions, end)
        return self._sessions[low:high]

    def offset(self, session: date, count: int) -> date | None:
        """The session ``count`` sessions after ``session``; None if past the calendar."""
        if not self.is_session(session):
            raise BacktestError(
                ErrorCode.INVALID_INPUT,
                f"{session.isoformat()} is not a trading session",
                reason=self.closure_reason(session),
            )
        index = bisect.bisect_left(self._sessions, session) + count
        if 0 <= index < len(self._sessions):
            return self._sessions[index]
        return None

    def previous_session(self, day: date) -> date | None:
        """The last session strictly before ``day``."""
        self._check_covered(day)
        index = bisect.bisect_left(self._sessions, day) - 1
        return self._sessions[index] if index >= 0 else None

    def sessions_between(self, earlier: date, later: date) -> int:
        """How many sessions lie in ``(earlier, later]``."""
        self._check_covered(earlier)
        self._check_covered(later)
        return bisect.bisect_right(self._sessions, later) - bisect.bisect_right(
            self._sessions, earlier
        )

    def open_utc(self, session: date) -> datetime:
        return ist_to_utc(session, self.open_time)

    def close_utc(self, session: date) -> datetime:
        return ist_to_utc(session, self.close_time)

    # -- serialisation --------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "calendar_id": self.calendar_id,
            "version": self.version,
            "exchange": self.exchange,
            "source": self.source,
            "timezone": "Asia/Kolkata",
            "valid_from": self.valid_from.isoformat(),
            "valid_to": self.valid_to.isoformat(),
            "open_time": self.open_time.isoformat(timespec="minutes"),
            "close_time": self.close_time.isoformat(timespec="minutes"),
            "holidays": [
                {"date": day.isoformat(), "name": self.holidays[day]}
                for day in sorted(self.holidays)
            ],
            "special_sessions": [
                {"date": day.isoformat(), "name": self.special_sessions[day]}
                for day in sorted(self.special_sessions)
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TradingCalendar:
        check_schema_version(data, "calendar")
        require(
            data.get("timezone", "Asia/Kolkata") == "Asia/Kolkata",
            "only Asia/Kolkata calendars are supported",
            timezone=data.get("timezone"),
        )
        try:
            return cls(
                calendar_id=str(data["calendar_id"]),
                version=str(data["version"]),
                exchange=str(data["exchange"]),
                source=str(data["source"]),
                valid_from=parse_date(data["valid_from"], "calendar valid_from"),
                valid_to=parse_date(data["valid_to"], "calendar valid_to"),
                holidays=_dated_names(data.get("holidays", ()), "holiday"),
                special_sessions=_dated_names(data.get("special_sessions", ()), "special session"),
                open_time=parse_time(data.get("open_time", "09:15"), "calendar open_time"),
                close_time=parse_time(data.get("close_time", "15:30"), "calendar close_time"),
            )
        except KeyError as exc:
            raise BacktestError(
                ErrorCode.INVALID_INPUT, f"calendar is missing field {exc.args[0]!r}"
            ) from exc


def _dated_names(entries: Any, what: str) -> dict[date, str]:
    out: dict[date, str] = {}
    for entry in entries:
        require(isinstance(entry, Mapping) and "date" in entry, f"malformed {what} entry")
        day = parse_date(entry["date"], f"{what} date")
        require(day not in out, f"duplicate {what}", date=day.isoformat())
        out[day] = str(entry.get("name", ""))
    return out

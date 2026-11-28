"""Time conventions.

Persisted timestamps are UTC. Inside data frames they are stored as naive ``Datetime`` columns
whose names end in ``_utc``; in contract objects they are timezone-aware UTC datetimes. Exchange
session rules are expressed in Asia/Kolkata, which has a fixed +05:30 offset (no DST).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from factor_engine.errors import EngineError, ErrorCode

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def parse_hhmm(text: str) -> time:
    try:
        hours, minutes = text.split(":")
        return time(int(hours), int(minutes))
    except (ValueError, TypeError) as exc:
        raise EngineError(
            ErrorCode.CONFIG_INVALID, f"expected HH:MM local time, got {text!r}"
        ) from exc


def decision_time_utc(session: date, local_time: time) -> datetime:
    """The instant, in UTC, at which a decision is taken on ``session`` (local time is IST)."""
    return datetime.combine(session, local_time, tzinfo=IST).astimezone(UTC)


def to_naive_utc(ts: datetime) -> datetime:
    """Convert an aware datetime to the naive-UTC form used in ``*_utc`` frame columns."""
    if ts.tzinfo is None:
        raise EngineError(
            ErrorCode.INVALID_INPUT, "timezone-naive datetime passed where an aware one is required"
        )
    return ts.astimezone(UTC).replace(tzinfo=None)


def to_aware_utc(ts: datetime) -> datetime:
    """Interpret a naive ``*_utc`` frame value as UTC (aware values are converted)."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def iso_utc(ts: datetime) -> str:
    return to_aware_utc(ts).strftime("%Y-%m-%dT%H:%M:%SZ")

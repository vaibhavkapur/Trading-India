"""Timestamps and dates.

Timestamps are timezone-aware and held in UTC. Session rules are stated in Asia/Kolkata,
which has been a fixed UTC+05:30 offset with no daylight saving since 1945, so a fixed
offset is used instead of a timezone database lookup.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from ..errors import invalid

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def parse_ts(value: Any, what: str = "timestamp") -> datetime:
    """Parse an ISO-8601 timestamp that carries an offset, and return it in UTC."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise invalid(f"{what} is not an ISO-8601 timestamp", value=value) from exc
    else:
        raise invalid(f"{what} must be an ISO-8601 string", value=repr(value))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise invalid(f"{what} has no timezone offset", value=str(value))
    return parsed.astimezone(UTC)


def fmt_ts(value: datetime) -> str:
    """Render a timestamp as UTC with a ``Z`` suffix."""
    text = (
        value.astimezone(UTC)
        .replace(tzinfo=None)
        .isoformat(timespec="microseconds" if value.microsecond else "seconds")
    )
    return text + "Z"


def parse_date(value: Any, what: str = "date") -> date:
    if isinstance(value, datetime):
        raise invalid(f"{what} must be a date, not a timestamp", value=str(value))
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError as exc:
            raise invalid(f"{what} is not an ISO date", value=value) from exc
    raise invalid(f"{what} must be an ISO date string", value=repr(value))


def parse_time(value: Any, what: str = "time") -> time:
    if isinstance(value, time):
        return value
    try:
        return time.fromisoformat(str(value))
    except ValueError as exc:
        raise invalid(f"{what} is not a time of day", value=repr(value)) from exc


def ist_to_utc(day: date, at: time) -> datetime:
    """The UTC instant of a wall-clock time in India on ``day``."""
    return datetime.combine(day, at, tzinfo=IST).astimezone(UTC)


def to_epoch_us(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def from_epoch_us(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=value)

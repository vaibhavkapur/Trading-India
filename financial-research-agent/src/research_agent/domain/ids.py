"""Canonical JSON, content hashes, stable identifiers and UTC timestamp helpers."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving time
_DB_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"  # fixed width, so string order equals time order


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_hash(data: bytes) -> str:
    """Self-describing content hash used in every contract, e.g. ``sha256:ab12...``."""
    return "sha256:" + sha256_hex(data)


def stable_id(prefix: str, *parts: object) -> str:
    """Deterministic identifier derived only from the identifying parts."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:20]}"


def version_id(document_id: str, revision: int) -> str:
    return f"{document_id}@{revision}"


def to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must carry an explicit UTC offset")
    return value.astimezone(timezone.utc)


def parse_timestamp(text: str) -> datetime:
    """Parse an ISO-8601 timestamp that carries an explicit offset (``Z`` accepted)."""
    if not isinstance(text, str):
        raise ValueError("timestamp must be a string")
    return to_utc(datetime.fromisoformat(text.strip().replace("Z", "+00:00")))


def db_timestamp(value: datetime) -> str:
    return to_utc(value).strftime(_DB_FORMAT)


def from_db_timestamp(text: str) -> datetime:
    return datetime.strptime(text, _DB_FORMAT).replace(tzinfo=timezone.utc)


def iso_utc(value: datetime) -> str:
    text = to_utc(value).isoformat()
    return text.replace("+00:00", "Z")


def ist_display(value: datetime) -> str:
    """Presentation-only rendering in Asia/Kolkata."""
    return to_utc(value).astimezone(IST).strftime("%d %b %Y %H:%M IST")

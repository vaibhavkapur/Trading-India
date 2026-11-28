"""Authorized local fixture/API envelopes. No network transport."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import time
from pathlib import Path

from . import rss
from .domain import (
    BriefError,
    MarketEvent,
    Source,
    canonical,
    digest,
    instant,
    require,
    schema,
    stamp,
    string,
    token,
)


def read_feed(path, fmt="api-json"):
    try:
        with path.open("rb") as stream:
            data = stream.read(2_000_001)
        require(len(data) <= 2_000_000, "fixture_size")
        return rss.decode(data) if fmt == "rss" else json.loads(data)
    except FileNotFoundError:
        raise
    except OSError:
        raise BriefError("source_unavailable", "fixture_read") from None
    except (ValueError, UnicodeError, RecursionError):
        raise BriefError("invalid_input", "fixture_json") from None


@dataclass(frozen=True)
class Registry:
    sources: dict[str, Source]
    cutoff: time

    @classmethod
    def load(cls, path, mode):
        require(mode == "fixture", "execution_mode", "missing_capability")
        try:
            row = read_feed(path)
        except FileNotFoundError:
            raise BriefError("source_unavailable", "registry") from None
        schema(row)
        require(row.get("mode") == "fixture", "registry_mode", "permission_denied")
        raw = row.get("sources")
        require(isinstance(raw, list) and 0 < len(raw) <= 100, "sources")
        sources = {}
        for item in raw:
            require(isinstance(item, dict), "source")
            sid = token(item.get("source_id"), "source_id")
            require(item.get("rights") == "synthetic-only", "source_rights", "permission_denied")
            require(item.get("capability") == "fixture-read", "source_capability", "missing_capability")
            require(sid not in sources, "duplicate_source")
            for key in ("freshness_minutes", "priority"):
                require(type(item.get(key)) is int and item[key] > 0, key)
            fmt = item.get("format")
            require(fmt in ("rss", "api-json"), "feed_format", "missing_capability")
            sources[sid] = Source(
                sid, string(item.get("name"), "name"), item["priority"], item["freshness_minutes"], fmt
            )
        try:
            cutoff = time.fromisoformat(row["daily_cutoff_ist"])
            require(cutoff.tzinfo is None and cutoff.second == cutoff.microsecond == 0, "daily_cutoff_ist")
        except (TypeError, ValueError, KeyError):
            raise BriefError("invalid_input", "daily_cutoff_ist") from None
        return cls(sources, cutoff)


@dataclass
class Snapshot:
    snapshot_id: str
    events: list[MarketEvent]
    checks: list[tuple[str, str, str]]


def load_snapshot(registry, directory: Path):
    events = {}
    checks = []
    missing = []
    for sid in sorted(registry.sources):
        fmt = registry.sources[sid].format
        path = directory / (sid + (".xml" if fmt == "rss" else ".json"))
        require(path.resolve().parent == directory.resolve(), "fixture_path", "permission_denied")
        try:
            feed = read_feed(path, fmt)
        except FileNotFoundError:
            missing.append(sid)
            continue
        schema(feed)
        require(feed.get("source_id") == sid, "feed_source", "permission_denied")
        for field in ("events", "checks"):
            require(isinstance(feed.get(field), list), field)
        seen_times = set()
        for check in feed["checks"]:
            require(isinstance(check, dict), "feed_check")
            at = stamp(instant(check.get("at")))
            require(at not in seen_times, "duplicate_check")
            seen_times.add(at)
            state = check.get("status")
            require(state in ("ok", "unavailable"), "check_status")
            checks.append((sid, at, state))
        for row in feed["events"]:
            event = MarketEvent.parse(row, sid)
            require(event.event_id not in events or events[event.event_id] == event, "conflicting_event_id")
            events[event.event_id] = event
    ordered = sorted(events.values(), key=lambda e: e.event_id)
    identity = digest(
        canonical(
            [
                [asdict(registry.sources[s]) for s in sorted(registry.sources)],
                missing,
                sorted(checks),
                [asdict(e) for e in ordered],
            ]
        )
    )
    return Snapshot(identity, ordered, sorted(checks))

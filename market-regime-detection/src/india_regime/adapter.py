"""Ingest one immutable synthetic panel on an explicitly supplied session calendar."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .contracts import SOURCE, SessionBar, day, integer, require, session_close, utc


@dataclass(frozen=True)
class Panel:
    calendar: tuple
    bars: dict
    members: tuple


def fixture_mode(mode):
    require(mode == "fixture", "only local fixture mode is permitted", "permission_denied")


def ingest(raw, capability="cash_daily"):
    require(capability == "cash_daily", "unsupported provider capability", "unsupported_capability")
    require(
        isinstance(raw, dict)
        and raw.keys() == {"schema_version", "source", "mode", "members", "calendar", "bars"},
        "invalid panel fields",
    )
    require(raw["schema_version"] == "cash-panel.v1", "unsupported panel schema")
    fixture_mode(raw["mode"])
    require(raw["source"] == SOURCE, "unrecognized fixture source", "permission_denied")
    members = raw["members"]
    require(
        isinstance(members, list)
        and 1 <= len(members) <= 100
        and all(
            isinstance(m, str) and re.fullmatch(r"(NSE|BSE):SYN-[A-Z0-9]{1,12}", m) for m in members
        ),
        "invalid cash universe",
    )
    require(len(set(members)) == len(members), "duplicate member")
    require(
        isinstance(raw["calendar"], list) and 1 <= len(raw["calendar"]) <= 10000,
        "invalid fixture calendar",
    )
    calendar = tuple(map(day, raw["calendar"]))
    sessions = set(calendar)
    require(
        tuple(sorted(sessions)) == calendar and all(s.weekday() < 5 for s in sessions),
        "invalid calendar order or weekday",
    )
    require(
        isinstance(raw["bars"], list) and len(raw["bars"]) <= len(calendar), "invalid bar count"
    )
    bars = {}
    for row in raw["bars"]:
        require(
            isinstance(row, dict)
            and row.keys()
            == {
                "session",
                "observed_at",
                "ingested_at",
                "index_open",
                "index_close",
                "cash_closes",
            },
            "invalid daily bar",
        )
        session = day(row["session"])
        require(session in sessions and session not in bars, "duplicate or unscheduled bar")
        observed, ingested = utc(row["observed_at"]), utc(row["ingested_at"])
        require(session_close(session) <= observed <= ingested, "invalid source timestamp order")
        cash = row["cash_closes"]
        require(isinstance(cash, dict) and cash.keys() <= set(members), "unexpected constituent")
        closes = tuple(cash.get(m) for m in members)
        prices = (row["index_open"], row["index_close"], *closes)
        require(
            all(p is None or integer(p, 1, 10**15) for p in prices),
            "prices require positive fixed-point integers or null",
        )
        bars[session] = SessionBar(session, observed, ingested, *prices[:2], closes)
    return Panel(calendar, bars, tuple(members))

"""Deterministic synthetic market, with evaluation truth on a separate channel."""

from __future__ import annotations

import random
from datetime import timedelta

from .contracts import SOURCE, STATES, day, integer, require, session_close, stamp

MEMBERS = ("NSE:SYN-A", "NSE:SYN-B", "NSE:SYN-C", "BSE:SYN-D", "BSE:SYN-E")


def generate(recipe):
    keys = {"schema_version", "seed", "sessions", "start", "block_sessions"}
    require(
        isinstance(recipe, dict)
        and recipe.keys() == keys
        and recipe["schema_version"] == "generator.v1",
        "invalid fixture recipe",
    )
    require(
        integer(recipe["seed"], 0, 2**32 - 1)
        and integer(recipe["sessions"], 1, 5000)
        and integer(recipe["block_sessions"], 3, 200),
        "invalid generator parameters",
    )
    rng = random.Random(recipe["seed"])  # noqa: S311 - synthetic series only
    session = day(recipe["start"])
    require(2000 <= session.year <= 2050, "unsupported fixture start date")
    calendar, bars, truth = [], [], {}
    level = 2_000_000  # hundredths of a synthetic index point
    shares = [8500, 12300, 6700, 24500, 16200]  # INR paise
    for i in range(recipe["sessions"]):
        while session.weekday() >= 5:
            session += timedelta(days=1)
        label = STATES[(i // recipe["block_sessions"]) % 3]
        direction = {"bear": -1, "range": 0, "bull": 1}[label]
        shock = rng.uniform(-1, 1)
        swing = 0.0007 if direction == 0 else (0.003 if direction < 0 else 0.0015)
        move = direction * 0.006 + swing * shock
        opening = max(1, round(level * (1 + rng.uniform(-0.0008, 0.0008))))
        level = max(1, round(level * (1 + move)))
        for j, price in enumerate(shares):
            shares[j] = max(1, round(price * (1 + move + rng.uniform(-0.004, 0.004))))
        key = session.isoformat()
        close = session_close(session)
        calendar.append(key)
        truth[key] = label
        bars.append(
            dict(
                session=key,
                observed_at=stamp(close + timedelta(seconds=30)),
                ingested_at=stamp(close + timedelta(seconds=60)),
                index_open=opening,
                index_close=level,
                cash_closes=dict(zip(MEMBERS, shares)),
            )
        )
        session += timedelta(days=1)
    return dict(
        schema_version="cash-panel.v1",
        source=SOURCE,
        mode="fixture",
        members=list(MEMBERS),
        calendar=calendar,
        bars=bars,
    ), truth

"""Version 1 wire contract. Timestamps are integer UTC microseconds since epoch."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

VERSION = "microstructure.v1"
MAX_EVENTS = 100_000
IST = timezone(timedelta(hours=5, minutes=30))
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_TS = 4_102_444_800_000_000  # 2100-01-01 UTC


class LabError(Exception):
    def __init__(self, code, field):
        self.code = code
        self.field = field
        super().__init__(code, field)


class QualityFlag(str, Enum):
    AUCTION = "AUCTION"
    CLOSED = "CLOSED"
    OUTSIDE_WINDOW = "OUTSIDE_WINDOW"
    CROSSED = "CROSSED_QUOTE"
    DEPTH = "MISSING_DEPTH"
    SIZE = "MISSING_SIZE"
    EMPTY = "ZERO_TOTAL_SIZE"
    TIME = "MISSING_SOURCE_TIME"
    CLOCK = "SOURCE_CLOCK_AHEAD"
    STALE = "STALE_INPUT"
    ARRIVAL = "NEGATIVE_ARRIVAL_GAP"
    EVENT = "NEGATIVE_SOURCE_GAP"
    SILENCE = "LONG_ARRIVAL_GAP"
    GAP = "SEQUENCE_GAP"
    REGRESSION = "NONINCREASING_SEQUENCE"


def require(condition, field, code="INVALID_INPUT"):
    if not condition:
        raise LabError(code, field)


def fields(value, required, name):
    require(isinstance(value, dict) and set(value) == set(required.split()), name)


def integer(value, field, low, high):
    require(type(value) is int and low <= value <= high, field)
    return value


def identifier(value, field):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value), field)
    return value


@dataclass(frozen=True)
class ObservationWindow:
    id: str
    start_us: int
    end_us: int
    effective_date: str
    venue: str
    instrument: str
    source: str
    mode: str
    granularity: str
    max_levels: int
    provides_sizes: bool
    imbalance_levels: int
    tick_paise: int
    stale_us: int
    silence_us: int

    @classmethod
    def parse(cls, value, mode):
        fields(value, " ".join(cls.__annotations__), "window")
        window = cls(**value)
        for name in ("id", "instrument", "source"):
            identifier(value[name], name)
        require(
            window.mode == mode and mode in ("fixture", "private_read_only"),
            "mode",
            "PERMISSION_DENIED",
        )
        require(window.venue in ("NSE", "BSE"), "venue", "MISSING_CAPABILITY")
        require(window.granularity in ("event", "sampled"), "granularity", "MISSING_CAPABILITY")
        for name in ("start_us", "end_us"):
            integer(value[name], name, 0, MAX_TS)
        require(window.start_us < window.end_us, "window.bounds")
        for stamp in (window.start_us, window.end_us - 1):
            local_date = (EPOCH + timedelta(microseconds=stamp)).astimezone(IST).date().isoformat()
            require(local_date == window.effective_date, "effective_date")
        require(type(window.provides_sizes) is bool, "provides_sizes")
        integer(window.max_levels, "max_levels", 0, 20)
        integer(window.imbalance_levels, "imbalance_levels", 1, 20)
        for name in ("tick_paise", "stale_us", "silence_us"):
            integer(value[name], name, 1, 10**12)
        return window

    def capabilities(self):
        return {
            "spread_and_mid": self.max_levels >= 1,
            "depth_imbalance": self.provides_sizes and self.max_levels >= self.imbalance_levels,
            "received_snapshot_rate": True,
            "observed_update_rate": self.granularity == "event",
            "full_exchange_queue_position": False,
        }


@dataclass(frozen=True)
class Level:
    price_paise: int
    shares: Optional[int]


@dataclass(frozen=True)
class DepthSnapshot:
    id: str
    receive_us: int
    source_us: Optional[int]
    sequence: Optional[int]
    session: str
    bids: tuple
    asks: tuple

    @classmethod
    def parse(cls, value, window):
        fields(value, " ".join(cls.__annotations__), "snapshot")
        identifier(value["id"], "snapshot.id")
        integer(value["receive_us"], "receive_us", 0, MAX_TS)
        if value["source_us"] is not None:
            integer(value["source_us"], "source_us", 0, MAX_TS)
        if value["sequence"] is not None:
            integer(value["sequence"], "sequence", 0, 2**63 - 1)
        require(value["session"] in ("continuous", "auction", "closed"), "session")

        def levels(side):
            rows = value[side]
            if rows is None:
                return ()
            require(isinstance(rows, list) and len(rows) <= window.max_levels, side)
            parsed = []
            for row in rows:
                fields(row, "price_paise shares", side)
                price = integer(row["price_paise"], "price_paise", 1, 10**12)
                require(price % window.tick_paise == 0, "tick_paise")
                if row["shares"] is not None:
                    require(window.provides_sizes, "shares_not_supported")
                    integer(row["shares"], "shares", 0, 10**12)
                if parsed:
                    previous = parsed[-1].price_paise
                    require(price < previous if side == "bids" else price > previous, side)
                parsed.append(Level(price, row["shares"]))
            return tuple(parsed)

        return cls(**{**value, "bids": levels("bids"), "asks": levels("asks")})

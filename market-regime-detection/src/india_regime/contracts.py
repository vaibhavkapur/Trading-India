"""Versioned fixture inputs, causal feature vectors and serializable model outputs."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from functools import cached_property
from pathlib import Path
from typing import Optional

STATES = ("bear", "range", "bull")
FEATURES = ("index_return", "realized_vol", "advancing_fraction", "trend")
SOURCE = "synthetic-india-cash"
IST = timezone(timedelta(hours=5, minutes=30))


class RegimeError(Exception):
    """The message is a public diagnostic. Never include raw input values."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require(ok, message, code="invalid_input"):
    if not ok:
        raise RegimeError(code, message)


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def number(value, low, high):
    return type(value) in (float, int) and low <= value <= high


def read_json(path: Path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, UnicodeError) as exc:
        raise RegimeError("source_unavailable", "cannot read local JSON source") from exc
    except (ValueError, RecursionError) as exc:
        raise RegimeError("invalid_input", "malformed JSON") from exc


def stable_id(prefix, value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return prefix + "-" + hashlib.sha256(encoded.encode()).hexdigest()[:24]


def day(value):
    try:
        parsed = date.fromisoformat(value)
        require(parsed.isoformat() == value, "expected ISO session date")
        return parsed
    except (TypeError, ValueError) as exc:
        raise RegimeError("invalid_input", "invalid session date") from exc


def utc(value):
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        require(stamp(parsed) == value, "expected UTC seconds")
        return parsed
    except (ValueError, TypeError) as exc:
        raise RegimeError("invalid_input", "expected UTC seconds") from exc


def stamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def session_close(session):
    return datetime.combine(session, time(15, 30), IST).astimezone(timezone.utc)


@dataclass(frozen=True)
class Config:
    schema_version: str
    lookback: int
    train_sessions: int
    refit_every: int
    confidence_floor: float
    temperature: float
    drift_window: int
    drift_threshold: float
    max_lag_seconds: int
    trend_threshold: float

    def __post_init__(self):
        require(self.schema_version == "config.v1", "unsupported config version")
        require(integer(self.lookback, 2, 60), "invalid feature lookback")
        require(integer(self.train_sessions, 12, 2000), "invalid training length")
        require(integer(self.refit_every, 1, self.train_sessions), "invalid refit interval")
        require(integer(self.drift_window, 2, self.train_sessions), "invalid drift window")
        require(number(self.confidence_floor, 1 / 3, 1), "invalid confidence floor")
        require(number(self.temperature, 0.01, 100), "invalid soft assignment temperature")
        require(number(self.drift_threshold, 0.01, 100), "invalid drift threshold")
        require(integer(self.max_lag_seconds, 0, 300), "invalid freshness limit")
        require(number(self.trend_threshold, 0.00001, 0.5), "invalid threshold baseline")

    @classmethod
    def load(cls, path):
        try:
            return cls(**read_json(path))
        except TypeError as exc:
            raise RegimeError("invalid_input", "unexpected configuration fields") from exc


@dataclass(frozen=True)
class SessionBar:
    session: date
    observed_at: datetime
    ingested_at: datetime
    index_open: Optional[int]
    index_close: Optional[int]
    cash_closes: tuple[Optional[int], ...]


@dataclass(frozen=True)
class FeatureVector:
    session: str
    available_at: str
    observed_at: Optional[str]
    ingested_at: Optional[str]
    status: str
    values: Optional[tuple[float, ...]]
    source: str = SOURCE
    mode: str = "fixture"
    schema_version: str = field(default="feature.v1", init=False)

    def __post_init__(self):
        require(
            self.status
            in {
                "ready",
                "warmup",
                "stale_input",
                "source_unavailable",
                "missing_breadth",
                "missing_index",
            },
            "invalid feature status",
        )
        require(
            (self.status == "ready") == (self.values is not None), "inconsistent feature status"
        )
        if self.values is not None:
            require(
                len(self.values) == len(FEATURES) and all(math.isfinite(x) for x in self.values),
                "invalid numeric features",
            )
            require(
                self.values[1] >= 0 and 0 <= self.values[2] <= 1, "invalid volatility or breadth"
            )
        require(
            (self.observed_at is None) == (self.ingested_at is None),
            "incomplete feature timestamps",
        )
        if self.observed_at is not None:
            require(
                self.observed_at <= self.ingested_at <= self.available_at,
                "feature uses unavailable observation",
            )

    @cached_property
    def id(self):
        return stable_id("feature", asdict(self))


@dataclass(frozen=True)
class ModelVersion:
    id: str
    trained_from: str
    trained_through: str
    training_count: int
    means: tuple
    scales: tuple
    centers: tuple
    training_digest: str
    schema_version: str = field(default="rolling-kmeans.v1", init=False)


@dataclass(frozen=True)
class RegimeProbability:
    feature_id: str
    model_id: Optional[str]
    available_at: str
    label: str
    reason: str
    probabilities: Optional[dict]
    schema_version: str = field(default="probability.v1", init=False)

    def __post_init__(self):
        p = self.probabilities
        require(self.label in (*STATES, "unknown"), "unknown state name")
        if p is None:
            require(self.label == "unknown", "missing scores require abstention")
        else:
            require(self.model_id is not None and set(p) == set(STATES), "invalid probability keys")
            require(
                all(number(x, 0, 1) for x in p.values())
                and math.isclose(sum(p.values()), 1, abs_tol=1e-12, rel_tol=0),
                "invalid probability mass",
            )
            require(
                self.label == "unknown" or self.label == max(p, key=p.get),
                "label conflicts with scores",
            )

    @property
    def id(self):
        return stable_id("estimate", asdict(self))


@dataclass(frozen=True)
class DriftEvent:
    model_id: str
    available_at: str
    window_start: str
    mean_shift_z: dict
    threshold: float
    schema_version: str = field(default="drift.v1", init=False)

    @property
    def id(self):
        return stable_id("drift", asdict(self))

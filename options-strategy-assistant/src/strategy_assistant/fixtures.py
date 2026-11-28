"""A replaceable local provider with a fixed replay clock."""

import os
from pathlib import Path

from pydantic import ValidationError

from .contracts import Code, Problem, Snapshot

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE = ROOT / "fixtures/nifty.v1.json"


def load_snapshot(path: Path = DEFAULT_FIXTURE) -> Snapshot:
    if os.getenv("TRADING_MODE", "fixture") != "fixture":
        raise Problem(Code.PERMISSION, "Only fixture mode is enabled.")
    try:
        return Snapshot.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise Problem(Code.SOURCE, "Synthetic snapshot unavailable or incompatible.") from exc


def freshness(snapshot, as_of):
    age = (as_of - snapshot.observed_at).total_seconds()
    if as_of < snapshot.ingested_at or age > snapshot.valid_for_seconds:
        raise Problem(Code.STALE, "Snapshot falls outside its replay validity window.")
    return age

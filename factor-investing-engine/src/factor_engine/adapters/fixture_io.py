"""Shared helpers for reading and fingerprinting fixture tables."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict

import polars as pl

from factor_engine.domain.schemas import TABLE_KEYS

MANIFEST_FILE = "manifest.json"
MANIFEST_SCHEMA_VERSION = "1.0.0"
TABLE_FILES: Dict[str, str] = {
    "instruments": "instruments.parquet",
    "sessions": "sessions.parquet",
    "prices": "prices.parquet",
    "fundamentals": "fundamentals.parquet",
    "benchmarks": "benchmarks.parquet",
}
# Float columns are fingerprinted at this fixed precision so the hash does not depend on how
# a library version happens to print binary floats.
_FLOAT_HASH_SCALE = 1_000_000


def canonical_sha256(table: str, frame: pl.DataFrame) -> str:
    """Content fingerprint that is independent of row order and Parquet writer details.

    Non-finite floats fingerprint as null instead of failing here; row validation rejects
    them with a proper error code afterwards.
    """
    canonical = frame.sort(TABLE_KEYS[table]).with_columns(
        [
            (pl.col(name) * _FLOAT_HASH_SCALE).round(0).cast(pl.Int64, strict=False).alias(name)
            for name, dtype in frame.schema.items()
            if dtype == pl.Float64
        ]
    )
    text = canonical.write_csv(
        include_header=True,
        null_value="\\N",
        date_format="%Y-%m-%d",
        datetime_format="%Y-%m-%dT%H:%M:%S%.6f",
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json_atomic(path: Path, payload: Any) -> None:
    """Write JSON via a temporary file so readers never see a half-written document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)

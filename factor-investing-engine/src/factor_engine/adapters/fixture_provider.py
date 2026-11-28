"""Offline data provider backed by the synthetic Parquet fixture set.

Every table is validated on load (manifest, schema version, column types, content hash and
row-level invariants). Point-in-time fundamentals are served by a DuckDB query over the
validated tables, so the look-ahead rule lives in one auditable SQL statement.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, FrozenSet, List

import duckdb
import polars as pl

from factor_engine.adapters.fixture_io import (
    MANIFEST_FILE,
    MANIFEST_SCHEMA_VERSION,
    TABLE_FILES,
    canonical_sha256,
)
from factor_engine.domain.ports import Capability
from factor_engine.domain.schemas import (
    FUNDAMENTALS_SCHEMA,
    INPUT_SCHEMA_VERSION,
    TABLE_KEYS,
    TABLE_SCHEMAS,
    check_schema,
)
from factor_engine.domain.timeutil import to_naive_utc
from factor_engine.errors import EngineError, ErrorCode

# The point-in-time rule. A row is usable at decision time T only if it had been released by
# T. Restated rows with no release timestamp are never used, because nothing establishes when
# they became public. Among usable rows of a fiscal period, the most recently released wins.
PIT_FUNDAMENTALS_SQL = """
WITH staged AS (
    SELECT *,
           COALESCE(
               published_at_utc,
               CAST(fiscal_period_end AS TIMESTAMP)
                   + INTERVAL 1 DAY * (CAST($fallback_lag_days AS INTEGER) + 1)
           ) AS available_at_utc,
           published_at_utc IS NULL AS availability_estimated
    FROM fundamentals
    WHERE published_at_utc IS NOT NULL OR revision = 0
),
ranked AS (
    SELECT *,
           row_number() OVER (
               PARTITION BY instrument_id, fiscal_period_end
               ORDER BY available_at_utc DESC, revision DESC
           ) AS rn
    FROM staged
    WHERE available_at_utc <= $decision_time
)
SELECT * EXCLUDE (rn) FROM ranked WHERE rn = 1
ORDER BY instrument_id, fiscal_period_end
"""

# Look-ahead biased on purpose: final figures regardless of when they were released. Used only
# to measure what the point-in-time rule changes; never feeds a portfolio.
LATEST_UNSAFE_SQL = """
WITH ranked AS (
    SELECT *,
           row_number() OVER (
               PARTITION BY instrument_id, fiscal_period_end ORDER BY revision DESC
           ) AS rn
    FROM fundamentals
    WHERE fiscal_period_end <= $period_end_cutoff
)
SELECT * EXCLUDE (rn),
       CAST(fiscal_period_end AS TIMESTAMP) AS available_at_utc,
       TRUE AS availability_estimated
FROM ranked WHERE rn = 1
ORDER BY instrument_id, fiscal_period_end
"""

PIT_COVERAGE_SQL = """
SELECT
    count(*) AS total_rows,
    count(*) FILTER (WHERE published_at_utc IS NULL AND revision > 0)
        AS restatements_without_release_time,
    count(*) FILTER (
        WHERE (published_at_utc IS NOT NULL OR revision = 0)
          AND COALESCE(
                published_at_utc,
                CAST(fiscal_period_end AS TIMESTAMP)
                    + INTERVAL 1 DAY * (CAST($fallback_lag_days AS INTEGER) + 1)
              ) > $decision_time
    ) AS not_yet_released,
    count(*) FILTER (WHERE published_at_utc IS NULL AND revision = 0)
        AS release_time_estimated
FROM fundamentals
WHERE fiscal_period_end <= CAST($decision_time AS DATE)
"""

PIT_FRAME_SCHEMA: Dict[str, pl.DataType] = {
    **FUNDAMENTALS_SCHEMA,
    "available_at_utc": pl.Datetime("us"),
    "availability_estimated": pl.Boolean(),
}


def _invalid(message: str, **details: Any) -> EngineError:
    return EngineError(ErrorCode.INVALID_INPUT, message, details)


def load_manifest(directory: Path) -> Dict[str, Any]:
    path = directory / MANIFEST_FILE
    if not path.is_file():
        raise EngineError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "fixture manifest not found; run `make fixtures` to generate the dataset",
            {"path": str(path)},
        )
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _invalid("fixture manifest is not valid JSON", path=str(path)) from exc
    if not isinstance(manifest, dict):
        raise _invalid("fixture manifest must be a JSON object", path=str(path))

    for key, supported in (
        ("schema_version", MANIFEST_SCHEMA_VERSION),
        ("input_schema_version", INPUT_SCHEMA_VERSION),
    ):
        declared = manifest.get(key)
        if not isinstance(declared, str) or declared.split(".")[0] != supported.split(".")[0]:
            raise EngineError(
                ErrorCode.SCHEMA_MISMATCH,
                f"fixture manifest {key} is not compatible with this engine",
                {"declared": declared, "supported": supported},
            )
    # Fail closed on data rights: only datasets that declare themselves synthetic are loaded.
    if manifest.get("synthetic") is not True:
        raise EngineError(
            ErrorCode.PERMISSION_DENIED,
            "dataset is not declared synthetic; rights to use non-synthetic data have not "
            "been established for this project",
            {"dataset_id": manifest.get("dataset_id")},
        )
    tables = manifest.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(TABLE_FILES):
        raise _invalid(
            "fixture manifest must describe exactly the expected tables",
            expected=sorted(TABLE_FILES),
        )
    if not isinstance(manifest.get("dataset_id"), str):
        raise _invalid("fixture manifest needs a dataset_id")
    return manifest


def validate_tables(tables: Dict[str, pl.DataFrame]) -> None:
    """Row-level invariants that the schema alone cannot express."""
    for name, frame in tables.items():
        if frame.select(pl.struct(TABLE_KEYS[name]).is_duplicated().any()).item():
            raise _invalid(f"table '{name}' has duplicate keys", keys=TABLE_KEYS[name])

    instruments = tables["instruments"]
    if instruments.height == 0 or instruments.null_count().sum_horizontal().item():
        raise _invalid("instruments table is empty or contains nulls")
    if instruments.filter(
        (pl.col("lot_size") <= 0) | (pl.col("tick_size_paise") <= 0) | (pl.col("currency") != "INR")
    ).height:
        raise _invalid("instruments need positive lot/tick sizes and INR currency")
    known_ids = instruments["instrument_id"]

    sessions = tables["sessions"]
    if sessions.height == 0 or sessions.null_count().sum_horizontal().item():
        raise _invalid("sessions table is empty or contains nulls")
    if sessions["exchange"].n_unique() != 1:
        raise _invalid("sessions must describe exactly one exchange calendar")
    session_dates = sessions["trade_date"]

    prices = tables["prices"]
    if prices.null_count().sum_horizontal().item():
        raise _invalid("prices contain nulls; absent prices must be absent rows")
    if prices.filter(
        (pl.col("close_paise") <= 0) | (pl.col("volume") < 0) | (pl.col("traded_value_paise") < 0)
    ).height:
        raise _invalid("prices need a positive close and non-negative volume and traded value")
    if prices.filter(~pl.col("instrument_id").is_in(known_ids.implode())).height:
        raise _invalid("prices reference unknown instruments")
    if prices.filter(~pl.col("trade_date").is_in(session_dates.implode())).height:
        raise _invalid("prices exist on dates that are not exchange sessions")
    off_tick = prices.join(
        instruments.select("instrument_id", "tick_size_paise"), on="instrument_id"
    ).filter(pl.col("close_paise") % pl.col("tick_size_paise") != 0)
    if off_tick.height:
        raise _invalid("closes must be multiples of the instrument tick size")

    fundamentals = tables["fundamentals"]
    period = pl.col("fiscal_period_end")
    bad_fundamentals = fundamentals.filter(
        ~pl.col("instrument_id").is_in(known_ids.implode())
        | (pl.col("currency") != "INR")
        | (pl.col("unit") != "paise")
        | (pl.col("period_type") != "Q")
        | (pl.col("revision") < 0)
        | pl.col("ingested_at_utc").is_null()
        | (pl.col("shares_outstanding") <= 0)
        | ~period.dt.month().is_in([3, 6, 9, 12])
        | (period != period.dt.month_end())
    )
    if bad_fundamentals.height:
        raise _invalid(
            "fundamentals rows violate the contract (quarter-end periods, INR paise, known "
            "instrument, non-negative revision, positive shares, ingestion time)",
            rows=bad_fundamentals.height,
        )

    benchmarks = tables["benchmarks"]
    if (
        benchmarks.null_count().sum_horizontal().item()
        or benchmarks.filter(~pl.col("level").is_finite() | (pl.col("level") <= 0)).height
    ):
        raise _invalid("benchmark levels must be finite and positive")
    if benchmarks.filter(~pl.col("trade_date").is_in(session_dates.implode())).height:
        raise _invalid("benchmark levels exist on dates that are not exchange sessions")


class FixtureDataProvider:
    """Read-only provider over one generated fixture directory."""

    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)
        self._manifest = load_manifest(self._directory)
        self._tables = self._load_tables()
        validate_tables(self._tables)
        self._con = duckdb.connect(":memory:")
        self._load_fundamentals_into_duckdb()

    def _load_fundamentals_into_duckdb(self) -> None:
        """Give DuckDB its own copy of the fundamentals and prove it is the validated one.

        DuckDB reads the Parquet file itself (no Arrow hand-over, so pyarrow is not needed).
        The copy is then compared row by row with the frame validated above, so the
        point-in-time query cannot run over anything that was not checked.
        """
        validated = self._tables["fundamentals"]
        columns = ", ".join(f'"{name}"' for name in validated.columns)
        keys = ", ".join(f'"{name}"' for name in TABLE_KEYS["fundamentals"])
        path = self._directory / TABLE_FILES["fundamentals"]
        try:
            self._con.execute(
                f"CREATE TABLE fundamentals AS SELECT {columns} FROM read_parquet(?)",  # noqa: S608
                [str(path)],
            )
            copied = self._con.execute(f"SELECT * FROM fundamentals ORDER BY {keys}").fetchall()  # noqa: S608
        except duckdb.Error as exc:
            raise _invalid(
                "fixture table 'fundamentals' could not be loaded for querying", path=str(path)
            ) from exc
        if copied != validated.rows():
            raise _invalid(
                "fixture table 'fundamentals' changed between validation and query loading",
                path=str(path),
            )

    def _query(self, sql: str, parameters: Dict[str, Any]) -> pl.DataFrame:
        """Run a point-in-time query and return it with the declared frame schema."""
        cursor = self._con.execute(sql, parameters)
        names = [column[0] for column in cursor.description]
        frame = pl.DataFrame(
            cursor.fetchall(),
            schema={name: PIT_FRAME_SCHEMA[name] for name in names},
            orient="row",
        )
        return frame.select(list(PIT_FRAME_SCHEMA))

    def _load_tables(self) -> Dict[str, pl.DataFrame]:
        tables: Dict[str, pl.DataFrame] = {}
        for name, filename in TABLE_FILES.items():
            path = self._directory / filename
            if not path.is_file():
                raise EngineError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    f"fixture table '{name}' is missing",
                    {"path": str(path)},
                )
            try:
                frame = pl.read_parquet(path)
            except Exception as exc:
                raise _invalid(
                    f"fixture table '{name}' is not readable Parquet", path=str(path)
                ) from exc
            check_schema(name, frame, TABLE_SCHEMAS[name])
            declared = self._manifest["tables"][name]
            if frame.height != declared.get("rows") or canonical_sha256(
                name, frame
            ) != declared.get("content_sha256"):
                raise _invalid(
                    f"fixture table '{name}' does not match its manifest (rows or content hash); "
                    "regenerate with `make fixtures`",
                    table=name,
                )
            tables[name] = frame.sort(TABLE_KEYS[name])
        return tables

    # --- DataProvider ---------------------------------------------------------------------

    @property
    def dataset_id(self) -> str:
        return str(self._manifest["dataset_id"])

    @property
    def manifest(self) -> Dict[str, Any]:
        return self._manifest

    def capabilities(self) -> FrozenSet[Capability]:
        return frozenset(Capability)

    def instruments(self) -> pl.DataFrame:
        return self._tables["instruments"]

    def sessions(self) -> List[date]:
        return self._tables["sessions"]["trade_date"].to_list()

    def prices(self) -> pl.DataFrame:
        return self._tables["prices"]

    def fundamentals_as_of(self, decision_time: datetime, fallback_lag_days: int) -> pl.DataFrame:
        return self._query(
            PIT_FUNDAMENTALS_SQL,
            {"fallback_lag_days": fallback_lag_days, "decision_time": to_naive_utc(decision_time)},
        )

    def fundamentals_latest_unsafe(self, period_end_cutoff: date) -> pl.DataFrame:
        return self._query(LATEST_UNSAFE_SQL, {"period_end_cutoff": period_end_cutoff})

    def pit_coverage(self, decision_time: datetime, fallback_lag_days: int) -> Dict[str, int]:
        """How many fundamentals rows the point-in-time rule withheld at ``decision_time``."""
        row = self._con.execute(
            PIT_COVERAGE_SQL,
            {"fallback_lag_days": fallback_lag_days, "decision_time": to_naive_utc(decision_time)},
        ).fetchone()
        names = (
            "total_rows",
            "restatements_without_release_time",
            "not_yet_released",
            "release_time_estimated",
        )
        return {name: int(value) for name, value in zip(names, row or (0, 0, 0, 0))}

    def benchmark_levels(self, benchmark_id: str) -> pl.DataFrame:
        frame = self._tables["benchmarks"].filter(pl.col("benchmark_id") == benchmark_id)
        if frame.height == 0:
            raise _invalid(
                "unknown benchmark; only fixture benchmarks are available",
                requested=benchmark_id,
                available=sorted(self._tables["benchmarks"]["benchmark_id"].unique().to_list()),
            )
        return frame

    def describe(self) -> Dict[str, object]:
        manifest = self._manifest
        return {
            "dataset_id": manifest["dataset_id"],
            "synthetic": True,
            "data_rights": manifest.get("data_rights"),
            "market": manifest.get("market"),
            "generator": manifest.get("generator"),
            "coverage": manifest.get("coverage"),
            "benchmarks": manifest.get("benchmarks"),
            "tables": {
                name: {"rows": entry["rows"], "content_sha256": entry["content_sha256"]}
                for name, entry in sorted(manifest["tables"].items())
            },
            "special_cases": manifest.get("special_cases"),
        }

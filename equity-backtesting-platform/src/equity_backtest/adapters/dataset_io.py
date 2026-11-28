"""Reading and writing datasets on disk.

A dataset is a directory:

    manifest.json           identity, schema version, content hash, file list
    calendar.json           trading calendar
    instruments.json        instrument master (fixture contract)
    corporate_actions.json  splits, bonuses, dividends, delistings
    fee_schedules.json      effective-dated charges (fixture contract)
    benchmark.json          benchmark description, when there is one
    bars.parquet | bars.csv           one row per bar revision
    benchmark.parquet | benchmark.csv

Parquet is the working format. CSV exists so that small fixtures can be read and edited
by hand; it carries prices as decimal rupee strings instead of integer units.

Tabular data passes through Polars, where the checks that do not need the calendar or the
instrument master run on whole columns: types, nulls, schema versions, OHLC ordering,
timestamp ordering and duplicate keys. Problems are counted by category and the load
fails; nothing is dropped. ``Dataset.build`` then applies the cross-record rules.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import polars as pl

from .._version import SCHEMA_VERSION
from ..domain.calendar import TradingCalendar
from ..domain.contracts import (
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Instrument,
    check_schema_version,
)
from ..domain.costs import FeeSchedule, FeeScheduleBook
from ..domain.dataset import Dataset
from ..domain.money import fmt_e4, to_e4
from ..domain.timeutil import fmt_ts, from_epoch_us, parse_date, parse_ts, to_epoch_us
from ..errors import BacktestError, ErrorCode

TS = pl.Datetime("us", "UTC")
BAR_SCHEMA: dict[str, Any] = {
    "instrument_id": pl.Utf8,
    "session_date": pl.Date,
    "revision": pl.Int32,
    "open_e4": pl.Int64,
    "high_e4": pl.Int64,
    "low_e4": pl.Int64,
    "close_e4": pl.Int64,
    "volume": pl.Int64,
    "as_of": TS,
    "available_at": TS,
    "ingested_at": TS,
    "source": pl.Utf8,
    "schema_version": pl.Utf8,
}
BAR_NULLABLE = frozenset({"ingested_at"})
BENCHMARK_SCHEMA: dict[str, Any] = {
    "session_date": pl.Date,
    "level_e4": pl.Int64,
    "as_of": TS,
    "available_at": TS,
}
_BAR_CSV = (
    "instrument_id",
    "session_date",
    "revision",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "as_of",
    "available_at",
    "ingested_at",
    "source",
    "schema_version",
)
_BENCHMARK_CSV = ("session_date", "level", "as_of", "available_at")
_SAMPLE = 3


def _unavailable(message: str, path: Path, **details: Any) -> BacktestError:
    return BacktestError(ErrorCode.SOURCE_UNAVAILABLE, message, path=str(path), **details)


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _unavailable(f"cannot read {path.name}: {exc.strerror or exc}", path) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise BacktestError(
            ErrorCode.INVALID_INPUT, f"{path.name} is not valid JSON: {exc.msg}", path=str(path)
        ) from exc


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# -- frames -----------------------------------------------------------------------


def _ts_frame(rows: dict[str, list[Any]], schema: Mapping[str, Any]) -> pl.DataFrame:
    """Build a frame from plain columns; timestamps arrive as epoch microseconds."""
    plain = {name: (pl.Int64 if dtype == TS else dtype) for name, dtype in schema.items()}
    frame = pl.DataFrame(rows, schema=plain)
    return frame.with_columns(
        [
            pl.col(name).cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
            for name, dtype in schema.items()
            if dtype == TS
        ]
    )


def bars_to_frame(bars: tuple[Bar, ...]) -> pl.DataFrame:
    columns: dict[str, list[Any]] = {name: [] for name in BAR_SCHEMA}
    for bar in bars:
        columns["instrument_id"].append(bar.instrument_id)
        columns["session_date"].append(bar.session_date)
        columns["revision"].append(bar.revision)
        columns["open_e4"].append(bar.open_e4)
        columns["high_e4"].append(bar.high_e4)
        columns["low_e4"].append(bar.low_e4)
        columns["close_e4"].append(bar.close_e4)
        columns["volume"].append(bar.volume)
        columns["as_of"].append(to_epoch_us(bar.as_of))
        columns["available_at"].append(to_epoch_us(bar.available_at))
        columns["ingested_at"].append(
            None if bar.ingested_at is None else to_epoch_us(bar.ingested_at)
        )
        columns["source"].append(bar.source)
        columns["schema_version"].append(bar.schema_version)
    return _ts_frame(columns, BAR_SCHEMA)


def _benchmark_to_frame(points: tuple[BenchmarkPoint, ...]) -> pl.DataFrame:
    return _ts_frame(
        {
            "session_date": [p.session_date for p in points],
            "level_e4": [p.level_e4 for p in points],
            "as_of": [to_epoch_us(p.as_of) for p in points],
            "available_at": [to_epoch_us(p.available_at) for p in points],
        },
        BENCHMARK_SCHEMA,
    )


def _read_csv(path: Path, expected: tuple[str, ...]) -> list[dict[str, str]]:
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            header = tuple(reader.fieldnames or ())
            rows = list(reader)
    except OSError as exc:
        raise _unavailable(f"cannot read {path.name}: {exc.strerror or exc}", path) from exc
    if set(header) != set(expected):
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{path.name} does not have the expected columns",
            path=str(path),
            missing=sorted(set(expected) - set(header)),
            unexpected=sorted(set(header) - set(expected)),
        )
    return rows


def _csv_error(path: Path, line: int, exc: BacktestError) -> BacktestError:
    return BacktestError(
        exc.code,
        f"{path.name} line {line}: {exc.message}",
        path=str(path),
        line=line,
        **exc.details,
    )


def _bars_frame_from_csv(path: Path) -> pl.DataFrame:
    columns: dict[str, list[Any]] = {name: [] for name in BAR_SCHEMA}
    for number, row in enumerate(_read_csv(path, _BAR_CSV), start=2):
        try:
            columns["instrument_id"].append(row["instrument_id"])
            columns["session_date"].append(parse_date(row["session_date"], "session_date"))
            columns["revision"].append(int(row["revision"] or 0))
            for name in ("open", "high", "low", "close"):
                columns[f"{name}_e4"].append(to_e4(row[name], name))
            columns["volume"].append(int(row["volume"]))
            columns["as_of"].append(to_epoch_us(parse_ts(row["as_of"], "as_of")))
            columns["available_at"].append(
                to_epoch_us(parse_ts(row["available_at"], "available_at"))
            )
            ingested = row["ingested_at"]
            columns["ingested_at"].append(
                to_epoch_us(parse_ts(ingested, "ingested_at")) if ingested else None
            )
            columns["source"].append(row["source"])
            columns["schema_version"].append(row["schema_version"])
        except BacktestError as exc:
            raise _csv_error(path, number, exc) from exc
        except ValueError as exc:
            raise BacktestError(
                ErrorCode.INVALID_INPUT,
                f"{path.name} line {number}: {exc}",
                path=str(path),
                line=number,
            ) from exc
    return _ts_frame(columns, BAR_SCHEMA)


def _benchmark_frame_from_csv(path: Path) -> pl.DataFrame:
    columns: dict[str, list[Any]] = {name: [] for name in BENCHMARK_SCHEMA}
    for number, row in enumerate(_read_csv(path, _BENCHMARK_CSV), start=2):
        try:
            columns["session_date"].append(parse_date(row["session_date"], "session_date"))
            columns["level_e4"].append(to_e4(row["level"], "level"))
            columns["as_of"].append(to_epoch_us(parse_ts(row["as_of"], "as_of")))
            columns["available_at"].append(
                to_epoch_us(parse_ts(row["available_at"], "available_at"))
            )
        except BacktestError as exc:
            raise _csv_error(path, number, exc) from exc
    return _ts_frame(columns, BENCHMARK_SCHEMA)


def _read_parquet(path: Path, schema: Mapping[str, Any]) -> pl.DataFrame:
    try:
        frame = pl.read_parquet(path)
    except OSError as exc:
        raise _unavailable(f"cannot read {path.name}: {exc}", path) from exc
    except Exception as exc:  # Polars raises its own types for a corrupt or foreign file.
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{path.name} is not a readable Parquet file: {type(exc).__name__}",
            path=str(path),
        ) from exc
    found = dict(frame.schema)
    if set(found) != set(schema):
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{path.name} does not have the expected columns",
            path=str(path),
            missing=sorted(set(schema) - set(found)),
            unexpected=sorted(set(found) - set(schema)),
        )
    wrong = {
        name: {"expected": str(schema[name]), "found": str(found[name])}
        for name in schema
        if found[name] != schema[name]
    }
    if wrong:
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{path.name} has columns of the wrong type",
            path=str(path),
            columns=wrong,
        )
    return frame


# -- column-level validation ------------------------------------------------------


def check_bars_frame(frame: pl.DataFrame) -> list[dict[str, Any]]:
    """Column-level problems in a bars frame, counted by category."""
    issues: list[dict[str, Any]] = []

    def add(code: str, message: str, mask: pl.Expr) -> None:
        bad = frame.filter(mask)
        if bad.height:
            sample = bad.head(_SAMPLE).select(["instrument_id", "session_date", "revision"])
            issues.append(
                {
                    "code": code,
                    "message": f"{bad.height} bar(s): {message}",
                    "count": bad.height,
                    "sample": [
                        {
                            "instrument_id": row["instrument_id"],
                            "session_date": None
                            if row["session_date"] is None
                            else row["session_date"].isoformat(),
                            "revision": row["revision"],
                        }
                        for row in sample.to_dicts()
                    ],
                }
            )

    required = [name for name in BAR_SCHEMA if name not in BAR_NULLABLE]
    add(
        "NULL_IN_REQUIRED_COLUMN",
        "a required column is empty",
        pl.any_horizontal([pl.col(name).is_null() for name in required]),
    )
    complete = frame.drop_nulls(required)
    if complete.height != frame.height:
        return issues  # the remaining checks would only repeat the same rows
    add(
        "NON_POSITIVE_PRICE",
        "a price is zero or negative",
        pl.min_horizontal("open_e4", "high_e4", "low_e4", "close_e4") <= 0,
    )
    add(
        "OHLC_INCONSISTENT",
        "high/low do not contain open and close",
        (pl.col("high_e4") < pl.max_horizontal("open_e4", "close_e4"))
        | (pl.col("low_e4") > pl.min_horizontal("open_e4", "close_e4")),
    )
    add("NEGATIVE_VOLUME", "volume is negative", pl.col("volume") < 0)
    add("NEGATIVE_REVISION", "revision is negative", pl.col("revision") < 0)
    add(
        "AVAILABLE_BEFORE_AS_OF",
        "available_at is earlier than as_of",
        pl.col("available_at") < pl.col("as_of"),
    )
    add(
        "DUPLICATE_BAR",
        "the same instrument, session and revision appears more than once",
        pl.struct(["instrument_id", "session_date", "revision"]).is_duplicated(),
    )
    return issues


def _check_schema_versions(frame: pl.DataFrame, what: str) -> None:
    versions = frame.get_column("schema_version").drop_nulls().unique().to_list()
    unknown = sorted(version for version in versions if version != SCHEMA_VERSION)
    if unknown:
        raise BacktestError(
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"{what} contains rows written under schema version(s) {unknown}; this build "
            f"reads {SCHEMA_VERSION!r}",
            found=unknown,
            expected=SCHEMA_VERSION,
        )


def frame_to_bars(frame: pl.DataFrame, what: str = "bars") -> tuple[Bar, ...]:
    """Validate a bars frame column-wise and turn its rows into ``Bar`` records."""
    _check_schema_versions(frame, what)
    issues = check_bars_frame(frame)
    if issues:
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{what} failed column checks with {len(issues)} kind(s) of problem; "
            f"first: {issues[0]['message']}",
            issue_count=len(issues),
            issues=issues,
        )
    plain = frame.with_columns(
        [pl.col(name).dt.epoch("us") for name in ("as_of", "available_at", "ingested_at")]
    )
    bars = []
    for row in plain.iter_rows(named=True):
        ingested = row["ingested_at"]
        bars.append(
            Bar(
                instrument_id=row["instrument_id"],
                session_date=row["session_date"],
                open_e4=row["open_e4"],
                high_e4=row["high_e4"],
                low_e4=row["low_e4"],
                close_e4=row["close_e4"],
                volume=row["volume"],
                as_of=from_epoch_us(row["as_of"]),
                available_at=from_epoch_us(row["available_at"]),
                source=row["source"],
                revision=row["revision"],
                ingested_at=None if ingested is None else from_epoch_us(ingested),
                schema_version=row["schema_version"],
            )
        )
    return tuple(bars)


def _frame_to_points(frame: pl.DataFrame) -> tuple[BenchmarkPoint, ...]:
    if frame.null_count().sum_horizontal().item():
        raise BacktestError(ErrorCode.INVALID_INPUT, "benchmark has empty cells")
    plain = frame.sort("session_date").with_columns(
        [pl.col(name).dt.epoch("us") for name in ("as_of", "available_at")]
    )
    return tuple(
        BenchmarkPoint(
            session_date=row["session_date"],
            level_e4=row["level_e4"],
            as_of=from_epoch_us(row["as_of"]),
            available_at=from_epoch_us(row["available_at"]),
        )
        for row in plain.iter_rows(named=True)
    )


# -- datasets ---------------------------------------------------------------------


def write_dataset(dataset: Dataset, directory: str | Path, bars_format: str = "parquet") -> Path:
    """Write ``dataset`` to ``directory``, replacing the dataset files already there."""
    if bars_format not in ("parquet", "csv"):
        raise BacktestError(
            ErrorCode.CONFIG_INVALID,
            f"unknown bars format {bars_format!r}",
            allowed=["parquet", "csv"],
        )
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    for stale in (
        "bars.parquet",
        "bars.csv",
        "benchmark.parquet",
        "benchmark.csv",
        "benchmark.json",
    ):
        (out / stale).unlink(missing_ok=True)

    files = ["calendar.json", "instruments.json", "corporate_actions.json", "fee_schedules.json"]
    _write_json(out / "calendar.json", dataset.calendar.to_dict())
    _write_json(
        out / "instruments.json",
        {
            "schema_version": SCHEMA_VERSION,
            "instruments": [
                dataset.instruments[key].to_dict() for key in sorted(dataset.instruments)
            ],
        },
    )
    _write_json(
        out / "corporate_actions.json",
        {
            "schema_version": SCHEMA_VERSION,
            "corporate_actions": [action.to_dict() for action in dataset.corporate_actions],
        },
    )
    _write_json(
        out / "fee_schedules.json",
        {"schema_version": SCHEMA_VERSION, "fee_schedules": dataset.fee_schedules.to_list()},
    )
    if bars_format == "parquet":
        bars_to_frame(dataset.bars).write_parquet(out / "bars.parquet")
    else:
        _write_bars_csv(out / "bars.csv", dataset.bars)
    files.append(f"bars.{bars_format}")
    if dataset.benchmark is not None:
        _write_json(out / "benchmark.json", dataset.benchmark.describe())
        files.append("benchmark.json")
        if bars_format == "parquet":
            _benchmark_to_frame(dataset.benchmark.points).write_parquet(out / "benchmark.parquet")
        else:
            _write_benchmark_csv(out / "benchmark.csv", dataset.benchmark.points)
        files.append(f"benchmark.{bars_format}")
    _write_json(
        out / "manifest.json",
        {
            "schema_version": SCHEMA_VERSION,
            "dataset_id": dataset.dataset_id,
            "source": dataset.source,
            "content_hash": dataset.content_hash,
            "metadata": dict(dataset.metadata),
            "files": sorted(files),
        },
    )
    return out


def _write_bars_csv(path: Path, bars: tuple[Bar, ...]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(_BAR_CSV)
        for bar in bars:
            writer.writerow(
                [
                    bar.instrument_id,
                    bar.session_date.isoformat(),
                    bar.revision,
                    fmt_e4(bar.open_e4),
                    fmt_e4(bar.high_e4),
                    fmt_e4(bar.low_e4),
                    fmt_e4(bar.close_e4),
                    bar.volume,
                    fmt_ts(bar.as_of),
                    fmt_ts(bar.available_at),
                    fmt_ts(bar.ingested_at) if bar.ingested_at else "",
                    bar.source,
                    bar.schema_version,
                ]
            )


def _write_benchmark_csv(path: Path, points: tuple[BenchmarkPoint, ...]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(_BENCHMARK_CSV)
        for point in points:
            writer.writerow(
                [
                    point.session_date.isoformat(),
                    fmt_e4(point.level_e4),
                    fmt_ts(point.as_of),
                    fmt_ts(point.available_at),
                ]
            )


def _one_of(directory: Path, stem: str) -> Path | None:
    parquet, text = directory / f"{stem}.parquet", directory / f"{stem}.csv"
    if parquet.exists() and text.exists():
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            f"{directory} holds both {parquet.name} and {text.name}; keep one",
            path=str(directory),
        )
    if parquet.exists():
        return parquet
    return text if text.exists() else None


def _records(path: Path, key: str) -> list[Mapping[str, Any]]:
    data = _read_json(path)
    if not isinstance(data, Mapping):
        raise BacktestError(
            ErrorCode.INVALID_INPUT, f"{path.name} must hold a JSON object", path=str(path)
        )
    check_schema_version(data, path.name)
    records = data.get(key)
    if not isinstance(records, list):
        raise BacktestError(
            ErrorCode.INVALID_INPUT, f"{path.name} has no list called {key!r}", path=str(path)
        )
    return records


def load_dataset(directory: str | Path) -> Dataset:
    """Read, validate and assemble the dataset in ``directory``."""
    root = Path(directory)
    if not root.is_dir():
        raise _unavailable(f"dataset directory {root} does not exist", root)
    manifest = _read_json(root / "manifest.json")
    if not isinstance(manifest, Mapping):
        raise BacktestError(ErrorCode.INVALID_INPUT, "manifest.json must hold a JSON object")
    check_schema_version(manifest, "dataset manifest")

    calendar = TradingCalendar.from_dict(_read_json(root / "calendar.json"))
    instruments = [
        Instrument.from_dict(item) for item in _records(root / "instruments.json", "instruments")
    ]
    actions = [
        CorporateAction.from_dict(item)
        for item in _records(root / "corporate_actions.json", "corporate_actions")
    ]
    schedules = FeeScheduleBook(
        [
            FeeSchedule.from_dict(item)
            for item in _records(root / "fee_schedules.json", "fee_schedules")
        ]
    )

    bars_path = _one_of(root, "bars")
    if bars_path is None:
        raise _unavailable(f"{root} has neither bars.parquet nor bars.csv", root)
    frame = (
        _read_parquet(bars_path, BAR_SCHEMA)
        if bars_path.suffix == ".parquet"
        else _bars_frame_from_csv(bars_path)
    )
    bars = frame_to_bars(frame, bars_path.name)

    benchmark = None
    if (root / "benchmark.json").exists():
        description = _read_json(root / "benchmark.json")
        check_schema_version(description, "benchmark.json")
        points_path = _one_of(root, "benchmark")
        if points_path is None:
            raise _unavailable(
                f"{root} describes a benchmark but has no benchmark.parquet or benchmark.csv",
                root,
            )
        points_frame = (
            _read_parquet(points_path, BENCHMARK_SCHEMA)
            if points_path.suffix == ".parquet"
            else _benchmark_frame_from_csv(points_path)
        )
        try:
            benchmark = Benchmark(
                benchmark_id=str(description["benchmark_id"]),
                name=str(description["name"]),
                kind=str(description["kind"]),
                source=str(description["source"]),
                points=_frame_to_points(points_frame),
            )
        except KeyError as exc:
            raise BacktestError(
                ErrorCode.INVALID_INPUT, f"benchmark.json is missing field {exc.args[0]!r}"
            ) from exc

    dataset = Dataset.build(
        dataset_id=str(manifest.get("dataset_id", root.name)),
        source=str(manifest.get("source", "unknown")),
        calendar=calendar,
        instruments=instruments,
        bars=bars,
        corporate_actions=actions,
        fee_schedules=schedules,
        benchmark=benchmark,
        metadata=manifest.get("metadata") or {},
    )
    recorded = manifest.get("content_hash")
    if recorded is not None and recorded != dataset.content_hash:
        raise BacktestError(
            ErrorCode.INVALID_INPUT,
            "the dataset's content does not match the hash in its manifest; a file was "
            "changed after the dataset was written",
            path=str(root),
            recorded=recorded,
            computed=dataset.content_hash,
        )
    return dataset

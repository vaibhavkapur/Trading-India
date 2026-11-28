"""The on-disk dataset contract: what is written, what is accepted, what is refused."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from equity_backtest.adapters.dataset_io import (
    BAR_SCHEMA,
    bars_to_frame,
    check_bars_frame,
    frame_to_bars,
    load_dataset,
    write_dataset,
)
from equity_backtest.adapters.synthetic import SyntheticSpec, generate_dataset
from equity_backtest.errors import BacktestError, ErrorCode

SMALL = SyntheticSpec(seed=3, start=date(2024, 1, 1), end=date(2024, 3, 29), instruments=3)


@pytest.fixture()
def small():
    return generate_dataset(SMALL)


@pytest.fixture()
def small_dir(small, tmp_path) -> Path:
    return write_dataset(small, tmp_path / "small")


def _edit_json(path: Path, edit) -> None:
    data = json.loads(path.read_text())
    edit(data)
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("bars_format", ["parquet", "csv"])
def test_a_dataset_round_trips_through_either_format(small, tmp_path, bars_format):
    directory = write_dataset(small, tmp_path / "out", bars_format=bars_format)
    loaded = load_dataset(directory)

    assert loaded.content_hash == small.content_hash
    assert loaded.bars == small.bars
    assert loaded.corporate_actions == small.corporate_actions
    assert loaded.calendar == small.calendar
    assert loaded.summary() == small.summary()
    manifest = json.loads((directory / "manifest.json").read_text())
    assert manifest["schema_version"] == "1.0.0"
    assert manifest["content_hash"] == small.content_hash
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [*manifest["files"], "manifest.json"]
    )


def test_writing_again_in_another_format_leaves_one_set_of_bars(small, tmp_path):
    directory = write_dataset(small, tmp_path / "out", bars_format="csv")
    write_dataset(small, directory, bars_format="parquet")

    assert not (directory / "bars.csv").exists()
    assert load_dataset(directory).content_hash == small.content_hash


def test_the_stored_bar_schema_is_fixed(small_dir):
    frame = pl.read_parquet(small_dir / "bars.parquet")

    assert dict(frame.schema) == BAR_SCHEMA
    assert str(frame.schema["as_of"]) == "Datetime(time_unit='us', time_zone='UTC')"
    assert frame["open_e4"].dtype == pl.Int64  # prices are integers on disk too


def test_csv_prices_are_decimal_rupees_not_floats(small, tmp_path):
    directory = write_dataset(small, tmp_path / "out", bars_format="csv")
    header, first = (directory / "bars.csv").read_text().splitlines()[:2]

    assert header.split(",")[3:7] == ["open", "high", "low", "close"]
    assert all(len(value.split(".")[1]) == 4 for value in first.split(",")[3:7])


def test_a_missing_directory_or_file_is_source_unavailable(small_dir, tmp_path):
    with pytest.raises(BacktestError) as caught:
        load_dataset(tmp_path / "nowhere")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE

    for name in ("calendar.json", "bars.parquet", "instruments.json", "fee_schedules.json"):
        copy = tmp_path / f"without-{name}"
        write_dataset(load_dataset(small_dir), copy)
        (copy / name).unlink()
        with pytest.raises(BacktestError) as caught:
            load_dataset(copy)
        assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE, name


def test_a_changed_bar_no_longer_matches_the_manifest_hash(small_dir):
    path = small_dir / "bars.parquet"
    frame = pl.read_parquet(path)
    first = frame.row(0, named=True)
    changed = frame.with_columns(
        pl.when(
            (pl.col("instrument_id") == first["instrument_id"])
            & (pl.col("session_date") == first["session_date"])
        )
        .then(pl.col("volume") + 1)
        .otherwise(pl.col("volume"))
        .alias("volume")
    )
    changed.write_parquet(path)

    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert "does not match the hash" in caught.value.message


@pytest.mark.parametrize(
    "name",
    [
        "manifest.json",
        "calendar.json",
        "instruments.json",
        "corporate_actions.json",
        "fee_schedules.json",
        "benchmark.json",
    ],
)
def test_every_json_file_is_checked_for_its_schema_version(small_dir, name):
    _edit_json(small_dir / name, lambda data: data.update(schema_version="2.0.0"))

    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert caught.value.code is ErrorCode.SCHEMA_VERSION_MISMATCH


def test_bars_written_under_another_schema_version_are_refused(small_dir):
    path = small_dir / "bars.parquet"
    pl.read_parquet(path).with_columns(pl.lit("0.9.0").alias("schema_version")).write_parquet(path)

    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert caught.value.code is ErrorCode.SCHEMA_VERSION_MISMATCH


def test_a_parquet_file_with_the_wrong_columns_or_types_is_refused(small_dir):
    path = small_dir / "bars.parquet"
    original = pl.read_parquet(path)

    original.drop("available_at").write_parquet(path)
    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert caught.value.details["missing"] == ["available_at"]

    original.with_columns(pl.col("close_e4").cast(pl.Float64)).write_parquet(path)
    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert "close_e4" in caught.value.details["columns"]

    path.write_bytes(b"this is not parquet")
    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_column_checks_count_each_kind_of_problem(small):
    frame = bars_to_frame(small.bars)
    assert check_bars_frame(frame) == []

    key = (pl.col("instrument_id") == frame["instrument_id"][0]) & (
        pl.col("session_date") == frame["session_date"][0]
    )

    def with_change(column, value):
        return frame.with_columns(pl.when(key).then(value).otherwise(pl.col(column)).alias(column))

    cases = {
        "NON_POSITIVE_PRICE": with_change("low_e4", pl.lit(0)),
        "OHLC_INCONSISTENT": with_change("high_e4", pl.col("low_e4") - 1),
        "NEGATIVE_VOLUME": with_change("volume", pl.lit(-5)),
        "AVAILABLE_BEFORE_AS_OF": with_change(
            "available_at", pl.col("as_of") - timedelta(minutes=1)
        ),
        "DUPLICATE_BAR": pl.concat([frame, frame.head(2)]),
        "NULL_IN_REQUIRED_COLUMN": with_change("close_e4", pl.lit(None, dtype=pl.Int64)),
    }
    for code, broken in cases.items():
        codes = [issue["code"] for issue in check_bars_frame(broken)]
        assert code in codes, code
        with pytest.raises(BacktestError) as caught:
            frame_to_bars(broken)
        assert caught.value.code is ErrorCode.INVALID_INPUT
        assert caught.value.details["issues"][0]["sample"]


def test_a_bad_csv_cell_is_reported_with_its_line_number(small, tmp_path):
    directory = write_dataset(small, tmp_path / "out", bars_format="csv")
    path = directory / "bars.csv"
    lines = path.read_text().splitlines()

    for column, value in ((3, "101.123456"), (3, "1e2x"), (7, "many"), (8, "2024-01-01T10:00:00")):
        cells = lines[3].split(",")
        cells[column] = value
        path.write_text("\n".join([*lines[:3], ",".join(cells), *lines[4:]]) + "\n")
        with pytest.raises(BacktestError) as caught:
            load_dataset(directory)
        assert caught.value.code is ErrorCode.INVALID_INPUT, value
        assert caught.value.details["line"] == 4

    path.write_text("\n".join(lines).replace("open,high", "opening,high") + "\n")
    with pytest.raises(BacktestError) as caught:
        load_dataset(directory)
    assert caught.value.details["missing"] == ["open"]


def test_a_directory_with_both_bar_formats_is_ambiguous_and_refused(small, tmp_path):
    directory = write_dataset(small, tmp_path / "out", bars_format="csv")
    bars_to_frame(small.bars).write_parquet(directory / "bars.parquet")

    with pytest.raises(BacktestError) as caught:
        load_dataset(directory)
    assert "keep one" in caught.value.message


def test_cross_record_problems_are_found_after_loading(small_dir):
    _edit_json(small_dir / "manifest.json", lambda data: data.pop("content_hash"))
    _edit_json(
        small_dir / "instruments.json",
        lambda data: data["instruments"][0].update(delisted_on="2024-03-01"),
    )
    with pytest.raises(BacktestError) as caught:
        load_dataset(small_dir)

    codes = {issue["code"] for issue in caught.value.details["issues"]}
    assert {"BAR_OUTSIDE_LISTING", "DELISTING_UNRESOLVED"} <= codes
    assert caught.value.details["issue_count"] > 1

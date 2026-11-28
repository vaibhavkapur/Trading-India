"""The committed synthetic dataset: layout, manifest, reproducibility and planted cases."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Dict

import polars as pl
import pytest

from conftest import FIXTURES_DIR
from factor_engine.adapters.cost_schedule import load_cost_schedule
from factor_engine.adapters.fixture_generator import (
    BENCHMARK_ID,
    COST_SCHEDULE_FILE,
    FixtureSpec,
    generate_tables,
)
from factor_engine.adapters.fixture_io import (
    MANIFEST_FILE,
    MANIFEST_SCHEMA_VERSION,
    TABLE_FILES,
    canonical_sha256,
    file_sha256,
)
from factor_engine.domain.schemas import INPUT_SCHEMA_VERSION, TABLE_KEYS, TABLE_SCHEMAS


@pytest.fixture(scope="module")
def manifest() -> Dict[str, Any]:
    loaded: Dict[str, Any] = json.loads((FIXTURES_DIR / MANIFEST_FILE).read_text(encoding="utf-8"))
    return loaded


@pytest.fixture(scope="module")
def tables() -> Dict[str, pl.DataFrame]:
    return {name: pl.read_parquet(FIXTURES_DIR / file) for name, file in TABLE_FILES.items()}


def test_directory_holds_exactly_the_declared_files() -> None:
    present = sorted(p.name for p in FIXTURES_DIR.iterdir())
    assert present == sorted([MANIFEST_FILE, COST_SCHEDULE_FILE, *TABLE_FILES.values()])


def test_manifest_declares_versions_rights_and_coverage(manifest: Dict[str, Any]) -> None:
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
    assert manifest["input_schema_version"] == INPUT_SCHEMA_VERSION
    assert manifest["synthetic"] is True
    assert "no exchange, broker or vendor data" in manifest["data_rights"]
    assert manifest["market"] == {"country": "IN", "exchange": "NSE", "segment": "cash-equity"}
    assert manifest["dataset_id"].startswith("syn-in-eq-")
    assert isinstance(manifest["generator"]["seed"], int)
    assert "Not affiliated with" in manifest["benchmarks"][BENCHMARK_ID]
    assert set(manifest["tables"]) == set(TABLE_FILES)


def test_tables_match_the_versioned_schemas_and_manifest_hashes(
    manifest: Dict[str, Any], tables: Dict[str, pl.DataFrame]
) -> None:
    for name, frame in tables.items():
        declared = manifest["tables"][name]
        assert dict(frame.schema) == TABLE_SCHEMAS[name], name
        assert declared["file"] == TABLE_FILES[name]
        assert declared["rows"] == frame.height > 0
        assert declared["content_sha256"] == canonical_sha256(name, frame), name
        assert declared["schema"] == {col: str(dtype) for col, dtype in frame.schema.items()}
        assert not frame.select(pl.struct(TABLE_KEYS[name]).is_duplicated().any()).item(), name


def test_coverage_block_matches_the_tables(
    manifest: Dict[str, Any], tables: Dict[str, pl.DataFrame]
) -> None:
    sessions = tables["sessions"]["trade_date"].sort().to_list()
    assert manifest["coverage"] == {
        "first_session": sessions[0].isoformat(),
        "last_session": sessions[-1].isoformat(),
        "sessions": len(sessions),
        "instruments": tables["instruments"].height,
    }
    assert all(day.weekday() < 5 for day in sessions)
    # The benchmark has a level on every session, and only on sessions.
    assert tables["benchmarks"]["trade_date"].sort().to_list() == sessions
    assert tables["benchmarks"]["benchmark_id"].unique().to_list() == [BENCHMARK_ID]


def test_dataset_is_reproducible_from_its_seed(manifest: Dict[str, Any]) -> None:
    """A clean checkout can regenerate byte-equivalent table contents from the seed alone."""
    regenerated, special_cases = generate_tables(FixtureSpec(seed=manifest["generator"]["seed"]))
    for name, frame in regenerated.items():
        assert canonical_sha256(name, frame) == manifest["tables"][name]["content_sha256"], name
    assert special_cases == manifest["special_cases"]


def test_a_different_seed_gives_a_different_dataset(manifest: Dict[str, Any]) -> None:
    other, _ = generate_tables(FixtureSpec(seed=manifest["generator"]["seed"] + 1))
    assert (
        canonical_sha256("prices", other["prices"])
        != manifest["tables"]["prices"]["content_sha256"]
    )


def test_cost_schedule_matches_the_manifest_and_is_marked_synthetic(
    manifest: Dict[str, Any],
) -> None:
    path = FIXTURES_DIR / COST_SCHEDULE_FILE
    assert manifest["cost_schedule"] == {
        "file": COST_SCHEDULE_FILE,
        "file_sha256": file_sha256(path),
    }
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["synthetic"] is True and document["currency"] == "INR"
    assert "not a statutory or broker reference" in document["notes"]
    # Rates are decimal strings so they stay exact.
    for entry in document["entries"]:
        rates = {k: v for k, v in entry.items() if not k.startswith("effective_")}
        assert all(isinstance(value, str) for value in rates.values())
    assert load_cost_schedule(path).schedule_id == document["schedule_id"]


def test_identifiers_are_visibly_synthetic(tables: Dict[str, pl.DataFrame]) -> None:
    instruments = tables["instruments"]
    assert instruments["instrument_id"].str.starts_with("SYN-EQ-").all()
    assert instruments["symbol"].str.starts_with("SYN").all()
    # "ZZ" is a user-assigned ISO 3166 prefix: these cannot collide with a real ISIN.
    assert instruments["isin"].str.starts_with("ZZ").all()
    assert instruments["currency"].unique().to_list() == ["INR"]
    assert instruments["exchange"].unique().to_list() == ["NSE"]
    assert tables["fundamentals"]["source"].unique().to_list() == ["synthetic-generator"]


def test_money_columns_are_integer_paise_on_the_tick(tables: Dict[str, pl.DataFrame]) -> None:
    prices = tables["prices"].join(
        tables["instruments"].select("instrument_id", "tick_size_paise"), on="instrument_id"
    )
    assert prices.filter(pl.col("close_paise") % pl.col("tick_size_paise") != 0).height == 0
    assert prices.filter(pl.col("close_paise") <= 0).height == 0
    assert tables["fundamentals"]["unit"].unique().to_list() == ["paise"]
    assert tables["fundamentals"]["currency"].unique().to_list() == ["INR"]


def test_planted_special_cases_are_present(
    manifest: Dict[str, Any], tables: Dict[str, pl.DataFrame]
) -> None:
    cases = manifest["special_cases"]
    instruments, prices, fundamentals = (
        tables["instruments"],
        tables["prices"],
        tables["fundamentals"],
    )

    def of(frame: pl.DataFrame, instrument: str) -> pl.DataFrame:
        return frame.filter(pl.col("instrument_id") == instrument)

    assert of(instruments, cases["non_eq_series"])["series"].item() != "EQ"
    assert of(fundamentals, cases["no_fundamentals"]).height == 0
    assert of(fundamentals, cases["negative_book_equity"])["book_equity_paise"].min() < 0
    assert of(fundamentals, cases["null_total_debt"])["total_debt_paise"].null_count() > 0
    for instrument in cases["null_published_at"]:
        assert of(fundamentals, instrument)["published_at_utc"].null_count() > 0

    gap = cases["fundamentals_gap"]
    periods = of(fundamentals, gap["instrument_id"])["fiscal_period_end"].to_list()
    assert date.fromisoformat(gap["missing_quarter"]) not in periods and periods

    for instrument, listed in cases["late_listings"].items():
        listing = date.fromisoformat(listed)
        assert of(instruments, instrument)["listing_date"].item() == listing
        assert of(prices, instrument)["trade_date"].min() >= listing

    halt = cases["suspended"]
    start, end = date.fromisoformat(halt["from"]), date.fromisoformat(halt["to"])
    halted = of(prices, halt["instrument_id"])
    assert halted.filter(pl.col("trade_date").is_between(start, end)).height == 0
    assert halted.filter(pl.col("trade_date") < start).height > 0
    assert halted.filter(pl.col("trade_date") > end).height > 0

    restated = of(fundamentals, cases["restated_march_2021_released_2021_09_20"]).filter(
        pl.col("fiscal_period_end") == date(2021, 3, 31)
    )
    assert restated.sort("revision")["revision"].to_list() == [0, 1]
    revised = restated.filter(pl.col("revision") == 1)
    assert revised["published_at_utc"].item().date() == date(2021, 9, 20)
    original = restated.filter(pl.col("revision") == 0)
    assert revised["net_profit_paise"].item() != original["net_profit_paise"].item()

    late = cases["march_2021_released_after_close_on"]
    released = (
        of(fundamentals, late["instrument_id"])
        .filter((pl.col("fiscal_period_end") == date(2021, 3, 31)) & (pl.col("revision") == 0))[
            "published_at_utc"
        ]
        .item()
    )
    # 10:30 UTC is 16:00 IST: after the 15:30 IST close of that session.
    assert released == datetime(2021, 6, 30, 10, 30)
    assert late["released_at_utc"] == "2021-06-30T10:30:00Z"
    assert date.fromisoformat(late["session"]) in tables["sessions"]["trade_date"].to_list()

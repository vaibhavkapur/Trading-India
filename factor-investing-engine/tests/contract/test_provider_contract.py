"""The data-provider port: what the fixture adapter serves and what it refuses to load."""

from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict

import polars as pl
import pytest

from builders import make_tables, quarter_row, weekdays, write_and_load
from factor_engine.adapters.fixture_io import MANIFEST_FILE, TABLE_FILES
from factor_engine.adapters.fixture_provider import PIT_FRAME_SCHEMA, FixtureDataProvider
from factor_engine.adapters.unsupported import UnsupportedDataProvider
from factor_engine.config import IMPLEMENTED_MODES, UNIMPLEMENTED_MODES, Settings
from factor_engine.domain.ports import Capability, require_capabilities
from factor_engine.domain.schemas import TABLE_SCHEMAS
from factor_engine.domain.timeutil import UTC
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.pipeline import REQUIRED_CAPABILITIES, Context, build_context

DAYS = weekdays(date(2021, 6, 1), 10)
DECISION = datetime(2021, 6, 14, 10, 0, tzinfo=UTC)


def small_tables() -> Dict[str, pl.DataFrame]:
    return make_tables(
        days=DAYS,
        instrument_specs={"A": {}, "B": {}},
        closes={"A": [10_000 + 5 * i for i in range(10)], "B": [20_000] * 10},
        fundamental_rows=[
            quarter_row("A", date(2020, 12, 31)),
            quarter_row("A", date(2021, 3, 31)),
            quarter_row("B", date(2021, 3, 31)),
        ],
    )


def code_of(action: Callable[[], Any]) -> ErrorCode:
    with pytest.raises(EngineError) as excinfo:
        action()
    return excinfo.value.code


# --- what the fixture provider serves ----------------------------------------------------------


def test_fixture_provider_serves_every_required_capability(context: Context) -> None:
    provider = context.provider
    assert provider.capabilities() == frozenset(Capability)
    require_capabilities(provider, REQUIRED_CAPABILITIES)  # does not raise
    assert dict(provider.instruments().schema) == TABLE_SCHEMAS["instruments"]
    assert dict(provider.prices().schema) == TABLE_SCHEMAS["prices"]
    assert dict(provider.benchmark_levels("SYNCAP_TR").schema) == TABLE_SCHEMAS["benchmarks"]
    sessions = provider.sessions()
    assert sessions == sorted(set(sessions)) and isinstance(sessions[0], date)


def test_point_in_time_frame_contract(context: Context) -> None:
    decision = datetime(2021, 6, 30, 10, 0, tzinfo=UTC)
    frame = context.provider.fundamentals_as_of(decision, fallback_lag_days=60)
    assert dict(frame.schema) == PIT_FRAME_SCHEMA
    assert frame.height > 0
    # Nothing released after the decision time, and exactly one row per fiscal period.
    assert frame.filter(pl.col("available_at_utc") > decision.replace(tzinfo=None)).height == 0
    assert frame.filter(pl.col("available_at_utc").is_null()).height == 0
    assert not frame.select(
        pl.struct("instrument_id", "fiscal_period_end").is_duplicated().any()
    ).item()
    # An estimated availability time is flagged, never passed off as a recorded one.
    estimated = frame.filter(pl.col("availability_estimated"))
    assert estimated.height > 0 and estimated["published_at_utc"].null_count() == estimated.height
    recorded = frame.filter(~pl.col("availability_estimated"))
    assert recorded.filter(pl.col("available_at_utc") != pl.col("published_at_utc")).height == 0


def test_lookahead_view_is_labelled_and_has_the_same_schema(context: Context) -> None:
    unsafe = context.provider.fundamentals_latest_unsafe(date(2021, 6, 30))
    assert dict(unsafe.schema) == PIT_FRAME_SCHEMA
    assert unsafe["availability_estimated"].all()
    assert unsafe["fiscal_period_end"].max() == date(2021, 6, 30)


def test_description_carries_provenance(context: Context) -> None:
    description = context.provider.describe()
    assert description["synthetic"] is True
    assert description["dataset_id"] == context.provider.dataset_id
    for key in ("data_rights", "market", "generator", "coverage", "benchmarks", "tables"):
        assert description[key], key
    assert context.provider.pit_coverage(DECISION, 60)["total_rows"] > 0


def test_unknown_benchmark_is_rejected_with_the_available_ones(context: Context) -> None:
    with pytest.raises(EngineError) as excinfo:
        context.provider.benchmark_levels("NIFTY 50")
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
    assert excinfo.value.details["available"] == ["SYNCAP_TR"]


# --- unimplemented sources and modes fail closed -----------------------------------------------


def test_unsupported_provider_refuses_every_request() -> None:
    provider = UnsupportedDataProvider("broker-historical")
    assert provider.capabilities() == frozenset()
    assert provider.describe() == {
        "dataset_id": "unsupported:broker-historical",
        "implemented": False,
    }
    calls: Dict[str, Callable[[], Any]] = {
        "instruments": provider.instruments,
        "sessions": provider.sessions,
        "prices": provider.prices,
        "fundamentals_as_of": lambda: provider.fundamentals_as_of(DECISION, 60),
        "fundamentals_latest_unsafe": lambda: provider.fundamentals_latest_unsafe(
            date(2021, 6, 30)
        ),
        "benchmark_levels": lambda: provider.benchmark_levels("ANY"),
    }
    for name, call in calls.items():
        assert code_of(call) is ErrorCode.MISSING_CAPABILITY, name

    with pytest.raises(EngineError) as excinfo:
        require_capabilities(provider, REQUIRED_CAPABILITIES)
    assert excinfo.value.code is ErrorCode.MISSING_CAPABILITY
    assert excinfo.value.details["missing"] == sorted(c.value for c in REQUIRED_CAPABILITIES)
    assert excinfo.value.details["available"] == []


def test_only_fixture_mode_is_implemented() -> None:
    assert IMPLEMENTED_MODES == ("fixture",)
    assert Settings().trading_mode == "fixture"  # the default
    assert Settings.from_env({}).trading_mode == "fixture"
    for mode in UNIMPLEMENTED_MODES:
        assert code_of(lambda mode=mode: Settings.from_env({"TRADING_MODE": mode})) is (
            ErrorCode.MISSING_CAPABILITY
        )
    for mode in ("live", "production", "FIXTURE", ""):
        assert code_of(lambda mode=mode: Settings.from_env({"TRADING_MODE": mode})) is (
            ErrorCode.CONFIG_INVALID
        )


def test_context_cannot_be_built_in_another_mode(context: Context) -> None:
    for mode in UNIMPLEMENTED_MODES:
        settings = Settings(trading_mode=mode, fixtures_dir=str(context.fixtures_dir))
        assert code_of(lambda s=settings: build_context(s, context.config)) is (
            ErrorCode.MISSING_CAPABILITY
        )


# --- what the fixture provider refuses to load -------------------------------------------------


@pytest.fixture()
def dataset(tmp_path: Path) -> Path:
    write_and_load(tmp_path, small_tables())
    return tmp_path


def edit_manifest(directory: Path, mutate: Callable[[Dict[str, Any]], None]) -> None:
    path = directory / MANIFEST_FILE
    manifest = json.loads(path.read_text(encoding="utf-8"))
    mutate(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda m: m.update(schema_version="2.0.0"), ErrorCode.SCHEMA_MISMATCH),
        (lambda m: m.update(input_schema_version="2.1.0"), ErrorCode.SCHEMA_MISMATCH),
        (lambda m: m.pop("schema_version"), ErrorCode.SCHEMA_MISMATCH),
        (lambda m: m.update(synthetic=False), ErrorCode.PERMISSION_DENIED),
        (lambda m: m.update(synthetic="true"), ErrorCode.PERMISSION_DENIED),  # not the boolean
        (lambda m: m.pop("synthetic"), ErrorCode.PERMISSION_DENIED),
        (lambda m: m["tables"].pop("prices"), ErrorCode.INVALID_INPUT),
        (lambda m: m["tables"].update(extra={}), ErrorCode.INVALID_INPUT),
        (lambda m: m.pop("dataset_id"), ErrorCode.INVALID_INPUT),
        (lambda m: m["tables"]["prices"].update(rows=1), ErrorCode.INVALID_INPUT),
        (lambda m: m["tables"]["prices"].update(content_sha256="0" * 64), ErrorCode.INVALID_INPUT),
    ],
)
def test_manifest_problems_are_refused(
    dataset: Path, mutate: Callable[[Dict[str, Any]], None], code: ErrorCode
) -> None:
    edit_manifest(dataset, mutate)
    assert code_of(lambda: FixtureDataProvider(dataset)) is code


def test_compatible_minor_versions_are_accepted(dataset: Path) -> None:
    edit_manifest(dataset, lambda m: m.update(schema_version="1.7.0", input_schema_version="1.2.3"))
    assert FixtureDataProvider(dataset).dataset_id.startswith("syn-in-eq-")


def test_missing_or_unreadable_files_are_refused(dataset: Path, tmp_path_factory: Any) -> None:
    empty = tmp_path_factory.mktemp("empty")
    assert code_of(lambda: FixtureDataProvider(empty)) is ErrorCode.SOURCE_UNAVAILABLE

    (dataset / TABLE_FILES["benchmarks"]).unlink()
    assert code_of(lambda: FixtureDataProvider(dataset)) is ErrorCode.SOURCE_UNAVAILABLE
    (dataset / TABLE_FILES["benchmarks"]).write_bytes(b"not parquet")
    assert code_of(lambda: FixtureDataProvider(dataset)) is ErrorCode.INVALID_INPUT

    (dataset / MANIFEST_FILE).write_text("{broken", encoding="utf-8")
    assert code_of(lambda: FixtureDataProvider(dataset)) is ErrorCode.INVALID_INPUT
    (dataset / MANIFEST_FILE).write_text("[]", encoding="utf-8")
    assert code_of(lambda: FixtureDataProvider(dataset)) is ErrorCode.INVALID_INPUT


def test_a_table_with_the_wrong_column_types_is_a_schema_mismatch(dataset: Path) -> None:
    path = dataset / TABLE_FILES["prices"]
    pl.read_parquet(path).with_columns(pl.col("close_paise").cast(pl.Float64)).write_parquet(path)
    with pytest.raises(EngineError) as excinfo:
        FixtureDataProvider(dataset)
    assert excinfo.value.code is ErrorCode.SCHEMA_MISMATCH
    assert excinfo.value.details["wrong_types"] == {
        "close_paise": {"expected": "Int64", "actual": "Float64"}
    }


def test_a_table_with_missing_or_extra_columns_is_a_schema_mismatch(tmp_path: Path) -> None:
    tables = small_tables()
    tables["prices"] = tables["prices"].drop("volume").with_columns(pl.lit(1).alias("open_paise"))
    with pytest.raises(EngineError) as excinfo:
        write_and_load(tmp_path, tables)
    assert excinfo.value.code is ErrorCode.SCHEMA_MISMATCH
    assert excinfo.value.details["missing_columns"] == ["volume"]
    assert excinfo.value.details["unexpected_columns"] == ["open_paise"]


def _replace_first(table: str, **values: Any) -> Callable[[Dict[str, pl.DataFrame]], None]:
    """Overwrite columns of the first row of ``table``."""

    def mutate(tables: Dict[str, pl.DataFrame]) -> None:
        frame = tables[table]
        first = pl.int_range(pl.len()) == 0
        tables[table] = frame.with_columns(
            [
                pl.when(first)
                .then(pl.lit(value, dtype=frame.schema[name]))
                .otherwise(pl.col(name))
                .alias(name)
                for name, value in values.items()
            ]
        )

    return mutate


def _duplicate_first(table: str) -> Callable[[Dict[str, pl.DataFrame]], None]:
    def mutate(tables: Dict[str, pl.DataFrame]) -> None:
        tables[table] = pl.concat([tables[table], tables[table].head(1)])

    return mutate


@pytest.mark.parametrize(
    "mutate",
    [
        _duplicate_first("prices"),
        _duplicate_first("instruments"),
        _duplicate_first("fundamentals"),
        _replace_first("prices", instrument_id="UNKNOWN"),
        _replace_first("prices", close_paise=0),
        _replace_first("prices", close_paise=10_001),  # off the 5-paise tick
        _replace_first("prices", volume=-1),
        _replace_first("prices", trade_date=DAYS[-1] + timedelta(days=30)),  # not a session
        _replace_first("prices", close_paise=None),
        _replace_first("instruments", lot_size=0),
        _replace_first("instruments", currency="USD"),
        _replace_first("instruments", sector=None),
        _replace_first("sessions", exchange="BSE"),  # two calendars in one table
        _replace_first("fundamentals", instrument_id="UNKNOWN"),
        _replace_first("fundamentals", fiscal_period_end=date(2020, 11, 30)),  # not a quarter end
        _replace_first("fundamentals", fiscal_period_end=date(2020, 12, 30)),  # not a month end
        _replace_first("fundamentals", revision=-1),
        _replace_first("fundamentals", currency="USD"),
        _replace_first("fundamentals", unit="lakh"),
        _replace_first("fundamentals", period_type="A"),
        _replace_first("fundamentals", shares_outstanding=0),
        _replace_first("fundamentals", ingested_at_utc=None),
        _replace_first("benchmarks", level=0.0),
        _replace_first("benchmarks", level=math.nan),
        _replace_first("benchmarks", level=math.inf),
        _replace_first("benchmarks", trade_date=DAYS[-1] + timedelta(days=30)),
    ],
)
def test_rows_that_break_the_input_contract_are_refused(
    tmp_path: Path, mutate: Callable[[Dict[str, pl.DataFrame]], None]
) -> None:
    tables = small_tables()
    mutate(tables)
    assert code_of(lambda: write_and_load(tmp_path, tables)) is ErrorCode.INVALID_INPUT


def test_nullable_fundamental_inputs_are_accepted_as_unknown(tmp_path: Path) -> None:
    """Unknown figures and unknown release times are legitimate inputs, not contract breaks."""
    tables = small_tables()
    _replace_first(
        "fundamentals",
        net_profit_paise=None,
        book_equity_paise=None,
        total_debt_paise=None,
        published_at_utc=None,
    )(tables)
    provider = write_and_load(tmp_path, tables)
    frame = provider.fundamentals_as_of(DECISION, 60)
    row = frame.filter(pl.col("availability_estimated")).row(0, named=True)
    assert row["net_profit_paise"] is None and row["book_equity_paise"] is None  # not zero
    # Fallback: period end + 60 days, usable from the start of the following day.
    assert row["available_at_utc"] == datetime(2021, 3, 2, 0, 0)


# --- the query engine sees exactly the validated rows ------------------------------------------


def test_queries_do_not_need_an_arrow_library(
    dataset: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pyarrow", None)  # any `import pyarrow` now fails
    provider = FixtureDataProvider(dataset)
    frame = provider.fundamentals_as_of(DECISION, 60)
    assert dict(frame.schema) == PIT_FRAME_SCHEMA
    assert frame.height == 3
    assert dict(provider.fundamentals_latest_unsafe(date(2021, 3, 31)).schema) == PIT_FRAME_SCHEMA


def test_a_query_with_no_usable_rows_returns_an_empty_frame_with_the_schema(dataset: Path) -> None:
    before_any_release = datetime(2019, 1, 1, tzinfo=UTC)
    frame = FixtureDataProvider(dataset).fundamentals_as_of(before_any_release, 60)
    assert frame.height == 0
    assert dict(frame.schema) == PIT_FRAME_SCHEMA


def test_query_copy_must_equal_the_validated_table(
    dataset: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the file changed after validation, the point-in-time query must not run over it."""
    load_tables = FixtureDataProvider._load_tables

    def validated_something_else(self: FixtureDataProvider) -> Dict[str, pl.DataFrame]:
        tables = load_tables(self)
        tables["fundamentals"] = tables["fundamentals"].with_columns(pl.col("net_profit_paise") + 1)
        return tables

    monkeypatch.setattr(FixtureDataProvider, "_load_tables", validated_something_else)
    with pytest.raises(EngineError) as excinfo:
        FixtureDataProvider(dataset)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
    assert "changed between validation and query loading" in excinfo.value.message

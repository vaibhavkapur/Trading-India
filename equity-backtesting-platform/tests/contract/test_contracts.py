"""The shapes other code may rely on: records, error codes, tables, manifests, reports."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from equity_backtest import SCHEMA_VERSION
from equity_backtest.adapters import run_store
from equity_backtest.domain.contracts import (
    ActionType,
    Bar,
    ChargeBreakdown,
    CorporateAction,
    FillPolicy,
    Instrument,
    OrderType,
    Side,
    Signal,
    SimOrder,
)
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.report import build_report
from equity_backtest.services.results import TABLES
from helpers import (
    A,
    B,
    P,
    Scripted,
    action,
    bar,
    calendar,
    config,
    d,
    dataset,
    flat_bars,
    instrument,
    qty,
    run,
)

CAL = calendar()


def test_the_error_codes_are_a_fixed_published_set():
    assert {code.value for code in ErrorCode} == {
        "INVALID_INPUT",
        "SCHEMA_VERSION_MISMATCH",
        "CONFIG_INVALID",
        "MISSING_CAPABILITY",
        "STALE_INPUT",
        "PERMISSION_DENIED",
        "SOURCE_UNAVAILABLE",
        "LOOKAHEAD_VIOLATION",
        "RECONCILIATION_FAILED",
        "VERIFICATION_FAILED",
    }


def test_an_error_serialises_to_code_message_and_details():
    error = BacktestError(ErrorCode.STALE_INPUT, "no schedule", date="2024-01-04")

    assert error.to_dict() == {
        "code": "STALE_INPUT",
        "message": "no schedule",
        "details": {"date": "2024-01-04"},
    }
    assert "STALE_INPUT" in str(error)


def test_an_instrument_round_trips_and_carries_its_schema_version():
    item = instrument(A, delisted_on=d(15, 3))
    data = item.to_dict()

    assert Instrument.from_dict(data) == item
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["tick_size"] == "0.0500"
    with pytest.raises(BacktestError) as caught:
        Instrument.from_dict({**data, "schema_version": "0.9.0"})
    assert caught.value.code is ErrorCode.SCHEMA_VERSION_MISMATCH
    with pytest.raises(BacktestError) as caught:
        Instrument.from_dict({key: value for key, value in data.items() if key != "symbol"})
    assert caught.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("segment", ["FO", "CD", "COM"])
def test_derivative_and_other_segments_are_a_missing_capability(segment):
    with pytest.raises(BacktestError) as caught:
        Instrument.from_dict({**instrument(A).to_dict(), "segment": segment})
    assert caught.value.code is ErrorCode.MISSING_CAPABILITY


@pytest.mark.parametrize(
    "fields",
    [
        {"action_type": ActionType.SPLIT, "ratio_num": 5, "ratio_den": 1},
        {"action_type": ActionType.BONUS, "ratio_num": 3, "ratio_den": 2},
        {"action_type": ActionType.DIVIDEND, "cash_amount_e4": P("2.5"), "pay_date": d(20)},
        {"action_type": ActionType.DELISTING, "terminal_value_e4": P(80), "reason": "merger"},
        {"action_type": ActionType.DELISTING},
    ],
    ids=["split", "bonus", "dividend", "delisting-known", "delisting-unknown"],
)
def test_every_corporate_action_type_round_trips(fields):
    kind = fields.pop("action_type")
    original = action(CAL, A, kind, d(10), **fields)

    assert CorporateAction.from_dict(original.to_dict()) == original


@pytest.mark.parametrize(
    "fields",
    [
        {"action_type": ActionType.SPLIT, "ratio_num": 1, "ratio_den": 1},
        {"action_type": ActionType.SPLIT, "ratio_num": 0, "ratio_den": 1},
        {"action_type": ActionType.SPLIT},
        {"action_type": ActionType.BONUS, "ratio_num": 1, "ratio_den": 2},
        {"action_type": ActionType.DIVIDEND, "cash_amount_e4": 0},
        {"action_type": ActionType.DIVIDEND, "cash_amount_e4": P(1), "pay_date": d(5)},
        {
            "action_type": ActionType.DIVIDEND,
            "cash_amount_e4": P(1),
            "ratio_num": 2,
            "ratio_den": 1,
        },
        {"action_type": ActionType.DELISTING, "terminal_value_e4": -1},
        {"action_type": ActionType.SPLIT, "ratio_num": 2, "ratio_den": 1, "cash_amount_e4": P(1)},
    ],
    ids=[
        "one-for-one",
        "zero-ratio",
        "no-ratio",
        "shrinking-bonus",
        "zero-dividend",
        "paid-before-ex",
        "dividend-with-ratio",
        "negative-terminal",
        "split-with-cash",
    ],
)
def test_a_corporate_action_that_does_not_make_sense_is_refused(fields):
    kind = fields.pop("action_type")
    with pytest.raises(BacktestError) as caught:
        action(CAL, A, kind, d(10), **fields)
    assert caught.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("kind", ["MERGER", "SPINOFF", "RIGHTS", "BUYBACK"])
def test_an_unsupported_corporate_action_type_is_a_missing_capability(kind):
    data = action(CAL, A, ActionType.SPLIT, d(10), ratio_num=2, ratio_den=1).to_dict()
    with pytest.raises(BacktestError) as caught:
        CorporateAction.from_dict({**data, "action_type": kind})
    assert caught.value.code is ErrorCode.MISSING_CAPABILITY
    assert "SPLIT" in caught.value.details["supported"]


def test_a_bar_has_two_clocks_and_refuses_impossible_values():
    good = bar(CAL, A, d(2), 100, 105, high=106, low=99)

    assert good.as_of == CAL.close_utc(d(2))
    assert good.available_at == good.as_of + timedelta(minutes=10)
    assert good.bar_id == f"{A}|2024-01-02|r0"
    assert set(good.to_row()) == {
        "instrument_id",
        "session_date",
        "revision",
        "open_e4",
        "high_e4",
        "low_e4",
        "close_e4",
        "volume",
        "as_of",
        "available_at",
        "ingested_at",
        "source",
        "schema_version",
    }
    for change in (
        {"high_e4": P(104)},  # below the close
        {"low_e4": P(101)},  # above the open
        {"open_e4": 0},
        {"close_e4": 100.5},
        {"volume": -1},
        {"revision": -1},
        {"available_at": good.as_of - timedelta(seconds=1)},
    ):
        with pytest.raises(BacktestError) as caught:
            replace(good, **change)
        assert caught.value.code is ErrorCode.INVALID_INPUT


def test_a_bar_cannot_be_built_from_naive_or_unknown_inputs():
    with pytest.raises(BacktestError):
        Bar(
            instrument_id=A,
            session_date=d(2),
            open_e4=None,
            high_e4=1,
            low_e4=1,  # type: ignore[arg-type]
            close_e4=1,
            volume=0,
            as_of=CAL.close_utc(d(2)),
            available_at=CAL.close_utc(d(2)),
            source="test",
        )


def test_a_signal_sets_exactly_one_kind_of_target():
    common = {
        "signal_id": "S1",
        "strategy_id": "s",
        "instrument_id": A,
        "decided_at": CAL.close_utc(d(2)),
        "decided_session": d(2),
    }
    assert Signal(target_weight=Decimal("0.25"), **common).to_row()["target_weight"] == "0.25"
    assert Signal(target_qty=10, **common).to_row()["target_weight"] is None
    for bad in ({}, {"target_weight": Decimal("0.25"), "target_qty": 10}):
        with pytest.raises(BacktestError):
            Signal(**bad, **common)


def test_limit_orders_are_a_missing_capability_and_quantities_must_be_positive():
    common = {
        "order_id": "O1",
        "signal_id": "S1",
        "instrument_id": A,
        "side": Side.BUY,
        "fill_policy": FillPolicy.NEXT_OPEN,
        "decided_at": CAL.close_utc(d(2)),
        "decided_session": d(2),
        "eligible_session": d(3),
        "expires_session": d(3),
        "decision_price_e4": P(100),
    }
    assert SimOrder(qty=5, order_type=OrderType.MARKET, **common).qty == 5
    with pytest.raises(BacktestError) as caught:
        SimOrder(qty=5, order_type=OrderType.LIMIT, **common)
    assert caught.value.code is ErrorCode.MISSING_CAPABILITY
    with pytest.raises(BacktestError):
        SimOrder(qty=0, order_type=OrderType.MARKET, **common)
    with pytest.raises(BacktestError):
        SimOrder(qty=5, order_type=OrderType.MARKET, **{**common, "expires_session": d(2)})


def test_a_charge_breakdown_totals_its_components():
    charges = ChargeBreakdown("S", 1, 2, 3, 4, 5, 6)

    assert charges.total_e4 == 21
    assert charges.to_row() == {
        "schedule_id": "S",
        "brokerage_e4": 1,
        "stt_e4": 2,
        "exchange_txn_e4": 3,
        "sebi_e4": 4,
        "stamp_duty_e4": 5,
        "gst_e4": 6,
        "total_e4": 21,
    }


def _eventful_result():
    """One run that puts at least one row in every table."""
    days = [d(1), d(2), d(3), d(4), d(5), d(8)]
    bars = [*flat_bars(CAL, A, days[:3], 100), *flat_bars(CAL, B, days, 50)]
    actions = [
        action(CAL, A, ActionType.DELISTING, d(4), terminal_value_e4=P(80)),
        action(CAL, B, ActionType.DIVIDEND, d(4), cash_amount_e4=P(1), pay_date=d(5)),
    ]
    data = dataset(CAL, [instrument(A, delisted_on=d(4)), instrument(B)], bars, actions=actions)
    script = {d(1): {A: qty(10), B: qty(10)}, d(5): {A: qty(5), B: qty(10)}}
    cfg = config(d(1), d(8), cost_model="fee_schedule", slippage_bps="5")
    return run(data, Scripted(script), cfg)


def test_every_table_has_exactly_the_stored_columns_and_types(tmp_path):
    result = _eventful_result()
    tables = result.tables()

    assert tuple(tables) == TABLES == run_store.TABLES
    for name, rows in tables.items():
        assert rows, f"the fixture run produced no {name} rows"
        for row in rows:
            assert list(row) == list(run_store.TABLE_SCHEMAS[name]), name
    run_store.write_tables(tables, tmp_path / "tables")
    assert run_store.read_tables(tmp_path) == tables


def test_empty_tables_are_still_written_with_their_schema(tmp_path):
    cal = calendar()
    data = dataset(cal, [instrument(A)], flat_bars(cal, A, [d(1), d(2)], 100))
    result = run(data, Scripted({}), config(d(1), d(2)))
    run_store.write_tables(result.tables(), tmp_path / "tables")

    stored = run_store.read_tables(tmp_path)
    assert stored["fills"] == [] and stored["delistings"] == []
    assert len(stored["equity"]) == 2


def test_a_table_row_with_an_unexpected_column_is_not_written(tmp_path):
    tables = _eventful_result().tables()
    tables["fills"][0]["surprise"] = 1
    with pytest.raises(RuntimeError):
        run_store.write_tables(tables, tmp_path / "tables")


def test_the_manifest_holds_everything_needed_to_reproduce_and_recognise_a_run():
    manifest = _eventful_result().manifest

    assert set(manifest) == {
        "schema_version",
        "run_id",
        "mode",
        "seed",
        "engine_version",
        "fill_model_version",
        "config",
        "config_hash",
        "strategy",
        "cost_model",
        "dataset",
        "result_hash",
        "table_rows",
    }
    assert manifest["mode"] == "fixture"
    assert set(manifest["dataset"]) == {
        "dataset_id",
        "source",
        "content_hash",
        "calendar_id",
        "calendar_version",
        "first_session",
        "last_session",
    }
    assert set(manifest["strategy"]) == {"name", "class", "params", "source_sha256"}
    assert manifest["table_rows"] == {
        name: len(rows) for name, rows in _eventful_result().tables().items()
    }
    for value in (
        manifest["config_hash"],
        manifest["result_hash"],
        manifest["dataset"]["content_hash"],
    ):
        assert value.startswith("sha256:") and len(value) == 71


def test_the_report_always_carries_a_disclaimer_assumptions_and_caveats():
    report = build_report(_eventful_result())

    assert set(report) == {
        "schema_version",
        "kind",
        "disclaimer",
        "run_id",
        "manifest",
        "metrics",
        "benchmark",
        "reconciliation",
        "diagnostics",
        "final_positions",
        "delistings",
        "assumptions",
        "caveats",
        "units",
    }
    assert report["disclaimer"].startswith("SIMULATED RESULTS")
    assert [item["id"] for item in report["assumptions"]] == [
        "A-CLOCK",
        "A-FILL",
        "A-VOLUME",
        "A-CASH",
        "A-COSTS",
        "A-CORPORATE-ACTIONS",
        "A-DELISTING",
        "A-MARKS",
        "A-MONEY",
    ]
    codes = {item["code"] for item in report["caveats"]}
    assert {
        "FEE_RATES_UNVERIFIED",
        "UNLIMITED_LIQUIDITY",
        "NO_BENCHMARK",
        "SINGLE_PATH",
        "SHORT_SAMPLE",
        "SIGNALS_REJECTED",
    } <= codes
    assert "SYNTHETIC_DATA" not in codes  # the source of this dataset is "test-fixture"


def test_money_in_results_is_always_an_integer_never_a_float():
    result = _eventful_result()

    for name, rows in result.tables().items():
        for row in rows:
            for key, value in row.items():
                assert not isinstance(value, float), f"{name}.{key}"
                if key.endswith("_e4") and value is not None:
                    assert isinstance(value, int), f"{name}.{key}"
    for key, value in result.metrics.items():
        if key.endswith("_e4"):
            values = value.values() if isinstance(value, dict) else [value]
            assert all(isinstance(item, int) for item in values), key

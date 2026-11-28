"""The golden fixture: a hand-written dataset whose result is worked out by hand.

``fixtures/README.md`` shows the arithmetic. This test runs the stored configuration
through the same code path as the command line and compares every expected figure.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from equity_backtest.adapters import run_store
from equity_backtest.adapters.dataset_io import load_dataset
from equity_backtest.app import execute_run, verify_run
from equity_backtest.domain.money import to_e4
from equity_backtest.services.config import load_run_spec

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "golden"


@pytest.fixture(scope="module")
def expected():
    return json.loads((GOLDEN / "expected.json").read_text())


@pytest.fixture(scope="module")
def golden(tmp_path_factory):
    spec = load_run_spec(GOLDEN / "run.json")
    dataset_dir = GOLDEN / spec.dataset
    result, run_dir = execute_run(
        load_dataset(dataset_dir),
        spec.backtest,
        tmp_path_factory.mktemp("golden-runs"),
        dataset_path=str(dataset_dir),
    )
    return result, run_dir


def test_the_dataset_is_what_the_fixture_notes_describe():
    data = load_dataset(GOLDEN / "dataset")

    assert data.source == "golden-fixture"
    assert len(data.instruments) == 3 and len(data.bars) == 19
    assert data.calendar.closure_reason(date(2024, 1, 26)) == "Republic Day"
    assert [item.instrument_id for item in data.delisted_instruments()] == ["GLD-EQ-0003"]
    assert data.diagnostics["missing_bars"] == 0
    assert data.summary()["fee_schedules_verified"] is False


def test_fills_match_the_hand_calculation(golden, expected):
    result, _ = golden

    assert [
        {
            "session_date": fill.session_date.isoformat(),
            "instrument_id": fill.instrument_id,
            "side": fill.side.value,
            "qty": fill.qty,
            "price_e4": fill.price_e4,
            "charges_e4": fill.charges.total_e4,
        }
        for fill in result.fills
    ] == [
        {
            "session_date": item["session_date"],
            "instrument_id": item["instrument_id"],
            "side": item["side"],
            "qty": item["qty"],
            "price_e4": to_e4(item["price"]),
            "charges_e4": to_e4(item["charges"]),
        }
        for item in expected["fills"]
    ]


def test_the_equity_curve_matches_on_every_session(golden, expected):
    result, _ = golden
    snapshots = {snapshot.session_date.isoformat(): snapshot for snapshot in result.snapshots}

    assert list(snapshots) == list(expected["equity"])  # no row for the holiday
    for day, amount in expected["equity"].items():
        assert snapshots[day].equity_e4 == to_e4(amount), day
    for day, amount in expected["cash"].items():
        assert snapshots[day].cash_e4 == to_e4(amount), day
    for day, amount in expected["receivable"].items():
        assert snapshots[day].receivable_e4 == to_e4(amount), day


def test_the_metrics_match(golden, expected):
    result, _ = golden
    metrics, want = result.metrics, expected["metrics"]

    assert metrics["net_pnl_e4"] == to_e4(want["net_pnl"])
    assert metrics["realized_pnl_e4"] == to_e4(want["realized_pnl"])
    assert metrics["unrealized_pnl_e4"] == to_e4(want["unrealized_pnl"])
    assert metrics["dividends_e4"] == to_e4(want["dividends"])
    assert metrics["charges_e4"] == to_e4(want["charges"])
    assert metrics["slippage_e4"] == to_e4(want["slippage"])
    assert metrics["traded_value_e4"] == to_e4(want["traded_value"])
    assert metrics["total_return"] == want["total_return"]
    assert metrics["max_drawdown"] == want["max_drawdown"]
    assert metrics["sessions"] == want["sessions"]
    assert metrics["fills"] == want["fills"]
    assert metrics["charges_by_component_e4"] == {
        name: to_e4(amount) for name, amount in expected["charges_by_component"].items()
    }
    assert result.final_positions == expected["final_positions"]


def test_the_corporate_actions_match(golden, expected):
    result, _ = golden
    delisting, want = result.delistings[0], expected["delisting"]

    assert delisting["instrument_id"] == want["instrument_id"]
    assert delisting["session_date"] == want["session_date"]
    assert delisting["qty"] == want["qty"]
    assert delisting["resolution"] == want["resolution"]
    assert delisting["proceeds_e4"] == to_e4(want["proceeds"])
    assert delisting["realized_pnl_e4"] == to_e4(want["realized_pnl"])

    split = next(row for row in result.corporate_actions if row["action_type"] == "SPLIT")
    assert {key: split[key] for key in expected["split"]} == expected["split"]


def test_the_benchmark_comparison_matches(golden, expected):
    result, _ = golden

    assert result.benchmark["available"] is True
    for key, value in expected["benchmark"].items():
        assert result.benchmark[key] == value, key


def test_the_stored_run_reads_back_and_verifies(golden):
    result, run_dir = golden

    assert run_store.read_tables(run_dir) == result.tables()
    assert run_store.read_manifest(run_dir) == json.loads(json.dumps(result.manifest))
    report = verify_run(run_dir)
    assert report["verified"] is True, report["checks"]
    assert "SIMULATED RESULTS" in (run_dir / "report.md").read_text()

"""Adapters against the domain: DuckDB point-in-time queries and the TDI event adapter."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from equity_backtest.adapters.dataset_io import write_dataset
from equity_backtest.adapters.pit_store import PitStore
from equity_backtest.adapters.tdi_corporate_actions import import_tdi_events
from equity_backtest.domain.contracts import ActionType
from equity_backtest.domain.pit import PointInTimeView
from equity_backtest.errors import BacktestError, ErrorCode
from helpers import A, B, P, Scripted, calendar, config, d, dataset, flat_bars, instrument, qty, run

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "tdi" / "corporate_actions_sample.json"
MAPPING = {"SEC-SYNA": A, "SEC-SYNB": B, "SEC-SYNC": "T-EQ-C", "SEC-SYND": "T-EQ-D"}

# -- DuckDB point-in-time store -------------------------------------------------------


def _view_rows(dataset_, now):
    """What the in-memory view shows at ``now``, in the store's row order."""
    view = PointInTimeView(dataset_.bars)
    view.advance(now)
    rows = []
    for instrument_id in sorted(dataset_.instruments):
        for item in view.history(instrument_id, adjusted=False):
            rows.append(
                (
                    instrument_id,
                    item.session_date,
                    item.revision,
                    item.open_e4,
                    item.high_e4,
                    item.low_e4,
                    item.close_e4,
                    item.volume,
                    item.available_at,
                )
            )
    return rows


@pytest.mark.parametrize(
    "now",
    [
        datetime(2023, 1, 1, tzinfo=timezone.utc),  # before any bar
        datetime(2023, 1, 2, 10, 9, 59, tzinfo=timezone.utc),  # a second before the first one
        datetime(2023, 1, 2, 10, 10, tzinfo=timezone.utc),  # the instant it is published
        datetime(2023, 8, 9, 12, 0, tzinfo=timezone.utc),  # during the suspension
        datetime(2023, 11, 24, 10, 15, tzinfo=timezone.utc),  # before a correction
        datetime(2023, 11, 25, 2, 30, tzinfo=timezone.utc),  # the instant of the correction
        datetime(2024, 5, 24, 12, 0, tzinfo=timezone.utc),  # after the delisting
        datetime(2025, 1, 1, tzinfo=timezone.utc),  # after everything
    ],
    ids=lambda value: value.isoformat(),
)
def test_sql_and_in_memory_views_agree_at_any_instant(synthetic, synthetic_dir, now):
    with PitStore(synthetic_dir) as store:
        from_sql = [
            (
                row["instrument_id"],
                row["session_date"],
                row["revision"],
                row["open_e4"],
                row["high_e4"],
                row["low_e4"],
                row["close_e4"],
                row["volume"],
                row["available_at"],
            )
            for row in store.bars_as_of(now)
        ]

    assert from_sql == _view_rows(synthetic, now)


def test_a_correction_is_returned_only_from_the_moment_it_was_published(synthetic_dir):
    with PitStore(synthetic_dir) as store:
        revised = store.revised_bars()
        assert len(revised) == 1
        target = revised[0]
        day = date.fromisoformat(target["session_date"])
        published = datetime.fromisoformat(target["last_available_at"].replace("Z", "+00:00"))

        def revision_at(moment):
            rows = store.bars_as_of(
                moment, instrument_ids=[target["instrument_id"]], start=day, end=day
            )
            return [row["revision"] for row in rows]

        assert revision_at(published - timedelta(microseconds=1)) == [0]
        assert revision_at(published) == [1]


def test_filters_narrow_the_result_and_coverage_matches_the_dataset(synthetic, synthetic_dir):
    moment = datetime(2025, 1, 1, tzinfo=timezone.utc)
    with PitStore(synthetic_dir) as store:
        rows = store.bars_as_of(
            moment,
            instrument_ids=["FIX-EQ-0001", "FIX-EQ-0002"],
            start=date(2023, 3, 1),
            end=date(2023, 3, 31),
        )
        coverage = {row["instrument_id"]: row for row in store.coverage()}
        lag = store.publication_lag()

    assert {row["instrument_id"] for row in rows} == {"FIX-EQ-0001", "FIX-EQ-0002"}
    assert all(date(2023, 3, 1) <= row["session_date"] <= date(2023, 3, 31) for row in rows)
    assert len(rows) == 2 * len(synthetic.calendar.sessions(date(2023, 3, 1), date(2023, 3, 31)))
    assert sum(row["bar_rows"] for row in coverage.values()) == len(synthetic.bars)
    assert sum(row["sessions_with_bar"] for row in coverage.values()) == len(synthetic.venue_bars)
    assert lag["bar_rows"] == len(synthetic.bars)
    assert lag["min_seconds"] == 600.0


def test_the_store_needs_parquet_and_says_so(synthetic, tmp_path):
    csv_dir = write_dataset(synthetic, tmp_path / "csv", bars_format="csv")
    with pytest.raises(BacktestError) as caught:
        PitStore(csv_dir)
    assert caught.value.code is ErrorCode.MISSING_CAPABILITY

    with pytest.raises(BacktestError) as caught:
        PitStore(tmp_path / "nowhere")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE


# -- adapter for Trading-Data-Infrastructure corporate action events -----------------


@pytest.fixture(scope="module")
def records():
    return json.loads(SAMPLE.read_text())


def test_the_latest_version_of_each_event_is_mapped_and_the_rest_accounted_for(records):
    imported = import_tdi_events(records, MAPPING)

    assert [
        (item.action_id, item.instrument_id, item.action_type, item.ex_date)
        for item in imported.actions
    ] == [
        ("TDI:CA-SYNA-RSPLIT-01@v1", A, ActionType.SPLIT, date(2024, 2, 20)),
        ("TDI:CA-SYNA-SPLIT-01@v1", A, ActionType.SPLIT, date(2024, 1, 29)),
        ("TDI:CA-SYNB-DIV-01@v2", B, ActionType.DIVIDEND, date(2024, 1, 24)),
    ]
    reverse, split, dividend = imported.actions
    assert (split.ratio_num, split.ratio_den) == (2, 1)
    assert (reverse.ratio_num, reverse.ratio_den) == (1, 10)
    assert dividend.cash_amount_e4 == P(4)  # the corrected amount, not the first one
    assert dividend.pay_date == date(2024, 1, 30)
    assert dividend.available_at == datetime(2024, 1, 16, 11, 0, tzinfo=timezone.utc)
    assert dividend.source == "tdi:synthetic-tdi-sample:LIN-S-0003"

    assert {(note["action_id"], note["code"]) for note in imported.quarantined} == {
        ("CA-SYNA-MRG-01", "MISSING_CAPABILITY"),
        ("CA-SYND-DIV-01", "UNSUPPORTED_CURRENCY"),
        ("CA-SYNE-SPLIT-01", "UNKNOWN_SECURITY"),
    }
    assert {(note["action_id"], note["code"]) for note in imported.ignored} == {
        ("CA-SYNC-DIV-01", "CANCELLED"),
        ("CA-SYNA-SYM-01", "NO_ECONOMIC_EFFECT"),
    }
    assert len(imported.warnings) == 1 and "credited gross" in imported.warnings[0]
    # Every input action is in exactly one of the three outcomes.
    assert len(imported.actions) + len(imported.quarantined) + len(imported.ignored) == len(
        {record["action_id"] for record in records}
    )


def test_as_of_shows_the_history_as_it_stood(records):
    before_correction = import_tdi_events(
        records, MAPPING, as_of=datetime(2024, 1, 12, tzinfo=timezone.utc)
    )

    by_id = {item.action_id: item for item in before_correction.actions}
    assert by_id["TDI:CA-SYNB-DIV-01@v1"].cash_amount_e4 == P(3)
    assert "TDI:CA-SYNC-DIV-01@v1" in by_id  # not yet cancelled
    assert "TDI:CA-SYNA-RSPLIT-01@v1" not in by_id  # not yet announced
    assert before_correction.warnings == ()


def test_strict_mode_raises_instead_of_quarantining(records):
    with pytest.raises(BacktestError) as caught:
        import_tdi_events(records, MAPPING, strict=True)
    assert caught.value.code is ErrorCode.MISSING_CAPABILITY
    assert caught.value.details["action_type"] == "MERGER"


def test_malformed_or_foreign_records_are_refused(records):
    split = records[0]
    for change, code in (
        ({"schema_version": "2.0.0"}, ErrorCode.SCHEMA_VERSION_MISMATCH),
        ({"ex_date": None}, ErrorCode.INVALID_INPUT),
        ({"version": 0}, ErrorCode.INVALID_INPUT),
        ({"revision_type": "AMENDMENT"}, ErrorCode.INVALID_INPUT),
        ({"action_type": "RIGHTS_ISSUE"}, ErrorCode.INVALID_INPUT),
        ({"availability_time": "2024-01-10T11:00:00"}, ErrorCode.INVALID_INPUT),
    ):
        with pytest.raises(BacktestError) as caught:
            import_tdi_events([{**split, **change}], MAPPING)
        assert caught.value.code is code, change
    with pytest.raises(BacktestError):
        import_tdi_events([split, split], MAPPING)  # same action_id and version twice


def test_what_cannot_be_represented_exactly_is_quarantined_not_rounded(records):
    split, dividend = records[0], records[1]
    cases = [
        ({**split, "ratio_numerator": "1.5"}, "NON_INTEGER_RATIO"),
        ({**dividend, "cash_amount": "1.23456"}, "UNREPRESENTABLE_AMOUNT"),
        ({**dividend, "dividend_basis": "pre_split"}, "UNSUPPORTED_DIVIDEND_BASIS"),
    ]
    for record, code in cases:
        imported = import_tdi_events([record], MAPPING)
        assert imported.actions == ()
        assert [note["code"] for note in imported.quarantined] == [code]


def test_imported_actions_drive_a_backtest(records):
    """The adapter's output is a normal corporate action as far as the simulator knows."""
    cal = calendar()
    imported = import_tdi_events(records, MAPPING)
    actions = [item for item in imported.actions if item.ex_date <= d(31)]
    sessions = cal.sessions(d(22), d(31))
    before = [day for day in sessions if day < d(29)]
    after = [day for day in sessions if day >= d(29)]
    bars = [
        *flat_bars(cal, A, before, 100),
        *flat_bars(cal, A, after, 50),
        *flat_bars(cal, B, sessions, 200),
    ]
    data = dataset(cal, [instrument(A), instrument(B)], bars, actions=actions)
    result = run(data, Scripted({d(22): {A: qty(10), B: qty(10)}}), config(d(22), d(31)))

    assert result.final_positions == {A: 20, B: 10}
    assert result.metrics["dividends_e4"] == P(40)
    assert {row["action_id"] for row in result.corporate_actions} == {
        "TDI:CA-SYNA-SPLIT-01@v1",
        "TDI:CA-SYNB-DIV-01@v2",
    }
    assert result.snapshots[-1].equity_e4 == P(1_000_000) + P(40)

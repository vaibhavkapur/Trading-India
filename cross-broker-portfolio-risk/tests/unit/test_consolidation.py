"""M1: consolidated account/position schema."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cross_broker_risk.domain.consolidation import consolidate
from cross_broker_risk.domain.models import (
    AccountInput,
    CoverageStatus,
    HoldingLine,
    PositionKind,
    QuantityUnit,
    Section,
    SourceFailure,
    TradingMode,
)
from cross_broker_risk.errors import ErrorCode
from tests.support import builders as b


def run(*snapshots):
    return consolidate(
        [b.account_input(s) for s in snapshots], b.UNIVERSE, b.NOW, b.CONSOLIDATION_RULES
    )


def test_holdings_pledged_collateral_and_derivatives_are_distinct_kinds():
    result = run(
        b.snapshot(
            holdings=(b.holding(b.ALPHA_NSE, free=200, pledged=100),),
            positions=(b.net(b.FUT_NEAR, 2), b.net(b.CALL, -1), b.net(b.BETA, -10)),
        )
    )
    by_kind = {p.kind: p for p in result.positions}
    assert set(by_kind) == {
        PositionKind.HOLDING,
        PositionKind.PLEDGED_COLLATERAL,
        PositionKind.FUTURE,
        PositionKind.OPTION,
        PositionKind.CASH_POSITION,
    }
    assert by_kind[PositionKind.HOLDING].qty == 200
    assert by_kind[PositionKind.PLEDGED_COLLATERAL].qty == 100
    assert by_kind[PositionKind.CASH_POSITION].qty == -10
    assert not result.rejected
    assert result.coverage[0].status is CoverageStatus.COMPLETE


def test_position_ids_are_stable_and_unique():
    snap = b.snapshot(
        holdings=(b.holding(b.ALPHA_NSE, 200, 100),), positions=(b.net(b.FUT_NEAR, 2),)
    )
    first = [p.position_id for p in run(snap).positions]
    assert first == [p.position_id for p in run(snap).positions]
    assert len(set(first)) == len(first)
    assert "zerodha:zr-main/PLEDGED_COLLATERAL/NSE:EQ:ALPHA" in first


def test_units_and_lots_describe_the_same_derivative_position():
    in_units = run(b.snapshot(positions=(b.net(b.FUT_NEAR, 100, QuantityUnit.UNITS),)))
    in_lots = run(b.snapshot(positions=(b.net(b.FUT_NEAR, 2, QuantityUnit.LOTS),)))
    for result in (in_units, in_lots):
        (position,) = result.positions
        assert position.qty == Decimal(2)
        assert position.multiplier == Decimal(50)
        assert position.units == Decimal(100)


def test_short_units_convert_to_negative_lots():
    (position,) = run(
        b.snapshot(positions=(b.net(b.FUT_NEAR, -150, QuantityUnit.UNITS),))
    ).positions
    assert position.qty == Decimal(-3)


@pytest.mark.parametrize("units", [75, -75, 1, 149])
def test_units_that_are_not_whole_lots_are_rejected_not_rounded(units):
    result = run(b.snapshot(positions=(b.net(b.FUT_NEAR, units, QuantityUnit.UNITS),)))
    assert not result.positions
    (rejected,) = result.rejected
    assert rejected.code is ErrorCode.LOT_QUANTITY_MISMATCH
    assert rejected.section is Section.POSITIONS


def test_broker_lot_size_disagreeing_with_master_is_rejected():
    result = run(
        b.snapshot(positions=(b.net(b.FUT_NEAR, 2, QuantityUnit.LOTS, reported_lot_size=75),))
    )
    assert not result.positions
    assert result.rejected[0].code is ErrorCode.MULTIPLIER_MISMATCH


def test_matching_reported_lot_size_is_accepted():
    result = run(
        b.snapshot(positions=(b.net(b.FUT_NEAR, 100, QuantityUnit.UNITS, reported_lot_size=50),))
    )
    assert result.positions[0].qty == 2 and not result.rejected


def test_unknown_instrument_is_rejected_and_other_lines_survive():
    result = run(
        b.snapshot(
            holdings=(HoldingLine("NSE:EQ:GHOST", 10, 0), b.holding(b.ALPHA_NSE, 5)),
        )
    )
    assert [p.instrument.symbol for p in result.positions] == ["ALPHA"]
    assert result.rejected[0].code is ErrorCode.UNKNOWN_INSTRUMENT
    assert result.coverage[0].rejected_count == 1


def test_index_position_and_derivative_holding_are_unsupported():
    result = run(b.snapshot(holdings=(b.holding(b.FUT_NEAR, 1),), positions=(b.net(b.IDX, 1),)))
    assert not result.positions
    assert {r.code for r in result.rejected} == {ErrorCode.UNSUPPORTED_INSTRUMENT}
    assert {r.section for r in result.rejected} == {Section.HOLDINGS, Section.POSITIONS}


def test_flat_lines_produce_no_position():
    result = run(
        b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 0, 0),), positions=(b.net(b.FUT_NEAR, 0),))
    )
    assert not result.positions and not result.rejected


def test_account_without_a_snapshot_is_missing():
    result = consolidate([AccountInput(b.ZR)], b.UNIVERSE, b.NOW, b.CONSOLIDATION_RULES)
    (coverage,) = result.coverage
    assert coverage.status is CoverageStatus.MISSING
    assert coverage.reasons == (ErrorCode.SOURCE_UNAVAILABLE,)


def test_source_failure_code_is_propagated_to_coverage():
    failure = SourceFailure(ErrorCode.PERMISSION_DENIED, "consent not granted")
    result = consolidate(
        [AccountInput(b.ZR, failure=failure)], b.UNIVERSE, b.NOW, b.CONSOLIDATION_RULES
    )
    assert result.coverage[0].reasons == (ErrorCode.PERMISSION_DENIED,)
    assert result.coverage[0].status is CoverageStatus.MISSING


def test_unavailable_snapshot_is_missing_with_its_error_code():
    result = run(
        b.snapshot(available=False, error_code=ErrorCode.PERMISSION_DENIED, scope=frozenset())
    )
    assert result.coverage[0].status is CoverageStatus.MISSING
    assert result.coverage[0].reasons == (ErrorCode.PERMISSION_DENIED,)


def test_snapshot_from_an_unsupported_mode_is_refused():
    result = run(b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 5),), mode=TradingMode.LIVE_READ_ONLY))
    assert not result.positions
    assert result.coverage[0].reasons == (ErrorCode.CAPABILITY_MISSING,)


def test_snapshot_dated_after_valuation_time_is_refused():
    result = run(b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 5),), age_seconds=-1))
    assert not result.positions
    assert result.coverage[0].reasons == (ErrorCode.INVALID_INPUT,)


def test_snapshot_for_a_different_account_is_refused():
    wrong = AccountInput(b.ZR, snapshot=b.snapshot(account=b.UX))
    result = consolidate([wrong], b.UNIVERSE, b.NOW, b.CONSOLIDATION_RULES)
    assert result.coverage[0].reasons == (ErrorCode.INVALID_INPUT,)


def test_missing_section_makes_the_account_partial_but_keeps_what_arrived():
    result = run(
        b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 5),), scope=frozenset({Section.HOLDINGS}))
    )
    (coverage,) = result.coverage
    assert coverage.status is CoverageStatus.PARTIAL
    assert ErrorCode.ACCOUNT_PARTIAL in coverage.reasons
    assert coverage.sections_included == (Section.HOLDINGS,)
    assert len(result.positions) == 1


def test_source_declared_partial_makes_the_account_partial():
    result = run(b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 5),), partial=True))
    assert result.coverage[0].status is CoverageStatus.PARTIAL


@pytest.mark.parametrize("age, stale", [(300, False), (301, True)])
def test_snapshot_staleness_boundary(age, stale):
    result = run(b.snapshot(holdings=(b.holding(b.ALPHA_NSE, 5),), age_seconds=age))
    (coverage,) = result.coverage
    assert coverage.snapshot_stale is stale
    assert coverage.snapshot_age_seconds == age
    assert (ErrorCode.SNAPSHOT_STALE in coverage.reasons) is stale
    assert coverage.status is CoverageStatus.COMPLETE  # stale is flagged, still included

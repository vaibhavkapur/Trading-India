from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, Dict, List

import polars as pl
import pytest

from factor_engine.domain.contracts import (
    CONTRACT_SCHEMA_VERSION,
    OBSERVATION_FRAME_SCHEMA,
    SIDE_BUY,
    SIDE_SELL,
    STATUS_MISSING,
    STATUS_OK,
    Attribution,
    FactorObservationSet,
    PortfolioWeights,
    Rebalance,
    Trade,
    UniverseSnapshot,
)
from factor_engine.domain.timeutil import UTC
from factor_engine.errors import EngineError, ErrorCode

AS_OF = datetime(2021, 6, 30, 10, 0, tzinfo=UTC)
AS_OF_NAIVE = AS_OF.replace(tzinfo=None)


def _row(instrument: str = "A", **overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "observation_id": f"obs_{instrument}_{overrides.get('factor_id', 'earnings_yield')}",
        "instrument_id": instrument,
        "factor_id": "earnings_yield",
        "factor_version": "1.0.0",
        "as_of_utc": AS_OF_NAIVE,
        "value": 0.05,
        "unit": "ratio",
        "available_at_utc": AS_OF_NAIVE - timedelta(days=30),
        "status": STATUS_OK,
        "missing_reason": None,
        "source": "test",
    }
    row.update(overrides)
    return row


def _set(rows: List[Dict[str, Any]]) -> FactorObservationSet:
    frame = pl.DataFrame(rows, schema=OBSERVATION_FRAME_SCHEMA)
    return FactorObservationSet(as_of=AS_OF, dataset_id="test", frame=frame)


def _missing(instrument: str = "B", **overrides: Any) -> Dict[str, Any]:
    base = {
        "value": None,
        "available_at_utc": None,
        "status": STATUS_MISSING,
        "missing_reason": "NULL_INPUT",
    }
    base.update(overrides)
    return _row(instrument, **base)


def _code(rows: List[Dict[str, Any]]) -> ErrorCode:
    with pytest.raises(EngineError) as excinfo:
        _set(rows).validate()
    return excinfo.value.code


# --- FactorObservation -------------------------------------------------------------------------


def test_valid_observations_round_trip_to_records() -> None:
    observations = _set([_row("A"), _missing("B")]).validate()
    ok, missing = observations.records()
    assert ok.value == 0.05 and ok.available_at == AS_OF - timedelta(days=30)
    assert ok.as_of == AS_OF and ok.schema_version == CONTRACT_SCHEMA_VERSION
    assert missing.value is None and missing.missing_reason == "NULL_INPUT"
    exported = missing.to_dict()
    assert exported["value"] is None and exported["available_at"] is None
    assert exported["as_of"] == "2021-06-30T10:00:00Z"


def test_observation_available_after_decision_time_is_a_lookahead_violation() -> None:
    late = _row("A", available_at_utc=AS_OF_NAIVE + timedelta(seconds=1))
    assert _code([late]) is ErrorCode.LOOKAHEAD_VIOLATION
    _set([_row("A", available_at_utc=AS_OF_NAIVE)]).validate()  # exactly at decision time is fine


def test_unknown_values_may_not_be_coerced() -> None:
    assert _code([_missing(value=0.0)]) is ErrorCode.INVALID_INPUT  # a zero is not "missing"
    assert _code([_missing(missing_reason=None)]) is ErrorCode.INVALID_INPUT
    assert _code([_row(value=None)]) is ErrorCode.INVALID_INPUT
    assert _code([_row(value=float("nan"))]) is ErrorCode.INVALID_INPUT
    assert _code([_row(value=float("inf"))]) is ErrorCode.INVALID_INPUT
    assert _code([_row(available_at_utc=None)]) is ErrorCode.INVALID_INPUT
    assert _code([_row(status="ESTIMATED")]) is ErrorCode.INVALID_INPUT


def test_observation_set_consistency() -> None:
    assert _code([_row("A"), _row("A")]) is ErrorCode.INVALID_INPUT  # duplicate key
    other_time = _row("A", as_of_utc=AS_OF_NAIVE - timedelta(days=1))
    assert _code([other_time]) is ErrorCode.INVALID_INPUT
    wrong_schema = FactorObservationSet(
        as_of=AS_OF, dataset_id="test", frame=pl.DataFrame({"instrument_id": ["A"]})
    )
    with pytest.raises(EngineError) as excinfo:
        wrong_schema.validate()
    assert excinfo.value.code is ErrorCode.SCHEMA_MISMATCH


# --- UniverseSnapshot --------------------------------------------------------------------------


def _universe(**overrides: Any) -> UniverseSnapshot:
    fields: Dict[str, Any] = {
        "snapshot_id": "uni_1",
        "as_of": AS_OF,
        "dataset_id": "test",
        "rules": {"rules_version": "1.0.0"},
        "members": ("A", "B"),
        "sectors": {"A": "X", "B": "Y"},
        "exclusions": {"C": ("LOW_LIQUIDITY",)},
    }
    fields.update(overrides)
    return UniverseSnapshot(**fields)


def test_universe_snapshot_validation() -> None:
    exported = _universe().validate().to_dict()
    assert exported["members"] == ["A", "B"] and exported["exclusions"] == {"C": ["LOW_LIQUIDITY"]}
    for broken in (
        _universe(members=("B", "A")),
        _universe(members=("A", "A"), sectors={"A": "X"}),
        _universe(exclusions={"A": ("LOW_LIQUIDITY",)}),
        _universe(sectors={"A": "X"}),
        _universe(exclusions={"C": ()}),
    ):
        with pytest.raises(EngineError) as excinfo:
            broken.validate()
        assert excinfo.value.code is ErrorCode.INVALID_INPUT


# --- PortfolioWeights --------------------------------------------------------------------------


def _weights(**overrides: Any) -> PortfolioWeights:
    fields: Dict[str, Any] = {
        "portfolio_id": "pf_1",
        "as_of": AS_OF,
        "universe_snapshot_id": "uni_1",
        "weights_ppm": {"A": 400_000, "B": 350_000, "C": 249_000},
        "cash_ppm": 1_000,
        "sectors": {"A": "X", "B": "Y", "C": "Y"},
        "name_cap_ppm": 400_000,
        "sector_cap_ppm": 600_000,
    }
    fields.update(overrides)
    return PortfolioWeights(**fields)


def test_portfolio_weights_must_sum_exactly_and_respect_caps() -> None:
    portfolio = _weights().validate()
    assert portfolio.sector_weights_ppm() == {"X": 400_000, "Y": 599_000}
    assert portfolio.to_dict()["schema_version"] == CONTRACT_SCHEMA_VERSION
    for broken in (
        _weights(cash_ppm=999),  # one ppm short
        _weights(cash_ppm=1_001),  # one ppm over
        _weights(weights_ppm={"A": 400_001, "B": 350_000, "C": 249_000}, cash_ppm=999),
        _weights(sector_cap_ppm=598_999),
        _weights(weights_ppm={"A": 400_000, "B": 601_000, "C": -1_000}, cash_ppm=0),  # short
        _weights(weights_ppm={"A": 400_000, "B": 350_000, "C": 0}, cash_ppm=250_000),
        _weights(weights_ppm={"A": 400_000.0, "B": 350_000, "C": 249_000}),
        _weights(cash_ppm=-1),
        _weights(sectors={"A": "X", "B": "Y"}),
    ):
        with pytest.raises(EngineError) as excinfo:
            broken.validate()
        assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_frozen_holdings_are_exempt_from_caps_only_when_listed() -> None:
    over = {
        "weights_ppm": {"A": 700_000, "B": 300_000},
        "cash_ppm": 0,
        "sectors": {"A": "X", "B": "Y"},
    }
    with pytest.raises(EngineError):
        _weights(**over).validate()
    with pytest.raises(EngineError):  # name exempt, but its sector is not
        _weights(cap_exempt_instruments=("A",), **over).validate()
    _weights(cap_exempt_instruments=("A",), cap_exempt_sectors=("X",), **over).validate()


# --- Rebalance ---------------------------------------------------------------------------------


def _rebalance(**overrides: Any) -> Rebalance:
    buy = Trade("A", SIDE_BUY, 10, 1_000, 10_000, {"brokerage": 3, "stt": 10})
    sell = Trade("B", SIDE_SELL, 5, 2_000, 10_000, {"brokerage": 3, "stt": 10})
    fields: Dict[str, Any] = {
        "rebalance_id": "rb_1",
        "portfolio_id": "pf_1",
        "signal_date": date(2021, 6, 30),
        "decision_time": AS_OF,
        "execution_date": date(2021, 7, 1),
        "nav_pre_paise": 100_000,
        "nav_post_paise": 99_974,
        "cash_pre_paise": 500,
        "cash_post_paise": 474,
        "trades": (buy, sell),
        "skipped": (),
    }
    fields.update(overrides)
    return Rebalance(**fields)


def test_rebalance_ledger_identities() -> None:
    rebalance = _rebalance().validate()
    assert rebalance.buy_notional_paise == 10_000 and rebalance.sell_notional_paise == 10_000
    assert rebalance.total_cost_paise == 26
    assert rebalance.costs_paise == {"brokerage": 6, "stt": 20}
    assert rebalance.turnover_ppm == 20_000 * 1_000_000 // (2 * 100_000) == 100_000
    exported = rebalance.to_dict()
    assert exported["execution_mode"] == "simulated"
    assert exported["turnover_ppm"] == 100_000


def test_rebalance_breaks_are_detected() -> None:
    for broken in (_rebalance(cash_post_paise=475), _rebalance(nav_post_paise=99_975)):
        with pytest.raises(EngineError) as excinfo:
            broken.validate()
        assert excinfo.value.code is ErrorCode.RECONCILIATION_BREAK
    overdrawn = _rebalance(cash_pre_paise=0, cash_post_paise=-26)
    with pytest.raises(EngineError) as excinfo:
        overdrawn.validate()
    assert excinfo.value.code is ErrorCode.RECONCILIATION_BREAK


def test_rebalance_cannot_execute_on_or_before_the_signal_date() -> None:
    for execution in (date(2021, 6, 30), date(2021, 6, 29)):
        with pytest.raises(EngineError) as excinfo:
            _rebalance(execution_date=execution).validate()
        assert excinfo.value.code is ErrorCode.LOOKAHEAD_VIOLATION


def test_malformed_trades_are_rejected() -> None:
    good = _rebalance().trades[0]
    for bad in (
        replace(good, notional_paise=10_001),
        replace(good, quantity=0, notional_paise=0),
        replace(good, side="SHORT"),
        replace(good, costs_paise={"brokerage": -1}),
    ):
        with pytest.raises(EngineError) as excinfo:
            _rebalance(trades=(bad,)).validate()
        assert excinfo.value.code is ErrorCode.INVALID_INPUT


# --- Attribution -------------------------------------------------------------------------------


def _attribution(**overrides: Any) -> Attribution:
    fields: Dict[str, Any] = {
        "attribution_id": "attr_1",
        "period_start": date(2021, 7, 1),
        "period_end": date(2021, 8, 2),
        "nav_before_costs_paise": 100_000,
        "nav_start_paise": 99_974,
        "nav_end_paise": 101_474,
        "pnl_by_instrument_paise": {"A": 2_000, "B": -500},
        "pnl_by_sector_paise": {"X": 2_000, "Y": -500},
        "cost_paise": 26,
        "cost_by_component_paise": {"brokerage": 6, "stt": 20},
        "benchmark_id": "SYNCAP_TR",
        "benchmark_return": 0.01,
    }
    fields.update(overrides)
    return Attribution(**fields)


def test_attribution_reconciles_with_zero_residual() -> None:
    attribution = _attribution().validate()
    assert attribution.price_pnl_paise == 1_500 and attribution.residual_paise == 0
    assert attribution.gross_return == pytest.approx(0.015)
    assert attribution.net_return == pytest.approx(0.01474)
    assert attribution.active_return == pytest.approx(0.00474)
    assert _attribution(benchmark_return=None).validate().active_return is None


def test_attribution_breaks_are_detected() -> None:
    for broken in (
        _attribution(nav_end_paise=101_475),  # one unexplained paisa
        _attribution(nav_start_paise=99_975),
        _attribution(cost_by_component_paise={"brokerage": 6}),
        _attribution(pnl_by_sector_paise={"X": 2_000, "Y": -501}),
    ):
        with pytest.raises(EngineError) as excinfo:
            broken.validate()
        assert excinfo.value.code is ErrorCode.RECONCILIATION_BREAK

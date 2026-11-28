from __future__ import annotations

import copy
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict

import pytest

from factor_engine.adapters.cost_schedule import load_cost_schedule, parse_cost_schedule
from factor_engine.adapters.fixture_generator import cost_schedule
from factor_engine.domain.contracts import SIDE_BUY, SIDE_SELL
from factor_engine.domain.costs import COST_COMPONENTS, CostModel
from factor_engine.errors import EngineError, ErrorCode

# Rates in the fixture schedule (illustrative, not statutory):
#   brokerage 0.0003, STT 0.001 each side, SEBI fee 0.000001, GST 18% of fees, slippage 0.001
#   to 2020-06-30:   exchange txn 0.0000325, stamp duty on buys 0.0001
#   from 2020-07-01: exchange txn 0.00003,   stamp duty on buys 0.00015
NOTIONAL = 10_000_000  # INR 1,00,000.00 in paise


@pytest.fixture()
def model() -> CostModel:
    return parse_cost_schedule(cost_schedule())


def test_buy_costs_match_a_hand_calculation(model: CostModel) -> None:
    costs = model.trade_costs(SIDE_BUY, NOTIONAL, date(2021, 1, 4))
    assert costs == {
        "brokerage": 3_000,  # 10,000,000 x 0.0003
        "stt": 10_000,  # x 0.001
        "exchange_txn": 300,  # x 0.00003
        "sebi_fee": 10,  # x 0.000001
        "stamp_duty": 1_500,  # x 0.00015, buys only
        "gst": 596,  # 18% of (3,000 + 300 + 10) = 595.8 -> 596
        "slippage": 10_000,  # x 0.001
    }
    assert tuple(costs) == COST_COMPONENTS
    assert sum(costs.values()) == 25_406


def test_sell_pays_no_stamp_duty(model: CostModel) -> None:
    costs = model.trade_costs(SIDE_SELL, NOTIONAL, date(2021, 1, 4))
    assert costs["stamp_duty"] == 0
    assert sum(costs.values()) == 25_406 - 1_500


def test_rates_are_effective_dated(model: CostModel) -> None:
    before = model.trade_costs(SIDE_BUY, NOTIONAL, date(2020, 6, 30))
    after = model.trade_costs(SIDE_BUY, NOTIONAL, date(2020, 7, 1))
    assert (before["exchange_txn"], before["stamp_duty"]) == (325, 1_000)
    assert (after["exchange_txn"], after["stamp_duty"]) == (300, 1_500)
    assert before["gst"] == 600  # 18% of (3,000 + 325 + 10) = 600.3 -> 600


def test_no_schedule_entry_for_the_trade_date_is_stale_input(model: CostModel) -> None:
    with pytest.raises(EngineError) as excinfo:
        model.trade_costs(SIDE_BUY, NOTIONAL, date(2017, 12, 29))
    assert excinfo.value.code is ErrorCode.STALE_INPUT


def test_each_component_rounds_half_up_per_fill(model: CostModel) -> None:
    # 5,000 paise x 0.0003 = 1.5 -> 2; x 0.001 = 5; x 0.00003 = 0.15 -> 0; x 0.000001 -> 0
    costs = model.trade_costs(SIDE_SELL, 5_000, date(2021, 1, 4))
    assert costs == {
        "brokerage": 2,
        "stt": 5,
        "exchange_txn": 0,
        "sebi_fee": 0,
        "stamp_duty": 0,
        "gst": 0,  # 18% of 2 = 0.36 -> 0
        "slippage": 5,
    }
    assert all(v == 0 for v in model.trade_costs(SIDE_BUY, 0, date(2021, 1, 4)).values())


def test_multiplier_scales_rates_without_scaling_gst_twice(model: CostModel) -> None:
    free = model.with_multiplier(Decimal(0)).trade_costs(SIDE_BUY, NOTIONAL, date(2021, 1, 4))
    assert set(free.values()) == {0}
    doubled = model.with_multiplier(Decimal(2)).trade_costs(SIDE_BUY, NOTIONAL, date(2021, 1, 4))
    assert doubled["brokerage"] == 6_000 and doubled["slippage"] == 20_000
    assert doubled["gst"] == 1_192  # 18% of the doubled fees (6,620), not 4x the base GST
    with pytest.raises(EngineError):
        model.with_multiplier(Decimal(-1))


def test_bad_trades_are_rejected(model: CostModel) -> None:
    for side, notional in (("SHORT", NOTIONAL), (SIDE_BUY, -1)):
        with pytest.raises(EngineError) as excinfo:
            model.trade_costs(side, notional, date(2021, 1, 4))
        assert excinfo.value.code is ErrorCode.INVALID_INPUT


def _broken(mutate: Any) -> Dict[str, Any]:
    document = copy.deepcopy(cost_schedule())
    mutate(document)
    return document


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d.update(schema_version="2.0.0"), ErrorCode.SCHEMA_MISMATCH),
        (lambda d: d.update(currency="USD"), ErrorCode.INVALID_INPUT),
        (lambda d: d.update(entries=[]), ErrorCode.INVALID_INPUT),
        (lambda d: d["entries"][0].update(brokerage=0.0003), ErrorCode.INVALID_INPUT),  # float
        (lambda d: d["entries"][0].pop("stt_sell"), ErrorCode.INVALID_INPUT),
        (lambda d: d["entries"][0].update(slippage="1.5"), ErrorCode.INVALID_INPUT),
        (lambda d: d["entries"][0].update(effective_from="2018/01/01"), ErrorCode.INVALID_INPUT),
        (lambda d: d["entries"][0].update(effective_to="2020-07-01"), ErrorCode.INVALID_INPUT),
        (lambda d: d["entries"][0].update(effective_to=None), ErrorCode.INVALID_INPUT),  # overlap
        (lambda d: d["entries"][1].update(effective_to="2020-01-01"), ErrorCode.INVALID_INPUT),
    ],
)
def test_malformed_schedules_are_rejected(mutate: Any, code: ErrorCode) -> None:
    with pytest.raises(EngineError) as excinfo:
        parse_cost_schedule(_broken(mutate))
    assert excinfo.value.code is code


def test_schedule_file_errors(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as excinfo:
        load_cost_schedule(tmp_path / "absent.json")
    assert excinfo.value.code is ErrorCode.SOURCE_UNAVAILABLE
    path = tmp_path / "schedule.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(EngineError) as excinfo:
        load_cost_schedule(path)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
    path.write_text(json.dumps(cost_schedule()), encoding="utf-8")
    assert load_cost_schedule(path).schedule_id == "synthetic-delivery-equity-v1"


def test_a_gap_between_entries_is_reported_when_a_trade_falls_in_it() -> None:
    document = _broken(lambda d: d["entries"][0].update(effective_to="2020-03-31"))
    gapped = parse_cost_schedule(document)
    with pytest.raises(EngineError) as excinfo:
        gapped.trade_costs(SIDE_BUY, NOTIONAL, date(2020, 5, 1))
    assert excinfo.value.code is ErrorCode.STALE_INPUT

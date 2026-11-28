"""M3: deterministic, instantaneous stress scenarios.

* Cash and futures are linear: ``pnl = notional * spot_shock``. The shock is
  applied to the instrument's own price, so a future keeps its basis in
  proportion.
* Options are fully revalued with the option model at the shocked spot and
  shifted volatility, time unchanged. The base value is the model value at
  the calibrated volatility (not the market premium), so a zero shock gives
  exactly zero.
* Unvalued positions cannot be stressed. They are counted, and the scenario
  result is marked incomplete rather than assuming they lose nothing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal

from cross_broker_risk.domain.exposure import sector_of
from cross_broker_risk.domain.models import (
    PositionKind,
    StressResult,
    StressScenario,
    Valuation,
)
from cross_broker_risk.domain.money import ONE, ZERO, money
from cross_broker_risk.domain.options import IV_MIN, OptionModel
from cross_broker_risk.domain.valuation import ValuationRules

_UNIT_PRICE = Decimal("0.0001")
_IV_FLOOR = Decimal(repr(IV_MIN))


def _unit_price(value: float) -> Decimal:
    return Decimal(repr(value)).quantize(_UNIT_PRICE, rounding=ROUND_HALF_EVEN)


def run_scenario(
    scenario: StressScenario,
    valuations: Sequence[Valuation],
    sectors: Mapping[str, str],
    rules: ValuationRules,
    option_model: OptionModel,
) -> StressResult:
    linear = ZERO
    option = ZERO
    by_underlying: dict[str, Decimal] = defaultdict(lambda: ZERO)
    by_account: dict[str, Decimal] = defaultdict(lambda: ZERO)
    position_pnl: dict[str, Decimal] = {}
    excluded = 0

    for valuation in valuations:
        if not valuation.valued:
            excluded += 1
            continue
        position = valuation.position
        underlying_key = position.underlying.economic_key
        shock = scenario.spot_shock_for(underlying_key, sector_of(underlying_key, sectors))

        if position.kind is PositionKind.OPTION:
            pnl = _option_pnl(valuation, shock, scenario.iv_shift, rules, option_model)
            option += pnl
        else:
            assert valuation.notional is not None
            pnl = money(valuation.notional * shock)
            linear += pnl

        position_pnl[position.position_id] = pnl
        by_underlying[underlying_key] += pnl
        by_account[position.account.key] += pnl

    return StressResult(
        scenario_id=scenario.scenario_id,
        version=scenario.version,
        name=scenario.name,
        total_pnl=linear + option,
        linear_pnl=linear,
        option_pnl=option,
        by_underlying=dict(sorted(by_underlying.items())),
        by_account=dict(sorted(by_account.items())),
        position_pnl=dict(sorted(position_pnl.items())),
        positions_included=len(position_pnl),
        positions_excluded=excluded,
    )


def _option_pnl(
    valuation: Valuation,
    spot_shock: Decimal,
    iv_shift: Decimal,
    rules: ValuationRules,
    option_model: OptionModel,
) -> Decimal:
    instrument = valuation.position.instrument
    assert valuation.underlying_mark is not None and valuation.underlying_mark.price is not None
    assert instrument.strike is not None and instrument.right is not None
    assert valuation.implied_vol is not None and valuation.time_to_expiry_years is not None

    spot = valuation.underlying_mark.price
    strike = float(instrument.strike)
    tte = float(valuation.time_to_expiry_years)
    rate = float(rules.risk_free_rate)

    base_price, _ = option_model.value(
        instrument.right, float(spot), strike, tte, rate, float(valuation.implied_vol)
    )
    shocked_vol = max(valuation.implied_vol + iv_shift, _IV_FLOOR)
    shocked_price, _ = option_model.value(
        instrument.right,
        float(spot * (ONE + spot_shock)),
        strike,
        tte,
        rate,
        float(shocked_vol),
    )
    return money(valuation.position.units * (_unit_price(shocked_price) - _unit_price(base_price)))

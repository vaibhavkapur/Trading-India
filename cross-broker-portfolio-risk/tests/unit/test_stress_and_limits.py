"""M3: deterministic shocks and limit evaluation."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cross_broker_risk.domain.exposure import aggregate_exposure
from cross_broker_risk.domain.limits import LimitSet, breaches, evaluate_limits
from cross_broker_risk.domain.models import LimitStatus, PositionKind, StressScenario
from cross_broker_risk.domain.stress import run_scenario
from cross_broker_risk.domain.valuation import value_positions
from tests.support import builders as b

D = Decimal


def scenario(default="0", sectors=None, underlyings=None, iv_shift="0"):
    return StressScenario(
        scenario_id="SCN-TEST",
        version="1",
        name="test",
        default_spot_shock=D(default),
        sector_spot_shocks={k: D(v) for k, v in (sectors or {}).items()},
        underlying_spot_shocks={k: D(v) for k, v in (underlyings or {}).items()},
        iv_shift=D(iv_shift),
    )


def valued(*positions, quotes=b.DEFAULT_QUOTES):
    return value_positions(positions, quotes, b.NOW, b.VALUATION_RULES, b.MODEL)


def stress(scn, *positions, quotes=b.DEFAULT_QUOTES):
    return run_scenario(
        scn, valued(*positions, quotes=quotes), b.SECTORS, b.VALUATION_RULES, b.MODEL
    )


BOOK = (
    b.position(b.ALPHA_NSE, 200),
    b.position(b.BETA, 10),
    b.position(b.FUT_NEAR, -2),
    b.position(b.CALL, -1),
    b.position(b.PUT, 2),
)


def test_zero_shock_is_exactly_zero_for_every_position_including_options():
    result = stress(scenario(), *BOOK)
    assert result.total_pnl == 0 and result.linear_pnl == 0 and result.option_pnl == 0
    assert all(pnl == 0 for pnl in result.position_pnl.values())
    assert result.positions_included == len(BOOK) and result.complete


def test_linear_pnl_is_notional_times_shock():
    result = stress(scenario("-0.10"), b.position(b.ALPHA_NSE, 200), b.position(b.FUT_NEAR, -2))
    # 200 x 1500 x -10% = -30000 ; -2 x 50 x 24100 x -10% = +241000
    assert result.position_pnl["zerodha:zr-main/HOLDING/NSE:EQ:ALPHA"] == D("-30000.00")
    assert result.position_pnl["zerodha:zr-main/FUTURE/NSE:FUT:IDX50:2026-12-29"] == D("241000.00")
    assert result.total_pnl == D("211000.00")
    assert result.option_pnl == 0


def test_shock_precedence_is_underlying_then_sector_then_default():
    scn = scenario(
        "-0.01", sectors={"FINANCIALS": "-0.05"}, underlyings={"EQ:INE0ALPHA011": "-0.20"}
    )
    assert scn.spot_shock_for("EQ:INE0ALPHA011", "FINANCIALS") == D("-0.20")
    assert scn.spot_shock_for("EQ:OTHER", "FINANCIALS") == D("-0.05")
    assert scn.spot_shock_for("EQ:OTHER", "ENERGY") == D("-0.01")


def test_sector_shock_only_moves_that_sector():
    result = stress(
        scenario(sectors={"FINANCIALS": "-0.15"}),
        b.position(b.ALPHA_NSE, 200),
        b.position(b.BETA, 10),
        b.position(b.CALL, -1),
    )
    assert result.by_underlying == {
        "EQ:INE0ALPHA011": D("-45000.00"),
        "EQ:INE0BETAA011": D("0.00"),
        "IDX:IDX50": D("0.00"),
    }


def test_option_direction_under_spot_shocks():
    up = stress(scenario("0.05"), b.position(b.CALL, 1), b.position(b.PUT, 1))
    down = stress(scenario("-0.05"), b.position(b.CALL, 1), b.position(b.PUT, 1))
    call, put = b.CALL.instrument_id, b.PUT.instrument_id
    assert up.position_pnl[f"zerodha:zr-main/OPTION/{call}"] > 0
    assert up.position_pnl[f"zerodha:zr-main/OPTION/{put}"] < 0
    assert down.position_pnl[f"zerodha:zr-main/OPTION/{call}"] < 0
    assert down.position_pnl[f"zerodha:zr-main/OPTION/{put}"] > 0


def test_a_long_option_cannot_lose_more_than_its_premium():
    result = stress(scenario("-0.50"), b.position(b.CALL, 1))
    premium_paid = D("10500.00")  # 1 lot x 50 x 210
    # The base value is the model price at the 6 dp implied volatility, which
    # can differ from the quoted premium by a fraction of a paisa per unit.
    assert -premium_paid - D("1.00") <= result.total_pnl < 0


def test_volatility_shift_alone_changes_only_options():
    result = stress(scenario(iv_shift="0.05"), b.position(b.ALPHA_NSE, 200), b.position(b.CALL, 1))
    assert result.linear_pnl == 0
    assert result.option_pnl > 0  # long option gains when volatility rises


def test_volatility_is_floored_rather_than_going_negative():
    result = stress(scenario(iv_shift="-5"), b.position(b.CALL, 1))
    assert result.total_pnl < 0  # priced at the floor volatility, not rejected


def test_unvalued_positions_make_a_scenario_incomplete():
    quotes = {k: v for k, v in b.DEFAULT_QUOTES.items() if k != b.BETA.instrument_id}
    result = stress(
        scenario("-0.10"), b.position(b.ALPHA_NSE, 200), b.position(b.BETA, 10), quotes=quotes
    )
    assert result.positions_excluded == 1 and not result.complete
    assert result.total_pnl == D("-30000.00")


def test_position_pnl_adds_up_to_the_totals():
    result = stress(scenario("-0.10", iv_shift="0.05"), *BOOK)
    zero = D(0)
    assert sum(result.position_pnl.values(), zero) == result.total_pnl
    assert sum(result.by_underlying.values(), zero) == result.total_pnl
    assert sum(result.by_account.values(), zero) == result.total_pnl
    assert result.linear_pnl + result.option_pnl == result.total_pnl


# ---- limits ---------------------------------------------------------------


def exposure_for(*positions):
    return aggregate_exposure(valued(*positions), b.SECTORS)


def statuses(checks):
    return {(c.limit_id, c.scope): c.status for c in checks}


def test_limit_within_threshold_on_complete_data_is_ok():
    exposure = exposure_for(b.position(b.ALPHA_NSE, 200))
    checks = evaluate_limits(LimitSet(max_gross_notional=D("300000.00")), exposure, [], True)
    assert statuses(checks) == {("max_gross_notional", "portfolio"): LimitStatus.OK}


def test_limit_is_breached_only_strictly_above_threshold():
    exposure = exposure_for(b.position(b.ALPHA_NSE, 200))
    checks = evaluate_limits(LimitSet(max_gross_notional=D("299999.99")), exposure, [], True)
    (breach,) = breaches(checks)
    assert breach.observed == D("300000.00") and breach.excess == D("0.01")
    assert not breach.evaluated_on_partial_data


def test_unbreached_limit_on_partial_data_is_indeterminate_not_ok():
    exposure = exposure_for(b.position(b.ALPHA_NSE, 200))
    checks = evaluate_limits(LimitSet(max_gross_notional=D("1000000")), exposure, [], False)
    assert checks[0].status is LimitStatus.INDETERMINATE
    assert checks[0].evaluated_on_partial_data


def test_breach_on_partial_data_is_still_a_breach_and_is_flagged():
    exposure = exposure_for(b.position(b.ALPHA_NSE, 200))
    checks = evaluate_limits(LimitSet(max_gross_notional=D("1")), exposure, [], False)
    (breach,) = breaches(checks)
    assert breach.evaluated_on_partial_data


def test_undefined_share_is_indeterminate():
    exposure = exposure_for(
        b.position(b.FUT_NEAR, 1, account=b.ZR), b.position(b.FUT_NEAR, -1, account=b.UX)
    )
    checks = evaluate_limits(LimitSet(max_underlying_share=D("0.5")), exposure, [], True)
    assert checks[0].observed is None and checks[0].status is LimitStatus.INDETERMINATE


def test_concentration_limits_are_checked_per_underlying_and_sector():
    exposure = exposure_for(
        b.position(b.ALPHA_NSE, 100), b.position(b.BETA, 100, kind=PositionKind.HOLDING)
    )
    checks = evaluate_limits(
        LimitSet(max_underlying_share=D("0.60"), max_sector_share=D("0.60")), exposure, [], True
    )
    # 150000 of 230000 is 65.2%; 80000 of 230000 is 34.8%.
    assert statuses(checks) == {
        ("max_underlying_share", "underlying:EQ:INE0ALPHA011"): LimitStatus.BREACH,
        ("max_underlying_share", "underlying:EQ:INE0BETAA011"): LimitStatus.OK,
        ("max_sector_share", "sector:FINANCIALS"): LimitStatus.BREACH,
        ("max_sector_share", "sector:ENERGY"): LimitStatus.OK,
    }


@pytest.mark.parametrize(
    "shock, limit, expected",
    [
        ("-0.10", "29999.99", LimitStatus.BREACH),  # loss 30000
        ("-0.10", "30000.00", LimitStatus.OK),
        ("0.10", "1", LimitStatus.OK),  # a gain is a loss of zero
    ],
)
def test_stress_loss_limit(shock, limit, expected):
    positions = (b.position(b.ALPHA_NSE, 200),)
    result = stress(scenario(shock), *positions)
    checks = evaluate_limits(
        LimitSet(max_stress_loss=D(limit)), exposure_for(*positions), [result], True
    )
    assert checks[0].status is expected
    assert checks[0].scope == "scenario:SCN-TEST"


def test_incomplete_scenario_cannot_pass_a_stress_limit():
    quotes = {k: v for k, v in b.DEFAULT_QUOTES.items() if k != b.BETA.instrument_id}
    result = stress(
        scenario("-0.10"), b.position(b.ALPHA_NSE, 200), b.position(b.BETA, 10), quotes=quotes
    )
    checks = evaluate_limits(
        LimitSet(max_stress_loss=D("1000000")),
        exposure_for(b.position(b.ALPHA_NSE, 200)),
        [result],
        True,
    )
    assert checks[0].status is LimitStatus.INDETERMINATE


def test_no_limits_configured_means_no_checks():
    assert evaluate_limits(LimitSet(), exposure_for(b.position(b.ALPHA_NSE, 1)), [], True) == ()

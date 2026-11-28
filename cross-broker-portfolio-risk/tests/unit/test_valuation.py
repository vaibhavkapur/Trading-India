"""M2: prices, multipliers, freshness and uncertainty rules."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal

import pytest

from cross_broker_risk.domain.models import OptionRight, PositionKind, PriceStatus, Quote
from cross_broker_risk.domain.options import implied_volatility, time_to_expiry_years
from cross_broker_risk.domain.valuation import mark_price, value_position
from cross_broker_risk.errors import ErrorCode
from tests.support import builders as b


def value(position, quotes=b.DEFAULT_QUOTES, now=b.NOW):
    return value_position(position, quotes, now, b.VALUATION_RULES, b.MODEL)


def with_quote(*replacements):
    merged = dict(b.DEFAULT_QUOTES)
    merged.update(b.quotes(*replacements))
    return merged


def without(instrument):
    return {k: v for k, v in b.DEFAULT_QUOTES.items() if k != instrument.instrument_id}


# ---- price marks ----------------------------------------------------------


@pytest.mark.parametrize("age, status", [(120, PriceStatus.FRESH), (121, PriceStatus.STALE)])
def test_price_staleness_boundary(age, status):
    mark = mark_price("X", b.quote(b.ALPHA_NSE, "10.00", age_seconds=age), b.NOW, b.VALUATION_RULES)
    assert mark.status is status
    assert mark.age_seconds == age
    assert mark.price == Decimal("10.00")  # a stale price is still reported


def test_missing_quote_is_missing_not_zero():
    mark = mark_price("X", None, b.NOW, b.VALUATION_RULES)
    assert mark.status is PriceStatus.MISSING and mark.price is None


def test_last_price_is_preferred_and_mid_is_the_fallback():
    last = mark_price("X", b.quote(b.BETA, "10.00", "9.00", "9.50"), b.NOW, b.VALUATION_RULES)
    assert (last.price, last.basis) == (Decimal("10.00"), "LAST")
    mid = mark_price("X", b.quote(b.BETA, None, "9.00", "9.50"), b.NOW, b.VALUATION_RULES)
    assert (mid.price, mid.basis) == (Decimal("9.25"), "MID")


def test_one_sided_quote_without_last_is_missing():
    mark = mark_price("X", b.quote(b.BETA, None, "9.00", None), b.NOW, b.VALUATION_RULES)
    assert mark.status is PriceStatus.MISSING


def test_quote_dated_after_valuation_time_is_not_used():
    mark = mark_price("X", b.quote(b.BETA, "10.00", age_seconds=-5), b.NOW, b.VALUATION_RULES)
    assert mark.status is PriceStatus.MISSING and mark.price is None


def test_age_uses_exchange_time_when_available_else_receive_time():
    exchange = mark_price("X", b.quote(b.BETA, "10.00"), b.NOW, b.VALUATION_RULES)
    receive = mark_price(
        "X", b.quote(b.BETA, "10.00", with_exchange_ts=False), b.NOW, b.VALUATION_RULES
    )
    assert exchange.timestamp_basis == "EXCHANGE"
    assert receive.timestamp_basis == "RECEIVE"


def test_uncertainty_is_half_spread_or_unknown():
    two_sided = mark_price("X", b.quote(b.BETA, "10.00", "9.90", "10.20"), b.NOW, b.VALUATION_RULES)
    one_sided = mark_price("X", b.quote(b.BETA, "10.00"), b.NOW, b.VALUATION_RULES)
    assert two_sided.unit_uncertainty == Decimal("0.15")
    assert one_sided.unit_uncertainty is None


# ---- position valuation ---------------------------------------------------


def test_cash_position_notional_and_uncertainty():
    v = value(b.position(b.ALPHA_NSE, 200))
    assert v.notional == v.market_value == v.delta_exposure == Decimal("300000.00")
    assert v.delta == 1
    assert v.value_uncertainty == Decimal("100.00")  # 200 x half-spread 0.50
    assert v.valued and not v.flags


def test_future_notional_uses_lot_size_and_has_no_market_value():
    v = value(b.position(b.FUT_NEAR, -2))
    assert v.notional == Decimal("-2410000.00")  # -2 lots x 50 x 24100
    assert v.delta_exposure == Decimal("-2410000.00")
    assert v.market_value is None  # unknown without entry prices, not zero


def test_option_notional_uses_spot_and_delta_exposure_uses_delta():
    v = value(b.position(b.CALL, -1))
    assert v.notional == Decimal("-1200000.00")  # -1 lot x 50 x spot 24000
    assert v.market_value == Decimal("-10500.00")  # -1 lot x 50 x premium 210
    assert Decimal("0") < v.delta < Decimal("1")
    assert v.delta_exposure == (Decimal(-50) * v.delta * Decimal("24000")).quantize(Decimal("0.01"))
    assert v.implied_vol is not None and v.time_to_expiry_years == Decimal("0.08772831")


def test_put_delta_is_negative_so_a_long_put_is_short_delta():
    v = value(b.position(b.PUT, 2))
    assert Decimal("-1") < v.delta < Decimal("0")
    assert v.notional > 0 and v.delta_exposure < 0


def test_missing_price_excludes_the_position_with_unknown_values():
    v = value(b.position(b.BETA, 10), without(b.BETA))
    assert not v.valued
    assert v.exclusion_reasons == (ErrorCode.PRICE_MISSING,)
    assert v.notional is None and v.delta_exposure is None and v.market_value is None


def test_stale_price_is_used_and_flagged():
    v = value(b.position(b.BETA, 10), with_quote(b.quote(b.BETA, "800.00", age_seconds=600)))
    assert v.valued and v.stale
    assert ErrorCode.PRICE_STALE in v.flags
    assert v.notional == Decimal("8000.00")


def test_unknown_uncertainty_is_flagged_not_zero():
    v = value(b.position(b.BETA, 10))
    assert v.value_uncertainty is None
    assert ErrorCode.UNCERTAINTY_UNKNOWN in v.flags


def test_option_without_underlying_price_is_excluded():
    v = value(b.position(b.CALL, 1), without(b.IDX))
    assert v.exclusion_reasons == (ErrorCode.UNDERLYING_PRICE_MISSING,)


def test_option_with_stale_underlying_is_flagged():
    v = value(b.position(b.CALL, 1), with_quote(b.quote(b.IDX, "24000.00", age_seconds=900)))
    assert v.valued and v.stale
    assert ErrorCode.UNDERLYING_PRICE_STALE in v.flags


def test_option_premium_below_intrinsic_has_no_greeks():
    # With spot at 26000 the 24500 call is worth at least about 1640, so a
    # premium of 100 is below anything the model can produce at any volatility.
    below_intrinsic = with_quote(b.quote(b.IDX, "26000.00"), b.quote(b.CALL, "100.00"))
    v = value(b.position(b.CALL, 1), below_intrinsic)
    assert v.exclusion_reasons == (ErrorCode.GREEKS_UNAVAILABLE,)
    assert v.delta is None and v.delta_exposure is None


def test_expired_derivative_is_excluded():
    after_expiry = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)  # 15:30 IST
    quotes = b.quotes(
        *[
            Quote(q.instrument_id, q.last, q.bid, q.ask, after_expiry, after_expiry, "test")
            for q in b.DEFAULT_QUOTES.values()
        ]
    )
    v = value(b.position(b.FUT_NEAR, 1), quotes, after_expiry)
    assert ErrorCode.INSTRUMENT_EXPIRED in v.exclusion_reasons
    assert value(b.position(b.FUT_FAR, 1), quotes, after_expiry).valued


# ---- option helpers -------------------------------------------------------


def test_time_to_expiry_is_act_365_to_1530_ist():
    tte = time_to_expiry_years(date(2026, 12, 29), time(15, 30), b.NOW)
    assert tte == (Decimal(32 * 86400 + 1800) / Decimal(365 * 86400)).quantize(
        Decimal("0.00000001")
    )
    assert time_to_expiry_years(date(2026, 11, 27), time(15, 0), b.NOW) is None  # exactly now


def test_implied_volatility_round_trips_a_model_price():
    price, _ = b.MODEL.value(OptionRight.CALL, 24000.0, 24500.0, 0.0877, 0.065, 0.18)
    solved = implied_volatility(b.MODEL, OptionRight.CALL, price, 24000.0, 24500.0, 0.0877, 0.065)
    assert solved == pytest.approx(0.18, abs=1e-9)


@pytest.mark.parametrize("price", [-1.0, 0.0, 24000.0, 30000.0])
def test_implied_volatility_refuses_prices_outside_model_range(price):
    # A call is worth more than nothing and less than the spot (24000).
    assert (
        implied_volatility(b.MODEL, OptionRight.CALL, price, 24000.0, 24500.0, 0.0877, 0.065)
        is None
    )


def test_kind_is_preserved_through_valuation():
    v = value(b.position(b.ALPHA_NSE, 100, kind=PositionKind.PLEDGED_COLLATERAL))
    assert v.position.kind is PositionKind.PLEDGED_COLLATERAL
    assert v.notional == Decimal("150000.00")  # pledged shares keep full exposure

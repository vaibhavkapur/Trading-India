"""Compatibility test for the pricing code reused from Trading-Risk.

The engine imports ``stress_testing_platform.pricing.value_european_option``
at a pinned commit. These tests pin the behaviour the engine depends on, so
bumping that commit to something incompatible fails here first.
"""

from __future__ import annotations

import math

import pytest

from cross_broker_risk.adapters.option_model import SharedBsmOptionModel
from cross_broker_risk.domain.models import OptionRight
from tests.support import reference

MODEL = SharedBsmOptionModel()
CALL, PUT = OptionRight.CALL, OptionRight.PUT

CASES = [
    (24000.0, 24500.0, 0.08772831, 0.065, 0.126751),
    (24000.0, 23500.0, 0.08772831, 0.065, 0.138340),
    (100.0, 100.0, 1.0, 0.05, 0.20),
    (21600.0, 24500.0, 0.08772831, 0.065, 0.176751),
    (1500.0, 1400.0, 0.25, 0.0, 0.35),
]


def test_textbook_value():
    price, delta = MODEL.value(CALL, 100.0, 100.0, 1.0, 0.05, 0.20)
    assert price == pytest.approx(10.450583572185565, abs=1e-9)
    assert delta == pytest.approx(0.6368306511756191, abs=1e-9)


@pytest.mark.parametrize("spot, strike, t, rate, sigma", CASES)
def test_agrees_with_the_independent_reference(spot, strike, t, rate, sigma):
    for right in (CALL, PUT):
        price, delta = MODEL.value(right, spot, strike, t, rate, sigma)
        ref_price, ref_delta = reference.bs_price_delta(right.value, spot, strike, t, rate, sigma)
        assert price == pytest.approx(ref_price, rel=1e-10, abs=1e-9)
        assert delta == pytest.approx(ref_delta, abs=1e-10)


@pytest.mark.parametrize("spot, strike, t, rate, sigma", CASES)
def test_put_call_parity_with_zero_dividend_yield(spot, strike, t, rate, sigma):
    call, call_delta = MODEL.value(CALL, spot, strike, t, rate, sigma)
    put, put_delta = MODEL.value(PUT, spot, strike, t, rate, sigma)
    assert call - put == pytest.approx(spot - strike * math.exp(-rate * t), abs=1e-8)
    assert call_delta - put_delta == pytest.approx(1.0, abs=1e-12)


@pytest.mark.parametrize("spot, strike, t, rate, sigma", CASES)
def test_delta_bounds_and_price_monotonic_in_volatility(spot, strike, t, rate, sigma):
    _, call_delta = MODEL.value(CALL, spot, strike, t, rate, sigma)
    _, put_delta = MODEL.value(PUT, spot, strike, t, rate, sigma)
    assert 0.0 <= call_delta <= 1.0 and -1.0 <= put_delta <= 0.0
    lower, _ = MODEL.value(CALL, spot, strike, t, rate, sigma)
    higher, _ = MODEL.value(CALL, spot, strike, t, rate, sigma + 0.05)
    assert higher > lower  # the implied-volatility bisection relies on this


@pytest.mark.parametrize(
    "spot, strike, t, sigma",
    [
        (0.0, 100.0, 1.0, 0.2),
        (100.0, 0.0, 1.0, 0.2),
        (100.0, 100.0, 0.0, 0.2),
        (100.0, 100.0, 1.0, 0.0),
        (-1.0, 100.0, 1.0, 0.2),
    ],
)
def test_non_positive_inputs_are_refused_by_the_adapter(spot, strike, t, sigma):
    with pytest.raises(ValueError):
        MODEL.value(CALL, spot, strike, t, 0.05, sigma)


def test_model_identifies_itself_for_the_report():
    assert "black-scholes-merton" in MODEL.model_id
    assert "stress-testing-platform" in MODEL.model_id

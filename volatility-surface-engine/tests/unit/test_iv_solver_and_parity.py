"""Unit tests for M2 bounded Black-76 IV solver and pricing consistency checks."""

from __future__ import annotations

import math
from decimal import Decimal

import pytest

from india_vol_surface.domain.contracts import OptionRight
from india_vol_surface.domain.iv_solver import (
    IVSolverSettings,
    price_option_black76,
    solve_single_iv,
)
from india_vol_surface.errors import ErrorCode, InvalidPriceError


@pytest.mark.parametrize("right", [OptionRight.CE, OptionRight.PE])
@pytest.mark.parametrize("strike", [Decimal("23500.00"), Decimal("24500.00"), Decimal("25500.00")])
@pytest.mark.parametrize("true_vol", [0.11, 0.18, 0.35])
def test_black76_iv_roundtrip_accuracy(
    right: OptionRight, strike: Decimal, true_vol: float
) -> None:
    fwd = Decimal("24600.00")
    t_y = 30.0 / 365.0
    df = math.exp(-0.065 * t_y)
    px = price_option_black76(float(fwd), float(strike), t_y, true_vol, df, right)
    solved_iv, vega, reprice_err = solve_single_iv(
        price=Decimal(f"{px:.8f}"),
        forward=fwd,
        strike=strike,
        time_to_expiry=t_y,
        discount_factor=df,
        right=right,
    )
    assert abs(solved_iv - true_vol) < 1e-8
    assert vega > 0.0
    assert reprice_err < 1e-7


def test_price_below_intrinsic_rejected() -> None:
    t_y = 30.0 / 365.0
    df = math.exp(-0.065 * t_y)
    with pytest.raises(InvalidPriceError) as exc_info:
        solve_single_iv(
            price=Decimal("100.00"),
            forward=Decimal("24600.00"),
            strike=Decimal("23600.00"),
            time_to_expiry=t_y,
            discount_factor=df,
            right=OptionRight.CE,
        )
    assert exc_info.value.code == ErrorCode.INVALID_PRICE


def test_price_above_upper_bound_rejected() -> None:
    t_y = 30.0 / 365.0
    df = math.exp(-0.065 * t_y)
    with pytest.raises(InvalidPriceError):
        solve_single_iv(
            price=Decimal("25000.00"),
            forward=Decimal("24600.00"),
            strike=Decimal("24500.00"),
            time_to_expiry=t_y,
            discount_factor=df,
            right=OptionRight.CE,
        )


def test_near_zero_vega_rejected() -> None:
    t_y = 5.0 / 365.0
    df = math.exp(-0.065 * t_y)
    # Very deep OTM call with tiny vol -> near-zero vega
    px = price_option_black76(24500.0, 29000.0, t_y, 0.15, df, OptionRight.CE)
    if px > 0.0:
        with pytest.raises(InvalidPriceError):
            solve_single_iv(
                price=Decimal(f"{px:.10f}"),
                forward=Decimal("24500.00"),
                strike=Decimal("29000.00"),
                time_to_expiry=t_y,
                discount_factor=df,
                right=OptionRight.CE,
                settings=IVSolverSettings(min_vega=1.0),
            )

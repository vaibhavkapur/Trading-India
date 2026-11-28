"""M2: Bounded Black-76 IV solver and pricing consistency checks.

Reuses the pinned MIT-licensed `volatility_surface_engine.black76` core solver
and adds Indian option pricing consistency checks (reprice accuracy, bid/ask IV
monotonicity, vega floor, and put-call parity residual diagnostics).
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, List, Mapping, Optional, Tuple

from volatility_surface_engine.black76 import (
    black76_price,
    black76_price_bounds,
    black76_vega,
    implied_volatility_black76,
)
from volatility_surface_engine.models import InputBoundsError

from india_vol_surface.domain.contracts import (
    ArbitrageDiagnostic,
    ArbitrageKind,
    IVPoint,
    OptionQuoteRecord,
    OptionRight,
    QuoteRejectionRecord,
    SurfaceInput,
)
from india_vol_surface.errors import ErrorCode, InvalidPriceError


@dataclass(frozen=True)
class IVSolverSettings:
    """Bounds and consistency tolerances for Black-76 IV inversion."""

    vol_lower: float = 1e-4
    vol_upper: float = 4.0
    tol: float = 1e-10
    max_iter: int = 100
    min_vega: float = 1e-4
    intrinsic_tolerance_inr: float = 1e-6
    reprice_tolerance_inr: float = 1e-4
    spread_weight_floor: float = 1e-4
    parity_tolerance_inr: float = 5.0


def price_option_black76(
    forward: float,
    strike: float,
    time_to_expiry: float,
    vol: float,
    discount_factor: float,
    right: OptionRight,
) -> float:
    """Price a European CE/PE option under Black-76 via the pinned core engine."""
    return float(
        black76_price(
            forward=forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            vol=vol,
            discount_factor=discount_factor,
            option_type=right.black76_type,
        )
    )


def solve_single_iv(
    *,
    price: Decimal,
    forward: Decimal,
    strike: Decimal,
    time_to_expiry: float,
    discount_factor: float,
    right: OptionRight,
    settings: Optional[IVSolverSettings] = None,
) -> Tuple[float, float, float]:
    """Invert a single option price to (implied_vol, vega, reprice_error_inr).

    Raises InvalidPriceError whenever price violates strict no-arbitrage bounds,
    solver bounds, or vega floor.
    """
    cfg = settings or IVSolverSettings()
    p_f = float(price)
    f_f = float(forward)
    k_f = float(strike)
    opt = right.black76_type

    if not math.isfinite(p_f) or p_f <= 0.0:
        raise InvalidPriceError(
            f"Option price must be finite and strictly positive, got {price}.",
            details={"price": str(price), "strike": str(strike), "right": right.value},
        )

    lower_b, upper_b = black76_price_bounds(f_f, k_f, discount_factor, opt)
    if p_f <= lower_b + cfg.intrinsic_tolerance_inr or p_f >= upper_b - cfg.intrinsic_tolerance_inr:
        raise InvalidPriceError(
            f"Option price {p_f:.4f} INR violates strict no-arbitrage bounds "
            f"({lower_b:.4f}, {upper_b:.4f}) for {right.value} K={strike}, F={forward}.",
            details={
                "price": p_f,
                "lower_bound": lower_b,
                "upper_bound": upper_b,
                "strike": str(strike),
                "forward": str(forward),
                "right": right.value,
            },
        )

    try:
        iv = float(
            implied_volatility_black76(
                price=p_f,
                forward=f_f,
                strike=k_f,
                time_to_expiry=time_to_expiry,
                discount_factor=discount_factor,
                option_type=opt,
                vol_lower=cfg.vol_lower,
                vol_upper=cfg.vol_upper,
                tol=cfg.tol,
                max_iter=cfg.max_iter,
                min_vega=cfg.min_vega,
            )
        )
    except InputBoundsError as exc:
        raise InvalidPriceError(exc.message, details=exc.details) from exc

    vega = float(black76_vega(f_f, k_f, time_to_expiry, iv, discount_factor))
    repriced = float(black76_price(f_f, k_f, time_to_expiry, iv, discount_factor, opt))
    reprice_err = abs(repriced - p_f)
    if reprice_err > cfg.reprice_tolerance_inr:
        raise InvalidPriceError(
            f"Reprice consistency check failed: |{repriced:.6f} - {p_f:.6f}| = {reprice_err:.6f} "
            f"> {cfg.reprice_tolerance_inr}.",
            details={"repriced": repriced, "price": p_f, "reprice_error_inr": reprice_err},
        )
    return iv, vega, reprice_err


def solve_chain_ivs(
    surface_inputs: Mapping[date, SurfaceInput],
    eligible_quotes_by_expiry: Mapping[date, List[OptionQuoteRecord]],
    settings: Optional[IVSolverSettings] = None,
) -> Tuple[Dict[date, List[IVPoint]], List[QuoteRejectionRecord], Dict[str, int]]:
    """Invert all eligible option quotes to IVPoints with explicit rejections for invalid prices."""
    cfg = settings or IVSolverSettings()
    iv_by_expiry: Dict[date, List[IVPoint]] = {}
    rejections: List[QuoteRejectionRecord] = []
    rejection_counts: Dict[str, int] = defaultdict(int)

    for exp_date in sorted(surface_inputs):
        s_in = surface_inputs[exp_date]
        quotes = eligible_quotes_by_expiry.get(exp_date, [])
        points: List[IVPoint] = []
        f_f = float(s_in.forward)
        t_y = s_in.time_to_expiry_years
        df = s_in.discount_factor

        for q in quotes:
            mid = q.mid
            assert mid is not None and q.bid is not None and q.ask is not None
            try:
                mid_iv, vega, reprice_err = solve_single_iv(
                    price=mid,
                    forward=s_in.forward,
                    strike=q.strike,
                    time_to_expiry=t_y,
                    discount_factor=df,
                    right=q.right,
                    settings=cfg,
                )
            except InvalidPriceError as exc:
                reason = "intrinsic_or_solver_bound_violation"
                if "vega" in exc.message.lower():
                    reason = "low_vega"
                rejections.append(
                    QuoteRejectionRecord(
                        quote_id=q.quote_id,
                        instrument_id=q.instrument_id,
                        expiry_date=q.expiry_date,
                        strike=q.strike,
                        right=q.right,
                        error_code=ErrorCode.INVALID_PRICE.value,
                        reason=reason,
                        detail=exc.message,
                    )
                )
                rejection_counts[reason] += 1
                continue

            # Solve optional bid_iv and ask_iv for spread-based weighting & uncertainty
            bid_iv: Optional[float] = None
            ask_iv: Optional[float] = None
            try:
                bid_iv, _, _ = solve_single_iv(
                    price=q.bid,
                    forward=s_in.forward,
                    strike=q.strike,
                    time_to_expiry=t_y,
                    discount_factor=df,
                    right=q.right,
                    settings=IVSolverSettings(
                        vol_lower=cfg.vol_lower,
                        vol_upper=cfg.vol_upper,
                        tol=cfg.tol,
                        max_iter=cfg.max_iter,
                        min_vega=0.0,
                        intrinsic_tolerance_inr=cfg.intrinsic_tolerance_inr,
                        reprice_tolerance_inr=cfg.reprice_tolerance_inr,
                    ),
                )
            except InvalidPriceError:
                bid_iv = None

            try:
                ask_iv, _, _ = solve_single_iv(
                    price=q.ask,
                    forward=s_in.forward,
                    strike=q.strike,
                    time_to_expiry=t_y,
                    discount_factor=df,
                    right=q.right,
                    settings=IVSolverSettings(
                        vol_lower=cfg.vol_lower,
                        vol_upper=cfg.vol_upper,
                        tol=cfg.tol,
                        max_iter=cfg.max_iter,
                        min_vega=0.0,
                        intrinsic_tolerance_inr=cfg.intrinsic_tolerance_inr,
                        reprice_tolerance_inr=cfg.reprice_tolerance_inr,
                    ),
                )
            except InvalidPriceError:
                ask_iv = None

            if bid_iv is not None and ask_iv is not None and ask_iv >= bid_iv:
                iv_spread = ask_iv - bid_iv
            else:
                # First-order vega approximation of IV spread when one side hits intrinsic bound
                iv_spread = float(q.ask - q.bid) / max(vega, 1e-6)

            eff_spread = max(iv_spread, cfg.spread_weight_floor)
            weight = 1.0 / (eff_spread * eff_spread)
            log_m = math.log(float(q.strike) / f_f)
            is_otm = (q.right == OptionRight.PE and float(q.strike) < f_f) or (
                q.right == OptionRight.CE and float(q.strike) >= f_f
            )

            points.append(
                IVPoint(
                    quote_id=q.quote_id,
                    instrument_id=q.instrument_id,
                    expiry_date=q.expiry_date,
                    time_to_expiry_years=t_y,
                    strike=q.strike,
                    right=q.right,
                    forward=s_in.forward,
                    log_moneyness=log_m,
                    bid=q.bid,
                    ask=q.ask,
                    mid=mid,
                    bid_iv=bid_iv,
                    ask_iv=ask_iv,
                    implied_vol=mid_iv,
                    total_variance=mid_iv * mid_iv * t_y,
                    iv_spread=iv_spread,
                    vega=vega,
                    weight=weight,
                    reprice_error_inr=reprice_err,
                    is_otm_preferred=is_otm,
                    observation_time=q.observation_time,
                    ingestion_time=q.ingestion_time,
                    source=q.source,
                )
            )

        points.sort(key=lambda pt: (float(pt.strike), pt.right.value))
        iv_by_expiry[exp_date] = points

    return iv_by_expiry, rejections, dict(rejection_counts)


def check_put_call_parity_consistency(
    surface_inputs: Mapping[date, SurfaceInput],
    raw_quotes: List[OptionQuoteRecord],
    parity_tolerance_inr: float = 5.0,
) -> List[ArbitrageDiagnostic]:
    """Check put-call parity residuals (C - P) - DF * (F - K) across matched CE/PE quotes."""
    diagnostics: List[ArbitrageDiagnostic] = []
    by_exp_strike: Dict[Tuple[date, Decimal], Dict[OptionRight, OptionQuoteRecord]] = defaultdict(
        dict
    )
    for q in raw_quotes:
        if q.expiry_date not in surface_inputs or q.bid is None or q.ask is None or q.bid > q.ask:
            continue
        by_exp_strike[(q.expiry_date, q.strike)][q.right] = q

    for (exp_date, strike), pair in sorted(by_exp_strike.items()):
        if OptionRight.CE not in pair or OptionRight.PE not in pair:
            continue
        ce_q = pair[OptionRight.CE]
        pe_q = pair[OptionRight.PE]
        assert ce_q.mid is not None and pe_q.mid is not None
        assert ce_q.bid is not None and ce_q.ask is not None
        assert pe_q.bid is not None and pe_q.ask is not None
        s_in = surface_inputs[exp_date]
        f_f = float(s_in.forward)
        k_f = float(strike)
        expected_diff = s_in.discount_factor * (f_f - k_f)
        observed_diff = float(ce_q.mid - pe_q.mid)
        residual = observed_diff - expected_diff
        half_spread_band = 0.5 * float((ce_q.ask - ce_q.bid) + (pe_q.ask - pe_q.bid))
        threshold = max(parity_tolerance_inr, half_spread_band)
        if abs(residual) > threshold:
            diag_id = hashlib.sha256(f"pcp:{exp_date.isoformat()}:{strike}".encode()).hexdigest()[
                :12
            ]
            diagnostics.append(
                ArbitrageDiagnostic(
                    diagnostic_id=f"arb-{diag_id}",
                    stage="market_quotes",
                    kind=ArbitrageKind.PUT_CALL_PARITY,
                    severity="warning",
                    expiry_date=exp_date,
                    time_to_expiry_years=s_in.time_to_expiry_years,
                    strike=strike,
                    log_moneyness=math.log(k_f / f_f),
                    magnitude=residual,
                    threshold=threshold,
                    detail=(
                        f"Put-call parity residual {residual:+.2f} INR exceeds tolerance "
                        f"+/-{threshold:.2f} INR at {exp_date.isoformat()} K={strike}."
                    ),
                )
            )
    return diagnostics

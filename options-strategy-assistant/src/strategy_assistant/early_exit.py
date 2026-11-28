"""Mark and hypothetical close using one synthetic price level per side."""

from collections import Counter
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from .contracts import Code, ExitResult, HypotheticalFill, Problem, expires_at
from .pricing import european


def project_exit(assumptions, legs, snapshot, as_of, debit, fees):
    at = as_of + timedelta(minutes=assumptions.minutes_forward)
    remaining = (expires_at(legs[0].expiry) - at).total_seconds()
    if remaining <= 0:
        raise Problem(Code.INVALID, "Early exit must precede the common expiry cutoff.")
    positions = Counter()
    for leg in legs:
        positions[leg.instrument_id] += leg.signed_units
    contracts = {c.instrument_id: c for c in snapshot.contracts}
    fills = []
    for instrument, units in positions.items():
        if units == 0:
            continue
        contract = contracts[instrument]
        mid = close = filled = left = None
        if contract.iv_bps is not None:
            model = european(
                assumptions.spot_paise / 100,
                contract.strike_paise / 100,
                remaining / (365 * 86400),
                snapshot.annual_rate_bps / 10000,
                contract.iv_bps / 10000,
                contract.right,
            )
            mid = int(
                (Decimal(str(model.price_inr)) * 100).to_integral_value(rounding=ROUND_HALF_UP)
            )
            if contract.liquidity is not None:
                half = contract.liquidity.half_spread_paise
                close = max(0, mid - half) if units > 0 else mid + half
                filled = min(
                    abs(units), contract.liquidity.depth_lots_per_side * contract.lot_units
                )
                left = abs(units) - filled
        fills.append(
            HypotheticalFill(
                instrument_id=instrument,
                net_position_units=units,
                mark_paise_per_unit=mid,
                closing_price_paise_per_unit=close,
                filled_units=filled,
                remaining_units=left,
            )
        )
    mark_pnl = full_close_pnl = None
    if all(f.mark_paise_per_unit is not None for f in fills):
        mark_pnl = sum(f.net_position_units * f.mark_paise_per_unit for f in fills) - debit - fees
    if all(f.remaining_units == 0 for f in fills):
        full_close_pnl = (
            sum(f.net_position_units * f.closing_price_paise_per_unit for f in fills) - debit - fees
        )
    return ExitResult(
        at=at,
        spot_paise=assumptions.spot_paise,
        mark_pnl_paise=mark_pnl,
        full_close_pnl_paise=full_close_pnl,
        fills=tuple(fills),
    )

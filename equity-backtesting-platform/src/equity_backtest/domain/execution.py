"""Rules that turn a bar into a fill price and a fillable quantity.

A daily bar says where the price opened, how far it ranged, where it closed and how many
shares traded. It does not say when anything happened inside the session. The rules
below are therefore pessimistic wherever the bar cannot tell:

* an order is only ever matched against a session later than the one it was decided in;
* the reference price is a single stated point of the bar (open, close, or the average of
  open, high, low and close as a stand-in for a session average price);
* slippage moves the price against the trader and the result is rounded onto the tick
  grid, also against the trader;
* at most a stated share of the session's volume can be taken, and a session with no
  volume fills nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction

from .contracts import Bar, FillPolicy, Side
from .money import div_half_even, round_to_tick

BOOKED_AT_OPEN = frozenset({FillPolicy.NEXT_OPEN})


def reference_price(bar: Bar, policy: FillPolicy) -> int:
    """The bar price an order is measured against, before slippage."""
    if policy is FillPolicy.NEXT_OPEN:
        return bar.open_e4
    if policy is FillPolicy.NEXT_CLOSE:
        return bar.close_e4
    return div_half_even(bar.open_e4 + bar.high_e4 + bar.low_e4 + bar.close_e4, 4)


def slipped_price(reference_e4: int, side: Side, slippage: Fraction, tick_e4: int) -> int:
    """Move ``reference_e4`` against the trader by ``slippage`` and snap it to the tick."""
    move = Fraction(reference_e4) * slippage
    if side is Side.BUY:
        exact = Fraction(reference_e4) + move
        return round_to_tick_fraction(exact, tick_e4, up=True)
    exact = Fraction(reference_e4) - move
    return round_to_tick_fraction(exact, tick_e4, up=False)


def round_to_tick_fraction(price: Fraction, tick_e4: int, *, up: bool) -> int:
    whole = price.numerator // price.denominator
    if up and price != whole:
        whole += 1
    return round_to_tick(whole, tick_e4, up=up)


def volume_budget(volume: int, participation: Fraction | None) -> int | None:
    """Shares that may be taken from a session. None means no cap was configured."""
    if participation is None:
        return None
    allowed = participation * volume
    return allowed.numerator // allowed.denominator


def affordable_qty(
    cash_e4: int,
    price_e4: int,
    wanted: int,
    lot_size: int,
    charges_for: Callable[[int], int],
) -> int:
    """The largest lot-multiple quantity up to ``wanted`` that cash can pay for.

    ``charges_for(notional)`` returns the charges on a purchase of that value. Charges
    never fall as the purchase grows, so cost is monotonic and a binary search is exact.
    """

    def cost(lots: int) -> int:
        notional = lots * lot_size * price_e4
        return notional + charges_for(notional)

    high = min(wanted, cash_e4 // price_e4) // lot_size
    if high <= 0:
        return 0
    if cost(high) <= cash_e4:
        return high * lot_size
    low = 0
    while high - low > 1:
        middle = (low + high) // 2
        if cost(middle) <= cash_e4:
            low = middle
        else:
            high = middle
    return low * lot_size

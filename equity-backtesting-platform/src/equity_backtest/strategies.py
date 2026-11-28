"""Two small strategies used by the demo, the tests and walk-forward evaluation.

They exist to exercise the platform, not to make money. Run on synthetic prices, their
results say nothing about any real market.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from .errors import BacktestError, ErrorCode
from .strategy import DecisionContext, Strategy, Targets

_WEIGHT_QUANTUM = Decimal("0.000001")


def _config_error(message: str, **details: Any) -> BacktestError:
    return BacktestError(ErrorCode.CONFIG_INVALID, message, **details)


def _fraction_param(value: Any, name: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise _config_error(f'{name} must be a decimal string such as "0.95"', value=repr(value))
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise _config_error(f"{name} is not a number", value=repr(value)) from exc
    if not number.is_finite() or not 0 < number <= 1:
        raise _config_error(f"{name} must be in (0, 1]", value=str(value))
    return number


def _int_param(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _config_error(f"{name} must be an integer >= {minimum}", value=repr(value))
    return value


def _equal_weight(invest_fraction: Decimal, slots: int) -> Decimal:
    """One slot's share of the invested fraction, rounded down so the total never exceeds it."""
    return (invest_fraction / slots).quantize(_WEIGHT_QUANTUM, rounding=ROUND_DOWN)


class EqualWeightHold(Strategy):
    """Buy every tradable instrument in equal weight, then hold.

    With ``rebalance_every`` above zero the weights are reset every that many sessions.
    """

    strategy_id = "equal_weight_hold"

    def __init__(self, invest_fraction: Any = "0.98", rebalance_every: int = 0) -> None:
        self._invest = _fraction_param(invest_fraction, "invest_fraction")
        self._every = _int_param(rebalance_every, "rebalance_every", 0)
        super().__init__(invest_fraction=str(self._invest), rebalance_every=self._every)
        self._last_allocation: int | None = None

    def on_decision(self, ctx: DecisionContext) -> Targets:
        if self._last_allocation is not None and (
            self._every == 0 or ctx.decision_number - self._last_allocation < self._every
        ):
            return None
        names = [iid for iid in ctx.tradable() if ctx.history(iid, 1)]
        if not names:
            return None
        self._last_allocation = ctx.decision_number
        weight = _equal_weight(self._invest, len(names))
        return {iid: weight for iid in names}


class MomentumRotation(Strategy):
    """Hold the ``top_n`` instruments with the best price change over ``lookback`` sessions.

    Only instruments whose price rose over the lookback are held; the rest of the
    portfolio stays in cash. Ties are broken by instrument ID, so the ranking is
    deterministic.
    """

    strategy_id = "momentum_rotation"

    def __init__(
        self,
        lookback: int = 60,
        top_n: int = 3,
        rebalance_every: int = 21,
        invest_fraction: Any = "0.95",
    ) -> None:
        self._lookback = _int_param(lookback, "lookback", 1)
        self._top_n = _int_param(top_n, "top_n", 1)
        self._every = _int_param(rebalance_every, "rebalance_every", 1)
        self._invest = _fraction_param(invest_fraction, "invest_fraction")
        super().__init__(
            lookback=self._lookback,
            top_n=self._top_n,
            rebalance_every=self._every,
            invest_fraction=str(self._invest),
        )

    def on_decision(self, ctx: DecisionContext) -> Targets:
        if ctx.decision_number % self._every:
            return None
        ranked = []
        for iid in ctx.tradable():
            bars = ctx.history(iid, self._lookback + 1)
            if len(bars) <= self._lookback:
                continue
            change = Fraction(bars[-1].close_e4, bars[0].close_e4)
            if change > 1:
                ranked.append((-change, iid))
        ranked.sort()
        weight = _equal_weight(self._invest, self._top_n)
        return {iid: weight for _, iid in ranked[: self._top_n]}


REGISTRY: Mapping[str, type] = {
    EqualWeightHold.strategy_id: EqualWeightHold,
    MomentumRotation.strategy_id: MomentumRotation,
}


def build_strategy(name: str, params: Mapping[str, Any] | None = None) -> Strategy:
    """A fresh strategy instance by registered name."""
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise _config_error(
            f"unknown strategy {name!r}", name=name, registered=sorted(REGISTRY)
        ) from None
    try:
        return cls(**dict(params or {}))
    except TypeError as exc:
        raise _config_error(
            f"strategy {name!r} does not accept these parameters: {exc}",
            name=name,
            params=dict(params or {}),
        ) from exc

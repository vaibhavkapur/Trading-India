"""The strategy interface.

A strategy is asked once per session, shortly after the close, what it wants to hold. It
answers with targets, and the simulator turns the difference from the current holdings
into orders that can fill no earlier than the next session.

The context is the strategy's only window on the world. It exposes what was published by
``now`` and nothing else; there is no route from it to the dataset.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional, Union

from .domain.pit import PointInTimeView, PriceBar


@dataclass(frozen=True)
class Target:
    """A desired holding: a fraction of equity, or a number of shares. Exactly one."""

    weight: Decimal | None = None
    qty: int | None = None


TargetLike = Union[Target, Decimal, str, int]
Targets = Optional[Mapping[str, TargetLike]]


class DecisionContext:
    """What a strategy may know when it decides."""

    def __init__(
        self,
        *,
        now: datetime,
        session_date: date,
        decision_number: int,
        view: PointInTimeView,
        tradable: tuple[str, ...],
        symbols: Mapping[str, str],
        positions: Mapping[str, int],
        cash_e4: int,
        equity_e4: int,
        rng: random.Random,
        sessions_since: Callable[[date], int],
    ) -> None:
        self.now = now
        self.session_date = session_date
        self.decision_number = decision_number
        self.cash_e4 = cash_e4
        self.equity_e4 = equity_e4
        self.rng = rng
        self._view = view
        self._tradable = tradable
        self._symbols = symbols
        self._positions = positions
        self._sessions_since = sessions_since

    def tradable(self) -> tuple[str, ...]:
        """Instruments listed on this session, in ID order."""
        return self._tradable

    def symbol(self, instrument_id: str) -> str:
        return self._symbols[instrument_id]

    def position(self, instrument_id: str) -> int:
        return self._positions.get(instrument_id, 0)

    def positions(self) -> dict[str, int]:
        return dict(self._positions)

    def history(
        self, instrument_id: str, n: int | None = None, adjusted: bool = True
    ) -> tuple[PriceBar, ...]:
        """Visible bars, oldest first, restated for splits unless ``adjusted`` is False."""
        return self._view.history(instrument_id, n, adjusted=adjusted)

    def data_age_sessions(self, instrument_id: str) -> int | None:
        """Sessions between the newest visible bar and this session; None with no bars."""
        latest = self._view.latest_session(instrument_id)
        return None if latest is None else self._sessions_since(latest)


class Strategy:
    """Base class. Override ``on_decision``.

    ``params`` should hold every setting that changes behaviour: it is recorded in the
    run manifest and takes part in the run's identity.
    """

    strategy_id = "strategy"

    def __init__(self, **params: Any) -> None:
        self.params: dict[str, Any] = dict(params)

    def on_decision(self, ctx: DecisionContext) -> Targets:
        """Return the full target portfolio, or None to leave everything as it is.

        An instrument left out of a returned mapping has a target of zero.
        """
        raise NotImplementedError

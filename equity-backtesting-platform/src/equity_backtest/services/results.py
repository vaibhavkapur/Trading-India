"""What a run produces, and how it is hashed.

``result_hash`` covers every table a run writes: signals, orders, fills, the ledger, the
equity curve, rejections, corporate actions and delistings. Wall-clock measurements are
kept apart in ``runtime`` and never enter a hash, so two runs of the same inputs produce
the same hashes on any machine.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..domain.contracts import BacktestRun, Fill, OrderStatus, Signal, SimOrder
from ..domain.dataset import sha256_of
from ..domain.ledger import LedgerEntry, Snapshot
from ..domain.timeutil import fmt_ts
from .config import BacktestConfig

TABLES = (
    "signals",
    "orders",
    "fills",
    "ledger",
    "equity",
    "rejections",
    "corporate_actions",
    "delistings",
)


@dataclass
class OrderState:
    """An order plus what has happened to it so far."""

    order: SimOrder
    seq: int
    filled_qty: int = 0
    status: OrderStatus = OrderStatus.WORKING
    reason: str | None = None
    closed_session: date | None = None

    @property
    def remaining(self) -> int:
        return self.order.qty - self.filled_qty

    @property
    def is_open(self) -> bool:
        return self.status in (OrderStatus.WORKING, OrderStatus.PARTIALLY_FILLED)

    def to_row(self) -> dict[str, Any]:
        order = self.order
        return {
            "order_id": order.order_id,
            "signal_id": order.signal_id,
            "instrument_id": order.instrument_id,
            "side": order.side.value,
            "qty": order.qty,
            "filled_qty": self.filled_qty,
            "status": self.status.value,
            "reason": self.reason,
            "order_type": order.order_type.value,
            "fill_policy": order.fill_policy.value,
            "decided_at": fmt_ts(order.decided_at),
            "decided_session": order.decided_session.isoformat(),
            "eligible_session": order.eligible_session.isoformat(),
            "expires_session": order.expires_session.isoformat(),
            "closed_session": self.closed_session.isoformat() if self.closed_session else None,
            "decision_price_e4": order.decision_price_e4,
        }


@dataclass(frozen=True)
class BacktestResult:
    run: BacktestRun
    config: BacktestConfig
    sessions: tuple[date, ...]
    signals: tuple[Signal, ...]
    orders: tuple[OrderState, ...]
    fills: tuple[Fill, ...]
    ledger: tuple[LedgerEntry, ...]
    snapshots: tuple[Snapshot, ...]
    rejections: tuple[Mapping[str, Any], ...]
    corporate_actions: tuple[Mapping[str, Any], ...]
    delistings: tuple[Mapping[str, Any], ...]
    final_positions: Mapping[str, int]
    metrics: Mapping[str, Any]
    benchmark: Mapping[str, Any]
    diagnostics: Mapping[str, Any]
    reconciliation: Mapping[str, Any]
    result_hash: str
    runtime: Mapping[str, Any]

    @property
    def run_id(self) -> str:
        return self.run.run_id

    @property
    def manifest(self) -> Mapping[str, Any]:
        return self.run.manifest

    def tables(self) -> dict[str, list[dict[str, Any]]]:
        return build_tables(
            self.signals,
            self.orders,
            self.fills,
            self.ledger,
            self.snapshots,
            self.rejections,
            self.corporate_actions,
            self.delistings,
        )


def build_tables(
    signals: tuple[Signal, ...],
    orders: tuple[OrderState, ...],
    fills: tuple[Fill, ...],
    ledger: tuple[LedgerEntry, ...],
    snapshots: tuple[Snapshot, ...],
    rejections: tuple[Mapping[str, Any], ...],
    corporate_actions: tuple[Mapping[str, Any], ...],
    delistings: tuple[Mapping[str, Any], ...],
) -> dict[str, list[dict[str, Any]]]:
    return {
        "signals": [signal.to_row() for signal in signals],
        "orders": [state.to_row() for state in orders],
        "fills": [fill.to_row() for fill in fills],
        "ledger": [entry.to_row() for entry in ledger],
        "equity": [snapshot.to_row() for snapshot in snapshots],
        "rejections": [dict(row) for row in rejections],
        "corporate_actions": [dict(row) for row in corporate_actions],
        "delistings": [dict(row) for row in delistings],
    }


def hash_tables(tables: Mapping[str, list[dict[str, Any]]]) -> str:
    return sha256_of({name: tables[name] for name in TABLES})

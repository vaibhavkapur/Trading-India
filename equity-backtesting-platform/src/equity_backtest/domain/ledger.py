"""Cash, positions and a mark-to-market ledger.

Every change to cash, receivables or share counts is one ledger entry, and the balances
are nothing more than the sum of the entries. ``reconcile`` re-derives them from the
ledger and from the fills, and refuses a run in which the three disagree.

Equity is cash, plus dividends declared but not yet paid, plus positions at their marks,
plus delisted holdings whose final value is not known (carried at their last mark and
reported separately, because that figure is an assumption rather than a fact).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

from ..errors import BacktestError, ErrorCode, require
from .contracts import Fill, Side
from .money import div_half_even
from .timeutil import fmt_ts


class LedgerKind(str, Enum):
    DEPOSIT = "DEPOSIT"
    BUY = "BUY"
    SELL = "SELL"
    CHARGES = "CHARGES"
    SPLIT = "SPLIT"
    CASH_IN_LIEU = "CASH_IN_LIEU"
    DIVIDEND_ACCRUAL = "DIVIDEND_ACCRUAL"
    DIVIDEND_PAYMENT = "DIVIDEND_PAYMENT"
    DELISTING_PROCEEDS = "DELISTING_PROCEEDS"
    DELISTING_WRITE_OFF = "DELISTING_WRITE_OFF"
    DELISTING_FROZEN = "DELISTING_FROZEN"


@dataclass(frozen=True)
class LedgerEntry:
    seq: int
    ts: datetime
    session_date: date
    kind: LedgerKind
    instrument_id: str | None
    qty_delta: int
    cash_delta_e4: int
    receivable_delta_e4: int
    ref: str
    note: str = ""

    def to_row(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": fmt_ts(self.ts),
            "session_date": self.session_date.isoformat(),
            "kind": self.kind.value,
            "instrument_id": self.instrument_id,
            "qty_delta": self.qty_delta,
            "cash_delta_e4": self.cash_delta_e4,
            "receivable_delta_e4": self.receivable_delta_e4,
            "ref": self.ref,
            "note": self.note,
        }


@dataclass
class Position:
    qty: int = 0
    cost_basis_e4: int = 0


@dataclass(frozen=True)
class FrozenHolding:
    """A delisted position whose final value is unknown, carried at its last mark."""

    instrument_id: str
    qty: int
    mark_e4: int
    cost_basis_e4: int
    action_id: str

    @property
    def value_e4(self) -> int:
        return self.qty * self.mark_e4


@dataclass(frozen=True)
class Snapshot:
    """End-of-session balances."""

    session_date: date
    ts: datetime
    cash_e4: int
    receivable_e4: int
    positions_value_e4: int
    frozen_value_e4: int
    stale_marks: int

    @property
    def equity_e4(self) -> int:
        return self.cash_e4 + self.receivable_e4 + self.positions_value_e4 + self.frozen_value_e4

    def to_row(self) -> dict[str, Any]:
        return {
            "session_date": self.session_date.isoformat(),
            "ts": fmt_ts(self.ts),
            "cash_e4": self.cash_e4,
            "receivable_e4": self.receivable_e4,
            "positions_value_e4": self.positions_value_e4,
            "frozen_value_e4": self.frozen_value_e4,
            "equity_e4": self.equity_e4,
            "stale_marks": self.stale_marks,
        }


@dataclass(frozen=True)
class _PendingDividend:
    pay_date: date
    amount_e4: int
    instrument_id: str
    action_id: str


class Portfolio:
    """One long-only cash account in INR."""

    def __init__(self, initial_cash_e4: int, ts: datetime, session_date: date) -> None:
        require(initial_cash_e4 > 0, "initial cash must be positive")
        self.initial_cash_e4 = initial_cash_e4
        self.cash_e4 = 0
        self.receivable_e4 = 0
        self.positions: dict[str, Position] = {}
        self.marks: dict[str, int] = {}
        self.frozen: list[FrozenHolding] = []
        self.realized_pnl_e4 = 0
        self.charges_e4 = 0
        self.dividends_e4 = 0
        self.entries: list[LedgerEntry] = []
        self._pending: list[_PendingDividend] = []
        self._post(ts, session_date, LedgerKind.DEPOSIT, None, 0, initial_cash_e4, 0, "INITIAL")

    # -- reads ----------------------------------------------------------------------

    def qty(self, instrument_id: str) -> int:
        position = self.positions.get(instrument_id)
        return position.qty if position else 0

    def held(self) -> dict[str, int]:
        return {iid: pos.qty for iid, pos in sorted(self.positions.items()) if pos.qty}

    def positions_value_e4(self) -> int:
        return sum(pos.qty * self.marks[iid] for iid, pos in self.positions.items() if pos.qty)

    def frozen_value_e4(self) -> int:
        return sum(holding.value_e4 for holding in self.frozen)

    def equity_e4(self) -> int:
        return (
            self.cash_e4 + self.receivable_e4 + self.positions_value_e4() + self.frozen_value_e4()
        )

    def unrealized_pnl_e4(self) -> int:
        """Value above cost of everything still held, including frozen holdings."""
        open_positions = sum(
            pos.qty * self.marks[iid] - pos.cost_basis_e4
            for iid, pos in self.positions.items()
            if pos.qty
        )
        frozen = sum(holding.value_e4 - holding.cost_basis_e4 for holding in self.frozen)
        return open_positions + frozen

    def snapshot(self, session_date: date, ts: datetime, stale_marks: int) -> Snapshot:
        return Snapshot(
            session_date=session_date,
            ts=ts,
            cash_e4=self.cash_e4,
            receivable_e4=self.receivable_e4,
            positions_value_e4=self.positions_value_e4(),
            frozen_value_e4=self.frozen_value_e4(),
            stale_marks=stale_marks,
        )

    # -- writes ---------------------------------------------------------------------

    def _post(
        self,
        ts: datetime,
        session_date: date,
        kind: LedgerKind,
        instrument_id: str | None,
        qty_delta: int,
        cash_delta_e4: int,
        receivable_delta_e4: int,
        ref: str,
        note: str = "",
    ) -> None:
        self.entries.append(
            LedgerEntry(
                seq=len(self.entries) + 1,
                ts=ts,
                session_date=session_date,
                kind=kind,
                instrument_id=instrument_id,
                qty_delta=qty_delta,
                cash_delta_e4=cash_delta_e4,
                receivable_delta_e4=receivable_delta_e4,
                ref=ref,
                note=note,
            )
        )
        self.cash_e4 += cash_delta_e4
        self.receivable_e4 += receivable_delta_e4
        if instrument_id is not None and qty_delta:
            position = self.positions.setdefault(instrument_id, Position())
            position.qty += qty_delta

    def mark(self, instrument_id: str, price_e4: int) -> None:
        self.marks[instrument_id] = price_e4

    def apply_fill(self, fill: Fill) -> None:
        iid = fill.instrument_id
        notional = fill.notional_e4
        position = self.positions.setdefault(iid, Position())
        if fill.side is Side.BUY:
            if notional + fill.charges.total_e4 > self.cash_e4:
                raise BacktestError(
                    ErrorCode.RECONCILIATION_FAILED,
                    "a buy fill costs more than the cash available",
                    fill_id=fill.fill_id,
                )
            position.cost_basis_e4 += notional
            self._post(
                fill.filled_at,
                fill.session_date,
                LedgerKind.BUY,
                iid,
                fill.qty,
                -notional,
                0,
                fill.fill_id,
            )
        else:
            if fill.qty > position.qty:
                raise BacktestError(
                    ErrorCode.RECONCILIATION_FAILED,
                    "a sell fill is larger than the position",
                    fill_id=fill.fill_id,
                )
            cost_out = _basis_share(position.cost_basis_e4, fill.qty, position.qty)
            position.cost_basis_e4 -= cost_out
            self.realized_pnl_e4 += notional - cost_out
            self._post(
                fill.filled_at,
                fill.session_date,
                LedgerKind.SELL,
                iid,
                -fill.qty,
                notional,
                0,
                fill.fill_id,
            )
        charges = fill.charges.total_e4
        if charges:
            self.charges_e4 += charges
            self._post(
                fill.filled_at,
                fill.session_date,
                LedgerKind.CHARGES,
                iid,
                0,
                -charges,
                0,
                fill.fill_id,
                fill.charges.schedule_id,
            )
        if iid not in self.marks:
            self.marks[iid] = fill.price_e4

    def apply_ratio(
        self, instrument_id: str, num: int, den: int, ts: datetime, session_date: date, ref: str
    ) -> None:
        """A split or bonus: ``den`` old shares become ``num`` new ones.

        The mark is restated so that position value is unchanged across the action. A
        fractional entitlement is paid out in cash at the restated mark.
        """
        mark = self.marks.get(instrument_id)
        if mark is not None:
            self.marks[instrument_id] = max(1, div_half_even(mark * den, num))
        position = self.positions.get(instrument_id)
        if position is None or position.qty == 0:
            return
        old_qty = position.qty
        scaled = old_qty * num
        new_qty, fraction_num = divmod(scaled, den)
        self._post(
            ts,
            session_date,
            LedgerKind.SPLIT,
            instrument_id,
            new_qty - old_qty,
            0,
            0,
            ref,
            f"{num}:{den}",
        )
        if fraction_num:
            # fraction_num/den of a new share, valued at mark * den / num per new share.
            cash = div_half_even(fraction_num * (mark or 0), num)
            basis_out = _basis_share(position.cost_basis_e4, fraction_num, scaled)
            position.cost_basis_e4 -= basis_out
            self.realized_pnl_e4 += cash - basis_out
            self._post(
                ts,
                session_date,
                LedgerKind.CASH_IN_LIEU,
                instrument_id,
                0,
                cash,
                0,
                ref,
                f"{fraction_num}/{den} share",
            )

    def accrue_dividend(
        self,
        instrument_id: str,
        amount_per_share_e4: int,
        pay_date: date,
        ts: datetime,
        session_date: date,
        ref: str,
    ) -> int:
        """Record entitlement on the ex-date for shares held coming into it."""
        qty = self.qty(instrument_id)
        if qty == 0:
            return 0
        amount = qty * amount_per_share_e4
        self.dividends_e4 += amount
        self._pending.append(_PendingDividend(pay_date, amount, instrument_id, ref))
        self._post(
            ts,
            session_date,
            LedgerKind.DIVIDEND_ACCRUAL,
            instrument_id,
            0,
            0,
            amount,
            ref,
            f"pay {pay_date.isoformat()}",
        )
        return amount

    def pay_due_dividends(self, ts: datetime, session_date: date) -> int:
        """Move dividends whose pay date has arrived from receivable to cash."""
        due = [item for item in self._pending if item.pay_date <= session_date]
        self._pending = [item for item in self._pending if item.pay_date > session_date]
        for item in due:
            self._post(
                ts,
                session_date,
                LedgerKind.DIVIDEND_PAYMENT,
                item.instrument_id,
                0,
                item.amount_e4,
                -item.amount_e4,
                item.action_id,
            )
        return sum(item.amount_e4 for item in due)

    def apply_delisting(
        self,
        instrument_id: str,
        terminal_value_e4: int | None,
        unknown_policy: str,
        ts: datetime,
        session_date: date,
        ref: str,
    ) -> dict[str, Any]:
        """Resolve a position in an instrument that has stopped trading.

        The position is never dropped. It is paid out at the terminal value when one is
        known. When it is not, it is either written off or carried at its last mark,
        depending on ``unknown_policy``, and the choice is recorded.
        """
        position = self.positions.get(instrument_id)
        qty = position.qty if position else 0
        outcome: dict[str, Any] = {
            "action_id": ref,
            "instrument_id": instrument_id,
            "session_date": session_date.isoformat(),
            "qty": qty,
            "terminal_value_e4": terminal_value_e4,
            "last_mark_e4": self.marks.get(instrument_id),
            "carried_value_e4": None,
        }
        if position is None or qty == 0:
            outcome.update(resolution="NO_POSITION", proceeds_e4=0, realized_pnl_e4=0)
            return outcome
        basis = position.cost_basis_e4
        position.cost_basis_e4 = 0
        if terminal_value_e4 is not None:
            proceeds = qty * terminal_value_e4
            self.realized_pnl_e4 += proceeds - basis
            self._post(
                ts,
                session_date,
                LedgerKind.DELISTING_PROCEEDS,
                instrument_id,
                -qty,
                proceeds,
                0,
                ref,
            )
            outcome.update(
                resolution="PAID_TERMINAL_VALUE",
                proceeds_e4=proceeds,
                realized_pnl_e4=proceeds - basis,
            )
        elif unknown_policy == "write_off":
            self.realized_pnl_e4 -= basis
            self._post(
                ts,
                session_date,
                LedgerKind.DELISTING_WRITE_OFF,
                instrument_id,
                -qty,
                0,
                0,
                ref,
                "terminal value unknown; assumed zero by configuration",
            )
            outcome.update(resolution="WRITTEN_OFF", proceeds_e4=0, realized_pnl_e4=-basis)
        else:
            mark = self.marks[instrument_id]
            self.frozen.append(FrozenHolding(instrument_id, qty, mark, basis, ref))
            self._post(
                ts,
                session_date,
                LedgerKind.DELISTING_FROZEN,
                instrument_id,
                -qty,
                0,
                0,
                ref,
                "terminal value unknown; carried at last mark",
            )
            outcome.update(
                resolution="FROZEN_AT_LAST_MARK",
                proceeds_e4=None,
                realized_pnl_e4=None,
                carried_value_e4=qty * mark,
            )
        return outcome

    # -- checks ---------------------------------------------------------------------

    def reconcile(self, fills: Sequence[Fill]) -> dict[str, Any]:
        """Re-derive every balance from the ledger and the fills; raise on any difference."""
        cash = sum(entry.cash_delta_e4 for entry in self.entries)
        receivable = sum(entry.receivable_delta_e4 for entry in self.entries)
        quantities: dict[str, int] = {}
        for entry in self.entries:
            if entry.instrument_id is not None and entry.qty_delta:
                quantities[entry.instrument_id] = (
                    quantities.get(entry.instrument_id, 0) + entry.qty_delta
                )
        problems = []
        if cash != self.cash_e4:
            problems.append("cash differs from the sum of ledger entries")
        if receivable != self.receivable_e4:
            problems.append("receivables differ from the sum of ledger entries")
        if self.cash_e4 < 0:
            problems.append("cash is negative")
        if receivable != sum(item.amount_e4 for item in self._pending):
            problems.append("receivables differ from unpaid dividends")
        for iid in sorted(set(quantities) | set(self.positions)):
            if quantities.get(iid, 0) != self.qty(iid):
                problems.append(f"position in {iid} differs from the ledger")
            if self.qty(iid) < 0:
                problems.append(f"position in {iid} is negative")

        traded = {
            LedgerKind.BUY: [0, 0],
            LedgerKind.SELL: [0, 0],
        }
        charged = 0
        for entry in self.entries:
            if entry.kind in traded:
                traded[entry.kind][0] += abs(entry.qty_delta)
                traded[entry.kind][1] += abs(entry.cash_delta_e4)
            elif entry.kind is LedgerKind.CHARGES:
                charged -= entry.cash_delta_e4
        for side, kind in ((Side.BUY, LedgerKind.BUY), (Side.SELL, LedgerKind.SELL)):
            qty = sum(fill.qty for fill in fills if fill.side is side)
            notional = sum(fill.notional_e4 for fill in fills if fill.side is side)
            if [qty, notional] != traded[kind]:
                problems.append(f"{side.value} fills differ from {kind.value} ledger entries")
        fill_charges = sum(fill.charges.total_e4 for fill in fills)
        if fill_charges != charged or charged != self.charges_e4:
            problems.append("charges on fills differ from charges in the ledger")

        if problems:
            raise BacktestError(
                ErrorCode.RECONCILIATION_FAILED,
                "the ledger does not reconcile: " + "; ".join(problems),
                problems=problems,
            )
        return {
            "reconciled": True,
            "ledger_entries": len(self.entries),
            "fills": len(fills),
            "cash_e4": self.cash_e4,
            "receivable_e4": self.receivable_e4,
            "charges_e4": self.charges_e4,
        }


def _basis_share(basis_e4: int, part: int, whole: int) -> int:
    """The cost basis belonging to ``part`` of ``whole`` shares; all of it if they match."""
    if part >= whole:
        return basis_e4
    return div_half_even(basis_e4 * part, whole)

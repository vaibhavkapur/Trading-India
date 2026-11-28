"""Effective-dated transaction cost model, computed exactly in paise.

The component structure (brokerage, STT, exchange transaction charge, SEBI fee, stamp duty on
buys, GST on fees, plus a modelled slippage charge) mirrors how Indian delivery-equity charges
are usually itemised. Rates come from a schedule file; this module does not assert that any
rate is current. The full statutory treatment belongs to the trading-tax-cost-engine project,
which can replace this model behind ``trade_costs``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Dict, Optional, Tuple

from factor_engine.domain.contracts import SIDE_BUY, SIDE_SELL
from factor_engine.domain.money import apply_rate_half_up
from factor_engine.errors import EngineError, ErrorCode

COST_COMPONENTS: Tuple[str, ...] = (
    "brokerage",
    "stt",
    "exchange_txn",
    "sebi_fee",
    "stamp_duty",
    "gst",
    "slippage",
)


@dataclass(frozen=True)
class CostRates:
    effective_from: date
    effective_to: Optional[date]
    brokerage: Decimal
    stt_buy: Decimal
    stt_sell: Decimal
    exchange_txn: Decimal
    sebi_fee: Decimal
    stamp_duty_buy: Decimal
    gst_on_fees: Decimal
    slippage: Decimal

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day <= self.effective_to
        )


@dataclass(frozen=True)
class CostModel:
    schedule_id: str
    entries: Tuple[CostRates, ...]
    multiplier: Decimal = Decimal(1)

    def validate(self) -> CostModel:
        if not self.entries:
            raise EngineError(ErrorCode.INVALID_INPUT, "cost schedule has no entries")
        if self.multiplier < 0:
            raise EngineError(ErrorCode.INVALID_INPUT, "cost multiplier must be >= 0")
        ordered = sorted(self.entries, key=lambda e: e.effective_from)
        for entry in ordered:
            rates = (
                entry.brokerage,
                entry.stt_buy,
                entry.stt_sell,
                entry.exchange_txn,
                entry.sebi_fee,
                entry.stamp_duty_buy,
                entry.gst_on_fees,
                entry.slippage,
            )
            if any(rate < 0 or rate > 1 for rate in rates):
                raise EngineError(ErrorCode.INVALID_INPUT, "cost rates must lie in [0, 1]")
            if entry.effective_to is not None and entry.effective_to < entry.effective_from:
                raise EngineError(ErrorCode.INVALID_INPUT, "cost entry ends before it starts")
        for earlier, later in zip(ordered, ordered[1:]):
            if earlier.effective_to is None or earlier.effective_to >= later.effective_from:
                raise EngineError(
                    ErrorCode.INVALID_INPUT, "cost schedule entries overlap in effective dates"
                )
        return self

    def with_multiplier(self, multiplier: Decimal) -> CostModel:
        return replace(self, multiplier=multiplier).validate()

    def rates_on(self, day: date) -> CostRates:
        for entry in self.entries:
            if entry.covers(day):
                return entry
        raise EngineError(
            ErrorCode.STALE_INPUT,
            "no cost schedule entry is effective on the trade date",
            {"schedule_id": self.schedule_id, "trade_date": day.isoformat()},
        )

    def trade_costs(self, side: str, notional_paise: int, trade_date: date) -> Dict[str, int]:
        """Itemised cost of one fill. Each component is rounded half-up to a whole paisa."""
        if side not in (SIDE_BUY, SIDE_SELL):
            raise EngineError(ErrorCode.INVALID_INPUT, f"unknown trade side {side!r}")
        if notional_paise < 0:
            raise EngineError(ErrorCode.INVALID_INPUT, "trade notional must be >= 0")
        rates = self.rates_on(trade_date)
        m = self.multiplier
        brokerage = apply_rate_half_up(notional_paise, rates.brokerage * m)
        exchange_txn = apply_rate_half_up(notional_paise, rates.exchange_txn * m)
        sebi_fee = apply_rate_half_up(notional_paise, rates.sebi_fee * m)
        stt_rate = rates.stt_buy if side == SIDE_BUY else rates.stt_sell
        stamp_rate = rates.stamp_duty_buy if side == SIDE_BUY else Decimal(0)
        return {
            "brokerage": brokerage,
            "stt": apply_rate_half_up(notional_paise, stt_rate * m),
            "exchange_txn": exchange_txn,
            "sebi_fee": sebi_fee,
            "stamp_duty": apply_rate_half_up(notional_paise, stamp_rate * m),
            # GST applies to the already-scaled fee components, so it is not scaled again.
            "gst": apply_rate_half_up(brokerage + exchange_txn + sebi_fee, rates.gst_on_fees),
            "slippage": apply_rate_half_up(notional_paise, rates.slippage * m),
        }

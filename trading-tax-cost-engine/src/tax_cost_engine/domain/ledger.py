"""Realized P&L lot accounting and Indian tax-classification candidate engine."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from tax_cost_engine.domain.errors import LotShortfallError, MissingRateError
from tax_cost_engine.domain.models import (
    ChargeBreakdown,
    Lot,
    LotConsumption,
    LotMethod,
    RealizedPnL,
    Segment,
    Side,
    TaxBucket,
    TaxClassificationCandidate,
    TradeExecution,
)

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _det_id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}"


@dataclass
class _OpenLotState:
    lot_id: str
    trade_id: str
    account_ref: str
    broker: str
    exchange: str
    segment: Segment
    product: str
    instrument_id: str
    symbol: str
    acquired_date_ist: date
    acquired_at_utc: datetime
    original_quantity: Decimal
    remaining_quantity: Decimal
    unit_price: Decimal
    total_open_charges: Decimal
    open_stt: Decimal
    open_allowable_charges: Decimal
    position_side: Side  # BUY for long lot, SELL for short lot (intraday/F&O)


def classify_segment_holding(
    segment: Segment,
    holding_days: int,
    *,
    authoritative_charges: bool = True,
    lot_method: LotMethod = LotMethod.FIFO,
    is_short_close: bool = False,
) -> TaxClassificationCandidate:
    """Assign an explicit Indian tax-reporting bucket candidate (not tax advice)."""
    review_reasons: list[str] = []
    if not authoritative_charges:
        review_reasons.append("Underlying charge breakdown is incomplete (missing rate).")
    if lot_method != LotMethod.FIFO and segment == Segment.EQ_DELIVERY:
        review_reasons.append(
            f"Lot method is {lot_method.value}; Indian equity demat capital gains generally follow FIFO (CBDT Circular 704 / Sec 45(2A))."
        )

    if segment == Segment.EQ_DELIVERY:
        if holding_days > 365:
            bucket = TaxBucket.LTCG_EQUITY_CANDIDATE
            section_hint = "Section 112A (Listed Equity LTCG > 12 months / > 365 days)"
            rationale = (
                f"Listed equity delivery held for {holding_days} calendar days (> 365 days). "
                "STT excluded from Sec 48 transfer/acquisition cost deductions."
            )
            if holding_days <= 366:
                review_reasons.append(
                    "Holding period is on the 12-month boundary (366 days); verify leap-year/settlement date convention with CA."
                )
        else:
            bucket = TaxBucket.STCG_EQUITY_CANDIDATE
            section_hint = "Section 111A (Listed Equity STCG <= 12 months)"
            rationale = (
                f"Listed equity delivery held for {holding_days} calendar days (<= 365 days). "
                "STT excluded from Sec 48 transfer/acquisition cost deductions."
            )
    elif segment == Segment.EQ_INTRADAY:
        bucket = TaxBucket.SPECULATIVE_BUSINESS_INCOME_CANDIDATE
        section_hint = "Section 43(5) (Intraday Equity Speculative Business Income)"
        rationale = (
            "Same-day equity intraday settlement without delivery; typically treated as speculative "
            "business income where STT is deductible under Sec 36(1)(xv)."
        )
        review_reasons.append(
            "Verify intraday turnover computation and tax-audit thresholds (Sec 44AB) with CA."
        )
    elif segment in (Segment.FNO_FUT, Segment.FNO_OPT):
        bucket = TaxBucket.NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE
        section_hint = "Section 43(5)(d) (Recognized Exchange F&O Non-Speculative Business Income)"
        rationale = (
            "Recognized stock exchange derivatives trade; typically non-speculative business "
            "income where STT is deductible under Sec 36(1)(xv)."
        )
        review_reasons.append(
            "Verify F&O turnover (absolute profit/loss + premium rules) and Sec 44AB/44AD applicability with CA."
        )
    else:
        bucket = TaxBucket.UNCLASSIFIED_REVIEW_REQUIRED
        section_hint = "Unclassified — CA review required"
        rationale = "Segment has no mapped classification candidate."
        review_reasons.append("Unmapped segment.")

    if is_short_close:
        review_reasons.append("Short-initiated position closed by buyback; confirm treatment.")

    return TaxClassificationCandidate(
        bucket=bucket,
        indian_tax_section_hint=section_hint,
        holding_days=holding_days,
        is_tax_reporting_input=True,
        is_authoritative_tax_advice=False,
        requires_professional_review=len(review_reasons) > 0,
        review_reasons=review_reasons,
        rationale=rationale,
    )


@dataclass
class LedgerResult:
    realized_events: list[RealizedPnL]
    open_lots: list[Lot]


class LotLedger:
    """Deterministic realized P&L ledger supporting FIFO, LIFO, and WEIGHTED_AVERAGE."""

    def __init__(self, lot_method: LotMethod = LotMethod.FIFO) -> None:
        self._lot_method = lot_method

    def process(
        self,
        trades: list[TradeExecution],
        breakdowns: dict[str, ChargeBreakdown],
        *,
        strict_charges: bool = True,
    ) -> LedgerResult:
        # Sort chronologically by UTC execution timestamp, then trade_id for deterministic ties
        ordered = sorted(trades, key=lambda t: (t.executed_at_utc, t.trade_id))
        lots_by_key: dict[tuple[str, str, str, str, str], list[_OpenLotState]] = {}
        realized: list[RealizedPnL] = []

        for trade in ordered:
            chg = breakdowns.get(trade.trade_id)
            if chg is None:
                raise MissingRateError(
                    f"Missing ChargeBreakdown for trade {trade.trade_id}",
                    details={"trade_id": trade.trade_id},
                )
            if not chg.authoritative:
                if strict_charges:
                    raise MissingRateError(
                        f"Cannot realize authoritative P&L for trade {trade.trade_id} with incomplete charges",
                        details={
                            "trade_id": trade.trade_id,
                            "missing_components": chg.missing_components,
                        },
                    )
                total_chg = ZERO
                stt_chg = chg.stt if chg.stt is not None else ZERO
                allowable_chg = ZERO
            else:
                assert chg.total_charges is not None
                assert chg.stt is not None
                total_chg = chg.total_charges
                stt_chg = chg.stt
                allowable_chg = _q2(total_chg - stt_chg)

            key = (
                trade.account_ref,
                trade.broker,
                trade.instrument_id,
                trade.segment.value,
                trade.product.value,
            )
            bucket_lots = lots_by_key.setdefault(key, [])

            # Check if there are opposite-side open lots to close
            opposite_side = Side.SELL if trade.side == Side.BUY else Side.BUY
            opposite_lots = [lot for lot in bucket_lots if lot.position_side == opposite_side]

            if trade.side == Side.SELL and not opposite_lots:
                if trade.segment == Segment.EQ_DELIVERY:
                    raise LotShortfallError(
                        (
                            f"Insufficient delivery inventory to sell {trade.quantity} of "
                            f"{trade.symbol} ({trade.instrument_id}) on {trade.trade_date_ist.isoformat()}"
                        ),
                        details={
                            "trade_id": trade.trade_id,
                            "instrument_id": trade.instrument_id,
                            "requested_quantity": format(trade.quantity, "f"),
                            "available_quantity": "0",
                        },
                    )
                # Intraday / F&O may open a short lot
                bucket_lots.append(
                    self._create_open_lot(trade, total_chg, stt_chg, allowable_chg, Side.SELL)
                )
                continue

            if trade.side == Side.BUY and not opposite_lots:
                bucket_lots.append(
                    self._create_open_lot(trade, total_chg, stt_chg, allowable_chg, Side.BUY)
                )
                continue

            # Closing existing opposite-side lots
            available_qty = sum((lot.remaining_quantity for lot in opposite_lots), Decimal("0"))
            if trade.quantity > available_qty and trade.segment == Segment.EQ_DELIVERY:
                raise LotShortfallError(
                    (
                        f"Delivery sell quantity {trade.quantity} exceeds open lots {available_qty} "
                        f"for {trade.symbol} on {trade.trade_date_ist.isoformat()}"
                    ),
                    details={
                        "trade_id": trade.trade_id,
                        "instrument_id": trade.instrument_id,
                        "requested_quantity": format(trade.quantity, "f"),
                        "available_quantity": format(available_qty, "f"),
                    },
                )

            qty_to_close = min(trade.quantity, available_qty)
            leftover_open_qty = trade.quantity - qty_to_close
            close_ratio = qty_to_close / trade.quantity

            close_total_chg = _q2(total_chg * close_ratio)
            close_stt_chg = _q2(stt_chg * close_ratio)
            close_allowable_chg = _q2(close_total_chg - close_stt_chg)

            consumptions = self._consume_lots(
                opposite_lots=opposite_lots,
                all_bucket_lots=bucket_lots,
                qty_to_close=qty_to_close,
                close_date_ist=trade.trade_date_ist,
            )

            # Group consumptions by TaxBucket (e.g. equity delivery sell spanning LTCG + STCG)
            is_short_close = opposite_side == Side.SELL
            grouped: dict[TaxBucket, list[LotConsumption]] = {}
            for cons in consumptions:
                cand = classify_segment_holding(
                    trade.segment,
                    cons.holding_days,
                    authoritative_charges=chg.authoritative,
                    lot_method=self._lot_method,
                    is_short_close=is_short_close,
                )
                grouped.setdefault(cand.bucket, []).append(cons)

            for idx, (tax_bucket, group_cons) in enumerate(grouped.items()):
                grp_qty = sum((c.matched_quantity for c in group_cons), Decimal("0"))
                grp_share = grp_qty / qty_to_close
                grp_cost_basis = _q2(sum((c.cost_basis for c in group_cons), ZERO))
                grp_open_chg = _q2(sum((c.allocated_buy_charges for c in group_cons), ZERO))
                grp_open_stt = _q2(sum((c.allocated_buy_stt for c in group_cons), ZERO))
                grp_open_allow = _q2(
                    sum((c.allocated_buy_allowable_charges for c in group_cons), ZERO)
                )
                grp_close_chg = _q2(close_total_chg * grp_share)
                grp_close_stt = _q2(close_stt_chg * grp_share)
                grp_close_allow = _q2(close_allowable_chg * grp_share)

                grp_proceeds = _q2(grp_qty * trade.price)
                if is_short_close:
                    # Opened via SELL (cost_basis holds short proceeds), closed via BUY (grp_proceeds holds buyback cost)
                    gross_pnl = _q2(grp_cost_basis - grp_proceeds)
                else:
                    gross_pnl = _q2(grp_proceeds - grp_cost_basis)

                total_charges = _q2(grp_open_chg + grp_close_chg)
                stt_paid = _q2(grp_open_stt + grp_close_stt)
                allowable_charges = _q2(grp_open_allow + grp_close_allow)
                net_pnl = _q2(gross_pnl - total_charges)

                # For capital gains (Sec 48), STT is not deductible; for business income (Sec 36(1)(xv)), STT is deductible.
                if trade.segment == Segment.EQ_DELIVERY:
                    tax_input_net = _q2(gross_pnl - allowable_charges)
                else:
                    tax_input_net = net_pnl

                days_list = [c.holding_days for c in group_cons]
                classification = classify_segment_holding(
                    trade.segment,
                    min(days_list),
                    authoritative_charges=chg.authoritative,
                    lot_method=self._lot_method,
                    is_short_close=is_short_close,
                )

                realized.append(
                    RealizedPnL(
                        realized_id=_det_id(
                            "rpnl",
                            f"{trade.trade_id}:{self._lot_method.value}:{tax_bucket.value}:{idx}",
                        ),
                        close_trade_id=trade.trade_id,
                        account_ref=trade.account_ref,
                        broker=trade.broker,
                        exchange=trade.exchange,
                        segment=trade.segment,
                        product=trade.product,
                        instrument_id=trade.instrument_id,
                        symbol=trade.symbol,
                        lot_method=self._lot_method,
                        close_date_ist=trade.trade_date_ist,
                        closed_quantity=grp_qty,
                        gross_proceeds=grp_proceeds,
                        cost_basis=grp_cost_basis,
                        gross_pnl=gross_pnl,
                        allocated_buy_charges=grp_open_chg,
                        sell_charges=grp_close_chg,
                        total_charges=total_charges,
                        stt_paid=stt_paid,
                        allowable_transfer_and_acquisition_charges=allowable_charges,
                        net_pnl_after_all_charges=net_pnl,
                        tax_input_net_gain_excluding_stt=tax_input_net,
                        holding_days_min=min(days_list),
                        holding_days_max=max(days_list),
                        consumptions=group_cons,
                        tax_classification=classification,
                        authoritative=chg.authoritative,
                    )
                )

            if leftover_open_qty > 0:
                rem_ratio = leftover_open_qty / trade.quantity
                rem_chg = _q2(total_chg * rem_ratio)
                rem_stt = _q2(stt_chg * rem_ratio)
                rem_allow = _q2(rem_chg - rem_stt)
                rem_trade = trade.model_copy(update={"quantity": leftover_open_qty})
                bucket_lots.append(
                    self._create_open_lot(rem_trade, rem_chg, rem_stt, rem_allow, trade.side)
                )

        open_lots: list[Lot] = []
        for lot_list in lots_by_key.values():
            for st in lot_list:
                if st.remaining_quantity > 0:
                    ratio = st.remaining_quantity / st.original_quantity
                    open_lots.append(
                        Lot(
                            lot_id=st.lot_id,
                            trade_id=st.trade_id,
                            account_ref=st.account_ref,
                            broker=st.broker,
                            exchange=st.exchange,  # type: ignore[arg-type]
                            segment=st.segment,
                            product=st.product,  # type: ignore[arg-type]
                            instrument_id=st.instrument_id,
                            symbol=st.symbol,
                            acquired_date_ist=st.acquired_date_ist,
                            acquired_at_utc=st.acquired_at_utc,
                            original_quantity=st.original_quantity,
                            remaining_quantity=st.remaining_quantity,
                            unit_price=st.unit_price,
                            total_buy_charges=_q2(st.total_open_charges * ratio),
                            buy_stt=_q2(st.open_stt * ratio),
                            buy_allowable_charges=_q2(st.open_allowable_charges * ratio),
                        )
                    )

        return LedgerResult(realized_events=realized, open_lots=open_lots)

    def _create_open_lot(
        self,
        trade: TradeExecution,
        total_chg: Decimal,
        stt_chg: Decimal,
        allowable_chg: Decimal,
        position_side: Side,
    ) -> _OpenLotState:
        return _OpenLotState(
            lot_id=_det_id("lot", f"{trade.trade_id}:{position_side.value}"),
            trade_id=trade.trade_id,
            account_ref=trade.account_ref,
            broker=trade.broker,
            exchange=trade.exchange.value,
            segment=trade.segment,
            product=trade.product.value,
            instrument_id=trade.instrument_id,
            symbol=trade.symbol,
            acquired_date_ist=trade.trade_date_ist,
            acquired_at_utc=trade.executed_at_utc,
            original_quantity=trade.quantity,
            remaining_quantity=trade.quantity,
            unit_price=trade.price,
            total_open_charges=total_chg,
            open_stt=stt_chg,
            open_allowable_charges=allowable_chg,
            position_side=position_side,
        )

    def _consume_lots(
        self,
        *,
        opposite_lots: list[_OpenLotState],
        all_bucket_lots: list[_OpenLotState],
        qty_to_close: Decimal,
        close_date_ist: date,
    ) -> list[LotConsumption]:
        consumptions: list[LotConsumption] = []

        if self._lot_method == LotMethod.WEIGHTED_AVERAGE:
            total_avail = sum((lot.remaining_quantity for lot in opposite_lots), Decimal("0"))
            proportion = qty_to_close / total_avail
            for lot in list(opposite_lots):
                take = lot.remaining_quantity * proportion
                ratio = take / lot.original_quantity
                consumptions.append(
                    LotConsumption(
                        lot_id=lot.lot_id,
                        open_trade_id=lot.trade_id,
                        acquired_date_ist=lot.acquired_date_ist,
                        matched_quantity=take,
                        cost_basis=_q2(take * lot.unit_price),
                        allocated_buy_charges=_q2(lot.total_open_charges * ratio),
                        allocated_buy_stt=_q2(lot.open_stt * ratio),
                        allocated_buy_allowable_charges=_q2(lot.open_allowable_charges * ratio),
                        holding_days=(close_date_ist - lot.acquired_date_ist).days,
                    )
                )
                lot.remaining_quantity -= take
                if lot.remaining_quantity <= Decimal("0"):
                    all_bucket_lots.remove(lot)
            return consumptions

        candidates = list(opposite_lots)
        if self._lot_method == LotMethod.LIFO:
            candidates.reverse()

        remaining = qty_to_close
        for lot in candidates:
            if remaining <= 0:
                break
            take = min(lot.remaining_quantity, remaining)
            ratio = take / lot.original_quantity
            consumptions.append(
                LotConsumption(
                    lot_id=lot.lot_id,
                    open_trade_id=lot.trade_id,
                    acquired_date_ist=lot.acquired_date_ist,
                    matched_quantity=take,
                    cost_basis=_q2(take * lot.unit_price),
                    allocated_buy_charges=_q2(lot.total_open_charges * ratio),
                    allocated_buy_stt=_q2(lot.open_stt * ratio),
                    allocated_buy_allowable_charges=_q2(lot.open_allowable_charges * ratio),
                    holding_days=(close_date_ist - lot.acquired_date_ist).days,
                )
            )
            lot.remaining_quantity -= take
            remaining -= take
            if lot.remaining_quantity <= Decimal("0"):
                all_bucket_lots.remove(lot)

        return consumptions

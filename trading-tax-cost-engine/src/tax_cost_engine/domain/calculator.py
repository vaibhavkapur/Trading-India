"""Effective-dated Indian brokerage and statutory charge calculator using exact Decimal math."""

from __future__ import annotations

import hashlib
from decimal import Decimal

from tax_cost_engine.domain.errors import (
    AmbiguousScheduleError,
    MissingRateError,
    ScheduleNotFoundError,
)
from tax_cost_engine.domain.models import (
    BrokerageModel,
    BrokerageRule,
    ChargeBreakdown,
    ChargeLineItem,
    FeeSchedule,
    GSTConfig,
    RoundingRule,
    TradeExecution,
)

DEFAULT_ROUNDING = RoundingRule(precision=2, mode="ROUND_HALF_UP")
ZERO = Decimal("0.00")


def _deterministic_id(prefix: str, payload: str) -> str:
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


class ScheduleCatalog:
    """Effective-dated lookup catalog for FeeSchedule contracts."""

    def __init__(self, schedules: list[FeeSchedule]) -> None:
        self._schedules = list(schedules)

    @property
    def schedules(self) -> list[FeeSchedule]:
        return list(self._schedules)

    def resolve(self, trade: TradeExecution) -> FeeSchedule:
        matches = [
            s
            for s in self._schedules
            if s.broker.lower() == trade.broker.lower()
            and s.exchange == trade.exchange
            and s.segment == trade.segment
            and s.product == trade.product
            and s.side == trade.side
            and s.applies_on(trade.trade_date_ist)
        ]
        if not matches:
            raise ScheduleNotFoundError(
                (
                    f"No fee schedule found for broker={trade.broker}, exchange={trade.exchange.value}, "
                    f"segment={trade.segment.value}, product={trade.product.value}, "
                    f"side={trade.side.value} on {trade.trade_date_ist.isoformat()}"
                ),
                details={
                    "broker": trade.broker,
                    "exchange": trade.exchange.value,
                    "segment": trade.segment.value,
                    "product": trade.product.value,
                    "side": trade.side.value,
                    "trade_date_ist": trade.trade_date_ist.isoformat(),
                },
            )
        if len(matches) > 1:
            raise AmbiguousScheduleError(
                f"Multiple overlapping fee schedules matched trade {trade.trade_id}",
                details={"schedule_ids": [m.schedule_id for m in matches]},
            )
        return matches[0]


def _rule_for(
    schedule: FeeSchedule,
    component: str,
    overrides: dict[str, RoundingRule] | None = None,
) -> RoundingRule:
    if overrides and component in overrides:
        return overrides[component]
    return schedule.rounding_rules.get(component, DEFAULT_ROUNDING)


def _compute_brokerage(
    rule: BrokerageRule | None,
    turnover: Decimal,
    rounding: RoundingRule,
) -> tuple[Decimal | None, Decimal | None, str]:
    if rule is None:
        return None, None, "MISSING_RATE"

    if rule.model == BrokerageModel.ZERO:
        return rounding.quantize(Decimal("0")), Decimal("0"), "COMPUTED"

    if rule.model == BrokerageModel.FLAT:
        if rule.flat is None:
            return None, None, "MISSING_RATE"
        return rounding.quantize(rule.flat), None, "COMPUTED"

    if rule.model == BrokerageModel.PERCENT:
        if rule.rate is None:
            return None, None, "MISSING_RATE"
        return rounding.quantize(turnover * rule.rate), rule.rate, "COMPUTED"

    if rule.model == BrokerageModel.MIN_PERCENT_OR_FLAT:
        if rule.rate is None or rule.flat is None:
            return None, None, "MISSING_RATE"
        raw = min(turnover * rule.rate, rule.flat)
        return rounding.quantize(raw), rule.rate, "COMPUTED"

    if rule.model == BrokerageModel.CLAMPED_PERCENT:
        if rule.rate is None or rule.min_fee is None or rule.max_fee is None:
            return None, None, "MISSING_RATE"
        pct = turnover * rule.rate
        clamped = min(max(pct, rule.min_fee), rule.max_fee)
        return rounding.quantize(clamped), rule.rate, "COMPUTED"

    return None, None, "MISSING_RATE"


class ChargeCalculator:
    """Computes exact Decimal trading charges with missing-rate fail-closed semantics."""

    def __init__(self, catalog: ScheduleCatalog) -> None:
        self._catalog = catalog

    def calculate(
        self,
        trade: TradeExecution,
        *,
        schedule_override: FeeSchedule | None = None,
        gst_config_override: GSTConfig | None = None,
        rounding_overrides: dict[str, RoundingRule] | None = None,
        apply_dp_charge: bool = True,
        strict: bool = False,
    ) -> ChargeBreakdown:
        schedule = schedule_override or self._catalog.resolve(trade)
        turnover = trade.turnover
        missing_components: list[str] = []
        blocking_reasons: list[str] = []
        lines: list[ChargeLineItem] = []

        # 1. Brokerage
        brok_rule = _rule_for(schedule, "brokerage", rounding_overrides)
        brokerage, brok_rate, brok_status = _compute_brokerage(
            schedule.brokerage_rule, turnover, brok_rule
        )
        if brok_status == "MISSING_RATE":
            missing_components.append("brokerage")
            blocking_reasons.append("Brokerage rule or required rate parameter is missing.")
        lines.append(
            ChargeLineItem(
                component="brokerage",
                amount=brokerage,
                rate_applied=brok_rate,
                taxable_base=turnover,
                rounding_rule=brok_rule,
                status=brok_status,
            )
        )

        # 2. STT (handles exercised option intrinsic value if explicitly flagged)
        stt_rule = _rule_for(schedule, "stt", rounding_overrides)
        stt_base = turnover
        if trade.is_option_exercised:
            if trade.intrinsic_value_per_unit is None:
                stt_amount: Decimal | None = None
                stt_status = "MISSING_RATE"
                missing_components.append("stt")
                blocking_reasons.append(
                    "Option marked exercised but intrinsic_value_per_unit is missing."
                )
            elif schedule.stt_rate is None:
                stt_amount = None
                stt_status = "MISSING_RATE"
                missing_components.append("stt")
                blocking_reasons.append("STT rate is missing on schedule.")
            else:
                stt_base = (trade.quantity * trade.intrinsic_value_per_unit).quantize(
                    Decimal("0.01")
                )
                stt_amount = stt_rule.quantize(stt_base * schedule.stt_rate)
                stt_status = "COMPUTED"
        elif schedule.stt_rate is None:
            stt_amount = None
            stt_status = "MISSING_RATE"
            missing_components.append("stt")
            blocking_reasons.append("STT rate is missing on schedule.")
        else:
            stt_amount = stt_rule.quantize(stt_base * schedule.stt_rate)
            stt_status = "COMPUTED" if schedule.stt_rate > 0 else "NOT_APPLICABLE"

        lines.append(
            ChargeLineItem(
                component="stt",
                amount=stt_amount,
                rate_applied=schedule.stt_rate,
                taxable_base=stt_base,
                rounding_rule=stt_rule,
                status=stt_status,
            )
        )

        # 3. Exchange transaction charges
        exch_rule = _rule_for(schedule, "exchange_txn", rounding_overrides)
        if schedule.exchange_txn_rate is None:
            exchange_txn: Decimal | None = None
            exch_status = "MISSING_RATE"
            missing_components.append("exchange_txn")
            blocking_reasons.append("Exchange transaction charge rate is missing on schedule.")
        else:
            exchange_txn = exch_rule.quantize(turnover * schedule.exchange_txn_rate)
            exch_status = "COMPUTED" if schedule.exchange_txn_rate > 0 else "NOT_APPLICABLE"
        lines.append(
            ChargeLineItem(
                component="exchange_txn",
                amount=exchange_txn,
                rate_applied=schedule.exchange_txn_rate,
                taxable_base=turnover,
                rounding_rule=exch_rule,
                status=exch_status,
            )
        )

        # 4. IPFT (Investor Protection Fund Trust, e.g. NSE)
        ipft_rule = _rule_for(schedule, "ipft", rounding_overrides)
        if schedule.ipft_rate is None:
            ipft: Decimal | None = None
            ipft_status = "MISSING_RATE"
            missing_components.append("ipft")
            blocking_reasons.append("IPFT rate is missing on schedule.")
        else:
            ipft = ipft_rule.quantize(turnover * schedule.ipft_rate)
            ipft_status = "COMPUTED" if schedule.ipft_rate > 0 else "NOT_APPLICABLE"
        lines.append(
            ChargeLineItem(
                component="ipft",
                amount=ipft,
                rate_applied=schedule.ipft_rate,
                taxable_base=turnover,
                rounding_rule=ipft_rule,
                status=ipft_status,
            )
        )

        # 5. SEBI turnover fee
        sebi_rule = _rule_for(schedule, "sebi_fee", rounding_overrides)
        if schedule.sebi_fee_rate is None:
            sebi_fee: Decimal | None = None
            sebi_status = "MISSING_RATE"
            missing_components.append("sebi_fee")
            blocking_reasons.append("SEBI turnover fee rate is missing on schedule.")
        else:
            sebi_fee = sebi_rule.quantize(turnover * schedule.sebi_fee_rate)
            sebi_status = "COMPUTED" if schedule.sebi_fee_rate > 0 else "NOT_APPLICABLE"
        lines.append(
            ChargeLineItem(
                component="sebi_fee",
                amount=sebi_fee,
                rate_applied=schedule.sebi_fee_rate,
                taxable_base=turnover,
                rounding_rule=sebi_rule,
                status=sebi_status,
            )
        )

        # 6. Stamp duty (buy-side only under Indian Stamp Act; schedule encodes side asymmetry)
        stamp_rule = _rule_for(schedule, "stamp_duty", rounding_overrides)
        if schedule.stamp_duty_rate is None:
            stamp_duty: Decimal | None = None
            stamp_status = "MISSING_RATE"
            missing_components.append("stamp_duty")
            blocking_reasons.append("Stamp duty rate is missing on schedule.")
        else:
            stamp_duty = stamp_rule.quantize(turnover * schedule.stamp_duty_rate)
            stamp_status = "COMPUTED" if schedule.stamp_duty_rate > 0 else "NOT_APPLICABLE"
        lines.append(
            ChargeLineItem(
                component="stamp_duty",
                amount=stamp_duty,
                rate_applied=schedule.stamp_duty_rate,
                taxable_base=turnover,
                rounding_rule=stamp_rule,
                status=stamp_status,
            )
        )

        # 7. DP charges (sell-side equity delivery per scrip/day)
        dp_rule = _rule_for(schedule, "dp_charges", rounding_overrides)
        if schedule.dp_charge_flat is None:
            dp_charges: Decimal | None = None
            dp_status = "MISSING_RATE"
            missing_components.append("dp_charges")
            blocking_reasons.append("DP charge schedule value is missing.")
        elif not apply_dp_charge:
            dp_charges = dp_rule.quantize(Decimal("0"))
            dp_status = "NOT_APPLICABLE"
        else:
            dp_charges = dp_rule.quantize(schedule.dp_charge_flat)
            dp_status = "COMPUTED" if schedule.dp_charge_flat > 0 else "NOT_APPLICABLE"
        lines.append(
            ChargeLineItem(
                component="dp_charges",
                amount=dp_charges,
                rate_applied=None,
                taxable_base=None,
                rounding_rule=dp_rule,
                status=dp_status,
            )
        )

        # 8. GST on configurable taxable base components
        gst_cfg = gst_config_override or schedule.gst_config
        gst_rounding = (
            rounding_overrides["gst"]
            if rounding_overrides and "gst" in rounding_overrides
            else gst_cfg.rounding
        )
        component_values: dict[str, Decimal | None] = {
            "brokerage": brokerage,
            "stt": stt_amount,
            "exchange_txn": exchange_txn,
            "ipft": ipft,
            "sebi_fee": sebi_fee,
            "stamp_duty": stamp_duty,
            "dp_charges": dp_charges,
        }
        gst_missing_base = [
            comp for comp in gst_cfg.base_components if component_values.get(comp) is None
        ]
        if gst_cfg.rate is None:
            gst_base: Decimal | None = None
            gst_amount: Decimal | None = None
            gst_status = "MISSING_RATE"
            missing_components.append("gst")
            blocking_reasons.append("GST rate is missing on schedule.")
        elif gst_missing_base:
            gst_base = None
            gst_amount = None
            gst_status = "MISSING_RATE"
            missing_components.append("gst")
            blocking_reasons.append(
                f"Cannot compute authoritative GST because base component(s) are missing: {', '.join(gst_missing_base)}"
            )
        else:
            gst_base = sum(
                (component_values[comp] for comp in gst_cfg.base_components),  # type: ignore[misc]
                Decimal("0.00"),
            ).quantize(Decimal("0.01"))
            gst_amount = gst_rounding.quantize(gst_base * gst_cfg.rate)
            gst_status = "COMPUTED"

        lines.append(
            ChargeLineItem(
                component="gst",
                amount=gst_amount,
                rate_applied=gst_cfg.rate,
                taxable_base=gst_base,
                rounding_rule=gst_rounding,
                status=gst_status,
            )
        )

        # 9. Authoritative total guard — missing rate blocks authoritative total!
        authoritative = len(missing_components) == 0
        total_rule = _rule_for(schedule, "total", rounding_overrides)
        if authoritative:
            assert brokerage is not None
            assert stt_amount is not None
            assert exchange_txn is not None
            assert ipft is not None
            assert sebi_fee is not None
            assert stamp_duty is not None
            assert dp_charges is not None
            assert gst_amount is not None
            total_charges: Decimal | None = total_rule.quantize(
                brokerage
                + stt_amount
                + exchange_txn
                + ipft
                + sebi_fee
                + stamp_duty
                + dp_charges
                + gst_amount
            )
        else:
            total_charges = None

        breakdown = ChargeBreakdown(
            breakdown_id=_deterministic_id(
                "chg", f"{trade.trade_id}:{schedule.schedule_id}:{gst_cfg.base_components}"
            ),
            trade_id=trade.trade_id,
            order_id=trade.order_id,
            schedule_id=schedule.schedule_id,
            schedule_effective_date=schedule.effective_date,
            schedule_source=schedule.source,
            execution_mode=trade.execution_mode,
            trade_date_ist=trade.trade_date_ist,
            observed_at_utc=trade.executed_at_utc,
            ingested_at_utc=trade.ingested_at_utc,
            turnover=turnover,
            brokerage=brokerage,
            stt=stt_amount,
            exchange_txn=exchange_txn,
            ipft=ipft,
            sebi_fee=sebi_fee,
            stamp_duty=stamp_duty,
            dp_charges=dp_charges,
            gst=gst_amount,
            gst_base=gst_base,
            gst_base_components=list(gst_cfg.base_components),
            total_charges=total_charges,
            authoritative=authoritative,
            missing_components=missing_components,
            blocking_reasons=blocking_reasons,
            lines=lines,
        )

        if strict and not authoritative:
            raise MissingRateError(
                f"Authoritative charge total blocked for trade {trade.trade_id}: missing {', '.join(missing_components)}",
                details={
                    "trade_id": trade.trade_id,
                    "schedule_id": schedule.schedule_id,
                    "missing_components": missing_components,
                    "blocking_reasons": blocking_reasons,
                },
            )

        return breakdown

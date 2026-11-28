"""Indian Financial Year (April 1 – March 31 IST) summary and tax-input exporter."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from tax_cost_engine.domain.errors import InvalidInputError
from tax_cost_engine.domain.models import (
    ChargeBreakdown,
    ExecutionMode,
    FYSummaryReport,
    IllustrativeLiabilityEstimate,
    Lot,
    LotMethod,
    RealizedPnL,
    ReconciliationReport,
    TaxBucket,
    TaxInputBucketSummary,
    TradeExecution,
)

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")

# Reference Finance (No. 2) Act, 2024 post-23-Jul-2024 equity capital gains rates (illustrative only!)
_ILLUSTRATIVE_LTCG_RATE = Decimal("0.125")
_ILLUSTRATIVE_LTCG_EXEMPTION = Decimal("125000.00")
_ILLUSTRATIVE_STCG_RATE = Decimal("0.20")

_FY_PATTERN = re.compile(r"^FY(\d{4})-(\d{2})$")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def parse_indian_fy(financial_year: str) -> tuple[date, date]:
    """Parse 'FY2025-26' into (2025-04-01, 2026-03-31) IST dates."""
    match = _FY_PATTERN.fullmatch(financial_year.strip())
    if not match:
        raise InvalidInputError(
            f"Invalid Indian financial year '{financial_year}'. Expected format 'FY2025-26'.",
            details={"financial_year": financial_year},
        )
    start_year = int(match.group(1))
    end_two_digits = int(match.group(2))
    expected_end = (start_year + 1) % 100
    if end_two_digits != expected_end:
        raise InvalidInputError(
            f"Financial year '{financial_year}' is not consecutive (expected FY{start_year}-{expected_end:02d}).",
            details={"financial_year": financial_year},
        )
    return date(start_year, 4, 1), date(start_year + 1, 3, 31)


class FYSummaryExporter:
    """Builds FY summary reports separating exact tax-reporting inputs from illustrative estimates."""

    def export(
        self,
        *,
        financial_year: str,
        trades: list[TradeExecution],
        breakdowns: list[ChargeBreakdown],
        realized_events: list[RealizedPnL],
        open_lots: list[Lot],
        lot_method: LotMethod = LotMethod.FIFO,
        execution_mode: ExecutionMode = ExecutionMode.FIXTURE,
        reconciliation: ReconciliationReport | None = None,
        source_register_ids: list[str] | None = None,
    ) -> FYSummaryReport:
        fy_start, fy_end = parse_indian_fy(financial_year)

        fy_trades = [t for t in trades if fy_start <= t.trade_date_ist <= fy_end]
        fy_trade_ids = {t.trade_id for t in fy_trades}
        fy_breakdowns = [b for b in breakdowns if b.trade_id in fy_trade_ids]
        fy_realized = [r for r in realized_events if fy_start <= r.close_date_ist <= fy_end]

        authoritative_only = all(b.authoritative for b in fy_breakdowns) and all(
            r.authoritative for r in fy_realized
        )

        # Aggregate FY charges across authoritative breakdowns
        charges_summary: dict[str, Decimal] = {
            "brokerage": ZERO,
            "stt": ZERO,
            "exchange_txn": ZERO,
            "ipft": ZERO,
            "sebi_fee": ZERO,
            "stamp_duty": ZERO,
            "dp_charges": ZERO,
            "gst": ZERO,
            "total_charges": ZERO,
        }
        for b in fy_breakdowns:
            if not b.authoritative:
                continue
            for key in charges_summary:
                val: Decimal | None = getattr(b, key)
                if val is not None:
                    charges_summary[key] = _q2(charges_summary[key] + val)

        total_turnover = _q2(sum((t.turnover for t in fy_trades), ZERO))

        # Group realized events by TaxBucket
        by_bucket: dict[TaxBucket, list[RealizedPnL]] = {}
        for ev in fy_realized:
            by_bucket.setdefault(ev.tax_classification.bucket, []).append(ev)

        tax_inputs: list[TaxInputBucketSummary] = []
        estimates: list[IllustrativeLiabilityEstimate] = []
        review_flags: list[str] = []

        if not authoritative_only:
            review_flags.append(
                "One or more trades inside the FY had missing fee rates; authoritative totals are blocked for those trades."
            )
        if reconciliation and reconciliation.discrepancy_count > 0:
            review_flags.append(
                f"Contract note reconciliation reported {reconciliation.discrepancy_count} discrepancy line(s); resolve before filing."
            )

        for bucket in TaxBucket:
            events = by_bucket.get(bucket)
            if not events:
                continue

            gross_turn = _q2(sum((e.gross_proceeds for e in events), ZERO))
            gross_pnl = _q2(sum((e.gross_pnl for e in events), ZERO))
            tot_chg = _q2(sum((e.total_charges for e in events), ZERO))
            stt_paid = _q2(sum((e.stt_paid for e in events), ZERO))
            net_pnl = _q2(sum((e.net_pnl_after_all_charges for e in events), ZERO))
            tax_input_net = _q2(sum((e.tax_input_net_gain_excluding_stt for e in events), ZERO))

            bucket_reasons: list[str] = []
            for e in events:
                for reason in e.tax_classification.review_reasons:
                    if reason not in bucket_reasons:
                        bucket_reasons.append(reason)

            tax_inputs.append(
                TaxInputBucketSummary(
                    bucket=bucket,
                    indian_tax_section_hint=events[0].tax_classification.indian_tax_section_hint,
                    trade_count=len(events),
                    gross_turnover=gross_turn,
                    gross_pnl=gross_pnl,
                    total_charges=tot_chg,
                    stt_paid=stt_paid,
                    net_pnl_after_all_charges=net_pnl,
                    tax_input_net_gain_excluding_stt=tax_input_net,
                    requires_professional_review=len(bucket_reasons) > 0,
                    review_reasons=bucket_reasons,
                )
            )

            for r in bucket_reasons:
                if r not in review_flags:
                    review_flags.append(r)

            estimates.append(self._build_illustrative_estimate(bucket, tax_input_net))

        assumptions = [
            f"Indian Financial Year boundary applied in Asia/Kolkata: {fy_start.isoformat()} to {fy_end.isoformat()}.",
            f"Lot matching methodology: {lot_method.value}.",
            "Capital gains tax inputs exclude STT per Section 48 proviso; business income (intraday/F&O) deducts STT per Section 36(1)(xv).",
            "Illustrative liability estimates exclude surcharge, 4% health & education cess, set-off/carry-forward of prior losses, grandfathering (Sec 112A pre-31-Jan-2018), and basic exemption limits.",
            "Broker tariff sheets and statutory schedules are synthetic fixtures modeled from public schedules verified on 2026-11-28; live broker APIs were not called.",
        ]

        recon_summary = None
        if reconciliation is not None:
            recon_summary = {
                "reconciliation_id": reconciliation.reconciliation_id,
                "total_lines_compared": reconciliation.total_lines_compared,
                "matched_count": reconciliation.matched_count,
                "within_tolerance_count": reconciliation.within_tolerance_count,
                "discrepancy_count": reconciliation.discrepancy_count,
                "missing_count": reconciliation.missing_count,
                "blocked_count": reconciliation.blocked_count,
            }

        report_digest = hashlib.sha256(
            f"{financial_year}:{lot_method.value}:{len(fy_trades)}:{len(fy_realized)}".encode()
        ).hexdigest()[:16]

        return FYSummaryReport(
            report_id=f"fyrep-{report_digest}",
            financial_year=financial_year,
            fy_start_ist=fy_start,
            fy_end_ist=fy_end,
            execution_mode=execution_mode,
            lot_method=lot_method,
            trade_count=len(fy_trades),
            realized_event_count=len(fy_realized),
            open_lot_count=len(open_lots),
            total_turnover=total_turnover,
            charges_summary=charges_summary,
            tax_reporting_inputs=tax_inputs,
            illustrative_liability_estimates=estimates,
            reconciliation_summary=recon_summary,
            professional_review_flags=review_flags,
            assumptions=assumptions,
            source_register_ids=sorted(set(source_register_ids or [])),
            authoritative_charges_only=authoritative_only,
        )

    def _build_illustrative_estimate(
        self, bucket: TaxBucket, tax_input_net: Decimal
    ) -> IllustrativeLiabilityEstimate:
        if bucket == TaxBucket.LTCG_EQUITY_CANDIDATE:
            taxable_excess = max(ZERO, _q2(tax_input_net - _ILLUSTRATIVE_LTCG_EXEMPTION))
            exemption_used = min(max(ZERO, tax_input_net), _ILLUSTRATIVE_LTCG_EXEMPTION)
            est = _q2(taxable_excess * _ILLUSTRATIVE_LTCG_RATE)
            return IllustrativeLiabilityEstimate(
                bucket=bucket,
                is_illustrative_estimate=True,
                authoritative_tax_liability=False,
                taxable_base_input=tax_input_net,
                assumed_statutory_rate=_ILLUSTRATIVE_LTCG_RATE,
                assumed_exemption_applied=_q2(exemption_used),
                estimated_base_tax_inr=est,
                rate_basis_note="Illustrative 12.5% above Rs 1,25,000 aggregate Sec 112A exemption (Finance (No. 2) Act, 2024 reference).",
                caveat="Excludes surcharge, 4% cess, other-broker LTCG aggregating into the Rs 1,25,000 limit, and prior-year losses. Not tax advice.",
            )

        if bucket == TaxBucket.STCG_EQUITY_CANDIDATE:
            est = _q2(max(ZERO, tax_input_net) * _ILLUSTRATIVE_STCG_RATE)
            return IllustrativeLiabilityEstimate(
                bucket=bucket,
                is_illustrative_estimate=True,
                authoritative_tax_liability=False,
                taxable_base_input=tax_input_net,
                assumed_statutory_rate=_ILLUSTRATIVE_STCG_RATE,
                assumed_exemption_applied=ZERO,
                estimated_base_tax_inr=est,
                rate_basis_note="Illustrative 20% Sec 111A reference rate (Finance (No. 2) Act, 2024).",
                caveat="Excludes surcharge, 4% cess, basic exemption adjustment, and set-off rules. Not tax advice.",
            )

        # Business income (intraday speculative or F&O non-speculative): taxed at taxpayer slab rate -> MUST stay None, never coerced to 0!
        return IllustrativeLiabilityEstimate(
            bucket=bucket,
            is_illustrative_estimate=True,
            authoritative_tax_liability=False,
            taxable_base_input=tax_input_net,
            assumed_statutory_rate=None,
            assumed_exemption_applied=None,
            estimated_base_tax_inr=None,
            rate_basis_note="Taxpayer income-slab dependent (old vs new regime); rate is intentionally unknown (null) rather than guessed.",
            caveat="Business income tax depends on aggregate income slab, business expenses, presumptive/audit rules (Sec 44AB/44AD), and loss set-off. Consult a CA.",
        )

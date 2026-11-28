"""Contract note reconciliation and PII redaction engine."""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal

from tax_cost_engine.domain.models import (
    ChargeBreakdown,
    ComponentVariance,
    ContractNote,
    ReconciliationDiff,
    ReconciliationReport,
    ReconciliationStatus,
)

RECONCILED_COMPONENTS = (
    "brokerage",
    "stt",
    "exchange_txn",
    "ipft",
    "sebi_fee",
    "stamp_duty",
    "dp_charges",
    "gst",
)

_PAN_PATTERN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+91[-\s]?)?[6-9]\d{9}(?!\d)")
_CLIENT_ID_PATTERN = re.compile(
    r"(?i)\b(UCC|Client\s*ID|Account\s*No\.?|BO\s*ID)\s*[:=#-]\s*([A-Z0-9]{5,20})\b"
)


def redact_contract_note_text(raw_text: str) -> str:
    """Scrub PAN, emails, Indian mobile numbers, and client/BO IDs before storage or logging."""
    redacted = _PAN_PATTERN.sub("[REDACTED_PAN]", raw_text)
    redacted = _EMAIL_PATTERN.sub("[REDACTED_EMAIL]", redacted)
    redacted = _PHONE_PATTERN.sub("[REDACTED_PHONE]", redacted)
    redacted = _CLIENT_ID_PATTERN.sub(r"\1: [REDACTED_ID]", redacted)
    return redacted


class ContractNoteReconciler:
    """Reconciles engine-computed ChargeBreakdowns against synthetic or redacted contract notes."""

    def __init__(
        self,
        *,
        tolerance_inr: Decimal = Decimal("0.05"),
        stt_tolerance_inr: Decimal = Decimal("1.00"),
    ) -> None:
        self._tolerance = tolerance_inr
        self._stt_tolerance = stt_tolerance_inr

    def reconcile(
        self,
        breakdowns: list[ChargeBreakdown],
        contract_notes: list[ContractNote],
        *,
        include_unmatched_engine_trades: bool = False,
    ) -> ReconciliationReport:
        by_trade: dict[str, ChargeBreakdown] = {b.trade_id: b for b in breakdowns}
        seen_trade_ids: set[str] = set()
        diffs: list[ReconciliationDiff] = []

        for note in contract_notes:
            for line in note.lines:
                seen_trade_ids.add(line.trade_id)
                engine = by_trade.get(line.trade_id)
                if engine is None:
                    diffs.append(
                        ReconciliationDiff(
                            trade_id=line.trade_id,
                            contract_note_id=note.contract_note_id,
                            status=ReconciliationStatus.MISSING_IN_ENGINE,
                            engine_total=None,
                            contract_note_total=line.total_charges,
                            total_difference=None,
                            notes=["Trade present in contract note but absent from engine run."],
                        )
                    )
                    continue

                if not engine.authoritative:
                    diffs.append(
                        ReconciliationDiff(
                            trade_id=line.trade_id,
                            contract_note_id=note.contract_note_id,
                            status=ReconciliationStatus.BLOCKED_MISSING_RATE,
                            engine_total=None,
                            contract_note_total=line.total_charges,
                            total_difference=None,
                            notes=[
                                f"Engine total blocked due to missing rate(s): {', '.join(engine.missing_components)}"
                            ],
                        )
                    )
                    continue

                variances: list[ComponentVariance] = []
                any_nonzero = False
                any_outside_tol = False
                notes: list[str] = []

                for comp in RECONCILED_COMPONENTS:
                    eng_val: Decimal | None = getattr(engine, comp)
                    cn_val: Decimal | None = getattr(line, comp)
                    if cn_val is None:
                        # Contract note omitted component; preserve missing value rather than coercing to 0
                        variances.append(
                            ComponentVariance(
                                component=comp,
                                engine_amount=eng_val,
                                contract_note_amount=None,
                                difference=None,
                                within_tolerance=True,
                            )
                        )
                        continue
                    assert eng_val is not None
                    diff = cn_val - eng_val
                    tol = self._stt_tolerance if comp == "stt" else self._tolerance
                    within = abs(diff) <= tol
                    if diff != Decimal("0"):
                        any_nonzero = True
                    if not within:
                        any_outside_tol = True
                        notes.append(
                            f"{comp} variance {format(diff, '+f')} INR exceeds tolerance {format(tol, 'f')} INR"
                        )
                    variances.append(
                        ComponentVariance(
                            component=comp,
                            engine_amount=eng_val,
                            contract_note_amount=cn_val,
                            difference=diff,
                            within_tolerance=within,
                        )
                    )

                assert engine.total_charges is not None
                total_diff = (
                    line.total_charges - engine.total_charges
                    if line.total_charges is not None
                    else None
                )
                if (
                    total_diff is not None
                    and abs(total_diff) > self._tolerance
                    and not any_outside_tol
                ):
                    # Total can drift beyond line tolerance if STT rounding tolerance was used
                    if abs(total_diff) > (self._tolerance + self._stt_tolerance):
                        any_outside_tol = True
                        notes.append(
                            f"Total variance {format(total_diff, '+f')} INR exceeds combined tolerance"
                        )
                    elif total_diff != Decimal("0"):
                        any_nonzero = True

                if any_outside_tol:
                    status = ReconciliationStatus.DISCREPANCY
                elif any_nonzero:
                    status = ReconciliationStatus.WITHIN_TOLERANCE
                else:
                    status = ReconciliationStatus.MATCHED

                diffs.append(
                    ReconciliationDiff(
                        trade_id=line.trade_id,
                        contract_note_id=note.contract_note_id,
                        status=status,
                        engine_total=engine.total_charges,
                        contract_note_total=line.total_charges,
                        total_difference=total_diff,
                        component_variances=variances,
                        notes=notes,
                    )
                )

        if include_unmatched_engine_trades:
            for trade_id, engine in sorted(by_trade.items()):
                if trade_id not in seen_trade_ids:
                    diffs.append(
                        ReconciliationDiff(
                            trade_id=trade_id,
                            contract_note_id=None,
                            status=ReconciliationStatus.MISSING_IN_CONTRACT_NOTE,
                            engine_total=engine.total_charges,
                            contract_note_total=None,
                            total_difference=None,
                            notes=[
                                "Trade computed by engine but not found in supplied contract notes."
                            ],
                        )
                    )

        recon_hash = hashlib.sha256(
            ",".join(sorted(d.trade_id for d in diffs)).encode("utf-8")
        ).hexdigest()[:16]

        return ReconciliationReport(
            reconciliation_id=f"rec-{recon_hash}",
            tolerance_inr=self._tolerance,
            stt_tolerance_inr=self._stt_tolerance,
            total_lines_compared=len(diffs),
            matched_count=sum(1 for d in diffs if d.status == ReconciliationStatus.MATCHED),
            within_tolerance_count=sum(
                1 for d in diffs if d.status == ReconciliationStatus.WITHIN_TOLERANCE
            ),
            discrepancy_count=sum(1 for d in diffs if d.status == ReconciliationStatus.DISCREPANCY),
            missing_count=sum(
                1
                for d in diffs
                if d.status
                in (
                    ReconciliationStatus.MISSING_IN_ENGINE,
                    ReconciliationStatus.MISSING_IN_CONTRACT_NOTE,
                )
            ),
            blocked_count=sum(
                1 for d in diffs if d.status == ReconciliationStatus.BLOCKED_MISSING_RATE
            ),
            diffs=diffs,
        )

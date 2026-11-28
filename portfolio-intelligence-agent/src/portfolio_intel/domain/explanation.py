"""M4: Evidence-bound explanation synthesis and grounding verification."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Protocol

from portfolio_intel.domain.models import (
    ConfidenceLevel,
    CoverageStatus,
    EvidenceFact,
    Explanation,
    ExplanationClaim,
    ExposureBreakdown,
    ensure_utc,
    format_ist,
)
from portfolio_intel.errors import ErrorCode, ExplanationGroundingError

PROHIBITED_ADVICE_PATTERNS = (
    re.compile(r"\b(should\s+buy|recommend\s+buying|buy\s+more)\b", re.IGNORECASE),
    re.compile(r"\b(should\s+sell|recommend\s+selling|sell\s+now)\b", re.IGNORECASE),
    re.compile(r"\b(guaranteed\s+returns?|risk[\-\s]free\s+profit)\b", re.IGNORECASE),
    re.compile(r"\b(place\s+an?\s+order|execute\s+trade)\b", re.IGNORECASE),
)

INR_NUMBER_PATTERN = re.compile(r"INR\s+(-?[0-9]+(?:\.[0-9]+)?)")

STANDARD_DISCLAIMER = (
    "Read-only informational summary computed strictly from normalized snapshots and "
    "market quotes. Not investment advice, portfolio management, or a trade recommendation."
)


def extract_evidence_facts(exposure: ExposureBreakdown) -> tuple[EvidenceFact, ...]:
    """Derive a complete, immutable catalog of atomic evidence facts from ExposureBreakdown."""
    facts: list[EvidenceFact] = [
        EvidenceFact(
            fact_id="FACT-COV-001",
            category="coverage",
            label="Broker account coverage",
            value=f"{exposure.available_accounts}/{exposure.expected_accounts}",
            unit="accounts",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-COV-002",
            category="coverage",
            label="Coverage status",
            value=exposure.coverage_status.value,
            unit="status",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-EQ-001",
            category="capital",
            label="Total valued equity holdings",
            value=str(exposure.total_equity_holdings_inr),
            unit="INR",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-FREE-001",
            category="capital",
            label="Free equity holdings",
            value=str(exposure.total_free_equity_inr),
            unit="INR",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-PLEDGED-001",
            category="capital",
            label="Pledged equity holdings",
            value=str(exposure.total_pledged_equity_inr),
            unit="INR",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-CASH-001",
            category="capital",
            label="Available cash balance",
            value=str(exposure.total_available_cash_inr),
            unit="INR",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-CASH-002",
            category="capital",
            label="Total cash plus equity holdings",
            value=str(exposure.total_cash_and_equity_inr),
            unit="INR",
            source_scope="portfolio",
        ),
        EvidenceFact(
            fact_id="FACT-FO-001",
            category="derivatives",
            label="Open derivatives gross notional",
            value=str(exposure.total_derivatives_gross_notional_inr),
            unit="INR",
            source_scope="derivatives",
        ),
        EvidenceFact(
            fact_id="FACT-FO-002",
            category="derivatives",
            label="Open derivatives net notional",
            value=str(exposure.total_derivatives_net_notional_inr),
            unit="INR",
            source_scope="derivatives",
        ),
        EvidenceFact(
            fact_id="FACT-FO-003",
            category="derivatives",
            label="Open derivatives contract count",
            value=str(len(exposure.derivative_positions)),
            unit="contracts",
            source_scope="derivatives",
        ),
        EvidenceFact(
            fact_id="FACT-PNL-001",
            category="pnl",
            label="Known-cost unrealized P&L",
            value=str(exposure.pnl_summary.known_unrealized_pnl_inr),
            unit="INR",
            source_scope="pnl",
        ),
        EvidenceFact(
            fact_id="FACT-PNL-002",
            category="pnl",
            label="Known cost basis total",
            value=str(exposure.pnl_summary.known_cost_basis_inr),
            unit="INR",
            source_scope="pnl",
        ),
        EvidenceFact(
            fact_id="FACT-PNL-003",
            category="pnl",
            label="Holdings with missing or partial cost basis",
            value=str(
                exposure.pnl_summary.holdings_with_missing_cost
                + exposure.pnl_summary.holdings_with_partial_cost
            ),
            unit="holdings",
            source_scope="pnl",
        ),
        EvidenceFact(
            fact_id="FACT-OVLP-001",
            category="overlap",
            label="Overlapping securities across accounts",
            value=str(len(exposure.holdings_overlap)),
            unit="securities",
            source_scope="overlap",
        ),
    ]

    if exposure.pnl_summary.known_unrealized_pnl_pct is not None:
        facts.append(
            EvidenceFact(
                fact_id="FACT-PNL-004",
                category="pnl",
                label="Known-cost unrealized P&L percentage",
                value=str(exposure.pnl_summary.known_unrealized_pnl_pct),
                unit="%",
                source_scope="pnl",
            )
        )

    if exposure.pnl_summary.pnl_value_coverage_pct is not None:
        facts.append(
            EvidenceFact(
                fact_id="FACT-PNL-005",
                category="pnl",
                label="Equity value covered by known cost basis",
                value=str(exposure.pnl_summary.pnl_value_coverage_pct),
                unit="%",
                source_scope="pnl",
            )
        )

    if exposure.concentration.top_1_symbol is not None:
        facts.append(
            EvidenceFact(
                fact_id="FACT-CONC-001",
                category="concentration",
                label="Top holding",
                value=(
                    f"{exposure.concentration.top_1_symbol} "
                    f"({exposure.concentration.top_1_isin}) at "
                    f"{exposure.concentration.top_1_weight_pct}%"
                ),
                unit="weight",
                source_scope="concentration",
            )
        )
    if exposure.concentration.hhi is not None:
        facts.append(
            EvidenceFact(
                fact_id="FACT-CONC-002",
                category="concentration",
                label="Herfindahl-Hirschman Index (0-10000)",
                value=str(exposure.concentration.hhi),
                unit="HHI",
                source_scope="concentration",
            )
        )

    if exposure.allocation_by_sector:
        top_sector = exposure.allocation_by_sector[0]
        facts.append(
            EvidenceFact(
                fact_id="FACT-SEC-001",
                category="sector",
                label="Largest equity sector",
                value=(
                    f"{top_sector.label} at {top_sector.weight_pct}% "
                    f"(INR {top_sector.market_value_inr})"
                ),
                unit="sector",
                source_scope="sector",
            )
        )

    for idx, ov in enumerate(exposure.holdings_overlap, start=1):
        facts.append(
            EvidenceFact(
                fact_id=f"FACT-OVLP-ITEM-{idx:02d}",
                category="overlap",
                label=f"Overlap for {ov.primary_symbol} ({ov.isin})",
                value=(
                    f"{ov.total_quantity} shares across {ov.account_count} accounts "
                    f"({', '.join(ov.accounts)})"
                ),
                unit="shares",
                source_scope=ov.isin,
            )
        )

    return tuple(facts)


class ExplanationProvider(Protocol):
    """Protocol for offline deterministic or structured LLM explanation generators."""

    name: str

    def generate(
        self,
        exposure: ExposureBreakdown,
        facts: tuple[EvidenceFact, ...],
        *,
        generated_at: datetime,
    ) -> Explanation: ...


class DeterministicExplanationProvider:
    """Offline, zero-hallucination evidence-bound explanation builder."""

    name = "deterministic"

    def generate(
        self,
        exposure: ExposureBreakdown,
        facts: tuple[EvidenceFact, ...],
        *,
        generated_at: datetime,
    ) -> Explanation:
        gen_utc = ensure_utc(generated_at)
        fact_ids = {f.fact_id for f in facts}
        claims: list[ExplanationClaim] = []
        paragraphs: list[str] = []

        # Claim 1: Coverage & partial status
        if exposure.coverage_status is CoverageStatus.COMPLETE:
            cov_stmt = (
                f"Consolidated view covers {exposure.available_accounts}/"
                f"{exposure.expected_accounts} brokerage accounts with COMPLETE coverage "
                f"as of {exposure.as_of_ist}."
            )
            cov_conf = ConfidenceLevel.HIGH
        else:
            missing_list = ", ".join(exposure.unavailable_accounts) or "partial records"
            cov_stmt = (
                f"Consolidated view is {exposure.coverage_status.value}: "
                f"{exposure.available_accounts}/{exposure.expected_accounts} brokerage accounts "
                f"are available (unavailable: {missing_list})."
            )
            cov_conf = ConfidenceLevel.LOW
        claims.append(
            ExplanationClaim(
                claim_id="CLM-001",
                category="coverage",
                statement=cov_stmt,
                evidence_fact_ids=("FACT-COV-001", "FACT-COV-002"),
                confidence=cov_conf,
            )
        )
        paragraphs.append(cov_stmt)

        # Claim 2: Capital separation (free vs pledged vs cash)
        cap_stmt = (
            f"Total valued equity holdings are INR {exposure.total_equity_holdings_inr}, "
            f"comprising INR {exposure.total_free_equity_inr} in free shares and "
            f"INR {exposure.total_pledged_equity_inr} in pledged holdings. "
            f"Available cash across reporting accounts is INR {exposure.total_available_cash_inr} "
            f"(combined cash + equity: INR {exposure.total_cash_and_equity_inr})."
        )
        claims.append(
            ExplanationClaim(
                claim_id="CLM-002",
                category="capital",
                statement=cap_stmt,
                evidence_fact_ids=(
                    "FACT-EQ-001",
                    "FACT-FREE-001",
                    "FACT-PLEDGED-001",
                    "FACT-CASH-001",
                    "FACT-CASH-002",
                ),
                confidence=cov_conf,
            )
        )
        paragraphs.append(cap_stmt)

        # Claim 3: Derivatives separation
        if exposure.derivative_positions:
            fo_stmt = (
                f"Open derivatives consist of {len(exposure.derivative_positions)} contract(s) "
                f"with gross notional INR {exposure.total_derivatives_gross_notional_inr} and "
                f"net notional INR {exposure.total_derivatives_net_notional_inr}, kept strictly "
                "separate from cash equity holdings and cash balances."
            )
        else:
            fo_stmt = (
                "No open derivatives positions were reported across available accounts "
                f"(gross notional INR {exposure.total_derivatives_gross_notional_inr})."
            )
        claims.append(
            ExplanationClaim(
                claim_id="CLM-003",
                category="derivatives",
                statement=fo_stmt,
                evidence_fact_ids=("FACT-FO-001", "FACT-FO-002", "FACT-FO-003"),
                confidence=cov_conf,
            )
        )
        paragraphs.append(fo_stmt)

        # Claim 4: Holdings overlap across brokers
        if exposure.holdings_overlap:
            overlap_names = "; ".join(
                f"{o.primary_symbol} ({o.isin}) across {o.account_count} accounts "
                f"({', '.join(o.accounts)})"
                for o in exposure.holdings_overlap
            )
            ovlp_stmt = (
                f"Holdings overlap detected in {len(exposure.holdings_overlap)} "
                f"security/securities merged by valid ISIN: {overlap_names}."
            )
            ovlp_refs = ["FACT-OVLP-001"] + [
                f"FACT-OVLP-ITEM-{idx:02d}"
                for idx in range(1, len(exposure.holdings_overlap) + 1)
                if f"FACT-OVLP-ITEM-{idx:02d}" in fact_ids
            ]
        else:
            ovlp_stmt = (
                "No cross-account ISIN holdings overlap was detected across available accounts."
            )
            ovlp_refs = ["FACT-OVLP-001"]
        claims.append(
            ExplanationClaim(
                claim_id="CLM-004",
                category="overlap",
                statement=ovlp_stmt,
                evidence_fact_ids=tuple(ovlp_refs),
                confidence=cov_conf,
            )
        )
        paragraphs.append(ovlp_stmt)

        # Claim 5: Concentration & largest sector
        conc_refs: list[str] = []
        conc_parts: list[str] = []
        if exposure.concentration.top_1_symbol is not None and "FACT-CONC-001" in fact_ids:
            conc_parts.append(
                f"Largest single-stock exposure is {exposure.concentration.top_1_symbol} "
                f"({exposure.concentration.top_1_isin}) at "
                f"{exposure.concentration.top_1_weight_pct}% of valued equity"
            )
            conc_refs.append("FACT-CONC-001")
        if exposure.concentration.hhi is not None and "FACT-CONC-002" in fact_ids:
            conc_parts.append(f"equity HHI is {exposure.concentration.hhi}")
            conc_refs.append("FACT-CONC-002")
        if exposure.allocation_by_sector and "FACT-SEC-001" in fact_ids:
            top_sec = exposure.allocation_by_sector[0]
            conc_parts.append(
                f"largest sector is {top_sec.label} at {top_sec.weight_pct}% "
                f"(INR {top_sec.market_value_inr})"
            )
            conc_refs.append("FACT-SEC-001")

        if conc_parts:
            conc_stmt = "; ".join(conc_parts) + "."
            claims.append(
                ExplanationClaim(
                    claim_id="CLM-005",
                    category="concentration",
                    statement=conc_stmt,
                    evidence_fact_ids=tuple(conc_refs),
                    confidence=cov_conf,
                )
            )
            paragraphs.append(conc_stmt)

        # Claim 6: P&L where cost basis is known + explicit missing cost basis disclosure
        pnl = exposure.pnl_summary
        pnl_refs = ["FACT-PNL-001", "FACT-PNL-002", "FACT-PNL-003"]
        pct_clause = ""
        if pnl.known_unrealized_pnl_pct is not None and "FACT-PNL-004" in fact_ids:
            pct_clause = f" ({pnl.known_unrealized_pnl_pct}%)"
            pnl_refs.append("FACT-PNL-004")
        cov_clause = ""
        if pnl.pnl_value_coverage_pct is not None and "FACT-PNL-005" in fact_ids:
            cov_clause = f" covering {pnl.pnl_value_coverage_pct}% of valued equity"
            pnl_refs.append("FACT-PNL-005")

        missing_count = pnl.holdings_with_missing_cost + pnl.holdings_with_partial_cost
        if missing_count > 0:
            pnl_stmt = (
                f"Unrealized P&L on known-cost lots is INR {pnl.known_unrealized_pnl_inr}"
                f"{pct_clause} against known cost basis INR {pnl.known_cost_basis_inr}"
                f"{cov_clause}. {missing_count} holding(s) "
                f"({', '.join(pnl.missing_cost_basis_isins)}) "
                "have missing or partial cost basis and are excluded from P&L rather than "
                "coerced to zero."
            )
            pnl_conf = ConfidenceLevel.MEDIUM
        else:
            pnl_stmt = (
                f"Unrealized P&L across all valued holdings is INR {pnl.known_unrealized_pnl_inr}"
                f"{pct_clause} on cost basis INR {pnl.known_cost_basis_inr}{cov_clause}."
            )
            pnl_conf = cov_conf

        claims.append(
            ExplanationClaim(
                claim_id="CLM-006",
                category="pnl",
                statement=pnl_stmt,
                evidence_fact_ids=tuple(pnl_refs),
                confidence=pnl_conf,
            )
        )
        paragraphs.append(pnl_stmt)

        headline = (
            f"Consolidated {exposure.coverage_status.value} portfolio across "
            f"{exposure.available_accounts}/{exposure.expected_accounts} accounts: "
            f"INR {exposure.total_equity_holdings_inr} equity + "
            f"INR {exposure.total_available_cash_inr} cash"
        )

        return Explanation(
            explanation_id=f"exp:{exposure.breakdown_id}",
            generated_at=gen_utc,
            generated_at_ist=format_ist(gen_utc),
            provider=self.name,
            coverage_status=exposure.coverage_status,
            headline=headline,
            summary_paragraphs=tuple(paragraphs),
            claims=tuple(claims),
            evidence_facts=facts,
            data_gaps=exposure.data_gaps,
            grounded_verified=False,
            disclaimer=STANDARD_DISCLAIMER,
        )


def verify_explanation_grounding(
    explanation: Explanation,
    exposure: ExposureBreakdown,
) -> Explanation:
    """Strictly verify that an explanation is evidence-bound, gap-complete, and advice-free.

    Raises ``ExplanationGroundingError`` (fail-closed) if any claim references missing facts,
    invents INR figures not present in cited facts, omits critical data gaps, or contains
    prohibited trade/investment advice.
    """
    facts_by_id = {f.fact_id: f for f in explanation.evidence_facts}
    if not explanation.claims:
        raise ExplanationGroundingError(
            ErrorCode.EXPLANATION_UNGROUNDED,
            "Explanation contains no structured evidence-bound claims.",
        )

    for claim in explanation.claims:
        if not claim.evidence_fact_ids:
            raise ExplanationGroundingError(
                ErrorCode.EXPLANATION_UNGROUNDED,
                f"Claim {claim.claim_id} has no cited evidence_fact_ids.",
            )
        missing_refs = [fid for fid in claim.evidence_fact_ids if fid not in facts_by_id]
        if missing_refs:
            raise ExplanationGroundingError(
                ErrorCode.EXPLANATION_UNGROUNDED,
                f"Claim {claim.claim_id} cites unknown evidence facts: {missing_refs}.",
            )

        for pattern in PROHIBITED_ADVICE_PATTERNS:
            if pattern.search(claim.statement):
                raise ExplanationGroundingError(
                    ErrorCode.EXPLANATION_UNGROUNDED,
                    f"Claim {claim.claim_id} contains prohibited investment/trade advice.",
                )

        # Verify every INR numeric figure in the claim matches one of its cited evidence facts
        cited_values = " ".join(facts_by_id[fid].value for fid in claim.evidence_fact_ids)
        for match in INR_NUMBER_PATTERN.finditer(claim.statement):
            cited_num = match.group(1)
            if cited_num not in cited_values:
                raise ExplanationGroundingError(
                    ErrorCode.EXPLANATION_UNGROUNDED,
                    f"Claim {claim.claim_id} states 'INR {cited_num}' which is not present "
                    f"in its cited facts {claim.evidence_fact_ids}.",
                )

    for para in explanation.summary_paragraphs:
        for pattern in PROHIBITED_ADVICE_PATTERNS:
            if pattern.search(para):
                raise ExplanationGroundingError(
                    ErrorCode.EXPLANATION_UNGROUNDED,
                    "Explanation summary contains prohibited investment/trade advice.",
                )

    # Ensure all exposure data gaps are surfaced verbatim
    expected_gap_ids = {g.gap_id for g in exposure.data_gaps}
    surfaced_gap_ids = {g.gap_id for g in explanation.data_gaps}
    if not expected_gap_ids.issubset(surfaced_gap_ids):
        missing_gaps = sorted(expected_gap_ids - surfaced_gap_ids)
        raise ExplanationGroundingError(
            ErrorCode.EXPLANATION_UNGROUNDED,
            f"Explanation omitted required data gaps: {missing_gaps}.",
        )

    if exposure.coverage_status != explanation.coverage_status:
        raise ExplanationGroundingError(
            ErrorCode.EXPLANATION_UNGROUNDED,
            "Explanation coverage_status does not match ExposureBreakdown coverage_status.",
        )

    return explanation.model_copy(update={"grounded_verified": True})


def generate_verified_explanation(
    exposure: ExposureBreakdown,
    *,
    generated_at: datetime,
    provider: ExplanationProvider | None = None,
) -> Explanation:
    """Extract facts, generate an explanation, and enforce grounding verification."""
    facts = extract_evidence_facts(exposure)
    active_provider: ExplanationProvider = provider or DeterministicExplanationProvider()
    draft = active_provider.generate(exposure, facts, generated_at=generated_at)
    return verify_explanation_grounding(draft, exposure)

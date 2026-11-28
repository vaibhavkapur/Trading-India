"""Unit tests for ISIN validation, normalization, grounding verification, and redaction."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.config import Settings
from portfolio_intel.domain.explanation import (
    DeterministicExplanationProvider,
    extract_evidence_facts,
    verify_explanation_grounding,
)
from portfolio_intel.domain.isin import compute_isin_check_digit, is_valid_isin, make_synthetic_isin
from portfolio_intel.domain.models import ConfidenceLevel, ExplanationClaim
from portfolio_intel.domain.normalization import normalize_account_snapshot
from portfolio_intel.errors import (
    CapabilityError,
    ErrorCode,
    ExplanationGroundingError,
    ValidationError,
)
from portfolio_intel.observability import redact_value
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = PROJECT_ROOT / "fixtures"


def test_isin_validation_and_checksum() -> None:
    syn = make_synthetic_isin("INE901SYN01")
    assert syn == "INE901SYN016"
    assert is_valid_isin(syn)
    assert not is_valid_isin("INE901SYN017")  # bad check digit
    assert not is_valid_isin("INVALID")
    assert not is_valid_isin(None)
    assert compute_isin_check_digit("INE902SYN01") == "4"


def test_normalization_preserves_missing_cost_as_none() -> None:
    raw = {
        "schema_version": "pia.account_snapshot.v1",
        "snapshot_id": "snap-test-1",
        "broker": "groww",
        "account_alias": "gr-unit",
        "available": True,
        "status": "OK",
        "effective_date": "2026-11-27",
        "as_of": "2026-11-27T09:29:00Z",
        "observed_at": "2026-11-27T09:29:01Z",
        "holdings": [
            {
                "holding_id": "h-1",
                "raw_instrument_id": "NSE:EQ:SYNPHAR",
                "symbol": "SYNPHAR",
                "venue": "NSE",
                "isin": "INE904SYN010",
                "free_quantity": "25",
                "pledged_quantity": "5",
                "average_cost_inr": None,
            }
        ],
        "positions": [],
        "cash": {"available_cash_inr": "1000.00"},
    }
    snap = normalize_account_snapshot(raw, ingested_at=datetime(2026, 11, 27, 9, 30, tzinfo=UTC))
    assert len(snap.holdings) == 1
    assert snap.holdings[0].average_cost_inr is None
    assert snap.holdings[0].free_quantity == Decimal("25")
    assert snap.holdings[0].pledged_quantity == Decimal("5")


def test_normalization_rejects_bad_schema_and_derivatives_in_holdings() -> None:
    now = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    with pytest.raises(ValidationError) as exc_info:
        normalize_account_snapshot({"schema_version": "wrong.v9"}, ingested_at=now)
    assert exc_info.value.code == ErrorCode.SCHEMA_VERSION_MISMATCH

    bad_deriv = {
        "schema_version": "pia.account_snapshot.v1",
        "snapshot_id": "snap-bad-deriv",
        "broker": "zerodha",
        "account_alias": "zr-unit",
        "effective_date": "2026-11-27",
        "observed_at": "2026-11-27T09:29:00Z",
        "holdings": [
            {
                "holding_id": "h-bad",
                "raw_instrument_id": "NFO:FUT:SYN50:2026-12-29",
                "symbol": "SYN5026DECFUT",
                "venue": "NFO",
                "instrument_type": "FUTURE",
                "free_quantity": "50",
                "pledged_quantity": "0",
            }
        ],
    }
    with pytest.raises(ValidationError) as exc_info2:
        normalize_account_snapshot(bad_deriv, ingested_at=now)
    assert exc_info2.value.code == ErrorCode.INVALID_INPUT


def test_settings_forbids_live_execution_and_unconsented_live_read() -> None:
    with pytest.raises(CapabilityError) as exc_live:
        Settings(trading_mode="live_execution").validate()
    assert exc_live.value.code == ErrorCode.WRITE_OPERATION_DENIED

    with pytest.raises(CapabilityError) as exc_consent:
        Settings(trading_mode="live_read_only", live_consent_granted=False).validate()
    assert exc_consent.value.code == ErrorCode.PERMISSION_DENIED


def test_explanation_grounding_rejects_hallucinated_number_and_advice() -> None:
    settings = Settings(fixture_dir=FIXTURE_DIR)
    svc = PortfolioIntelligenceService(
        settings=settings, adapter=FixturePortfolioAdapter(FIXTURE_DIR)
    )
    rep = svc.generate_report(scenario="baseline")
    facts = extract_evidence_facts(rep.exposure)
    base_expl = DeterministicExplanationProvider().generate(
        rep.exposure, facts, generated_at=datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    )

    # Inject a hallucinated INR number not backed by cited facts
    bad_claim = ExplanationClaim(
        claim_id="CLM-HALLUC",
        category="capital",
        statement="Total equity is INR 9999999.00 across accounts.",
        evidence_fact_ids=("FACT-EQ-001",),
        confidence=ConfidenceLevel.HIGH,
    )
    tampered = base_expl.model_copy(update={"claims": (*base_expl.claims, bad_claim)})
    with pytest.raises(ExplanationGroundingError) as exc_halluc:
        verify_explanation_grounding(tampered, rep.exposure)
    assert exc_halluc.value.code == ErrorCode.EXPLANATION_UNGROUNDED

    # Inject prohibited trade recommendation
    advice_claim = ExplanationClaim(
        claim_id="CLM-ADVICE",
        category="capital",
        statement="You should buy more SYNBANK for guaranteed returns.",
        evidence_fact_ids=("FACT-EQ-001",),
        confidence=ConfidenceLevel.HIGH,
    )
    tampered_adv = base_expl.model_copy(update={"claims": (*base_expl.claims, advice_claim)})
    with pytest.raises(ExplanationGroundingError) as exc_adv:
        verify_explanation_grounding(tampered_adv, rep.exposure)
    assert exc_adv.value.code == ErrorCode.EXPLANATION_UNGROUNDED


def test_log_redaction_strips_tokens_client_ids_and_pans() -> None:
    synthetic_pan = "".join(["ABCDE", "1234", "F"])
    raw = {
        "authorization": "Bearer super-secret-token-12345",
        "client_id": "ZR998877",
        "note": f"User {synthetic_pan} emailed test@example.com with Bearer liveTok987654",
        "safe_alias": "zr-demo",
    }
    cleaned = redact_value(raw)
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["client_id"] == "[REDACTED]"
    assert synthetic_pan not in cleaned["note"]
    assert "test@example.com" not in cleaned["note"]
    assert "liveTok987654" not in cleaned["note"]
    assert cleaned["safe_alias"] == "zr-demo"

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from research_agent.domain.ids import parse_timestamp
from research_agent.domain.models import (
    BriefRequest,
    Evidence,
    FinancialFact,
    ManifestEntry,
    PeriodRef,
    ResearchBrief,
    ResearchClaim,
)
from research_agent.domain.periods import Period

PERIOD = PeriodRef.of(Period("quarter", date(2025, 3, 31)))
AS_OF = datetime(2025, 6, 30, 12, 30, tzinfo=timezone.utc)
HASH = "sha256:" + "a" * 64


def claim(**overrides: Any) -> ResearchClaim:
    fields: dict[str, Any] = {
        "claim_id": "c1",
        "kind": "reported",
        "status": "supported",
        "statement": "Net profit was ₹1",
        "metric": "net_profit",
        "basis": "consolidated",
        "period": PERIOD,
        "value": Decimal(1),
        "unit": "INR",
        "evidence_ids": ["ev_1"],
    }
    fields.update(overrides)
    return ResearchClaim(**fields)


def evidence(evidence_id: str = "ev_1", version_id: str = "doc@1") -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        kind="passage",
        version_id=version_id,
        document_id="doc",
        revision=1,
        source_id="fixture-nse-filings",
        source_url="https://nse-filings.example/corporate/doc.html",
        title="Doc",
        published_at=AS_OF - timedelta(days=1),
        hash=HASH,
        start=0,
        end=5,
        quote="quote",
    )


def brief(**overrides: Any) -> ResearchBrief:
    fields: dict[str, Any] = {
        "brief_id": "brf_x",
        "mode": "fixture",
        "request": {
            "issuer_id": "iss-zenfix",
            "as_of": AS_OF,
            "periods": [PERIOD],
            "basis": "consolidated",
            "metrics": ["net_profit"],
            "topics": [],
        },
        "issuer": {"issuer_id": "iss-zenfix", "name": "Zentara"},
        "claims": [claim()],
        "flags": [],
        "evidence": {"ev_1": evidence()},
        "documents": [
            {
                "version_id": "doc@1",
                "role": "current",
                "kind": "financial_results",
                "title": "Doc",
                "source_url": "https://nse-filings.example/corporate/doc.html",
                "published_at": AS_OF - timedelta(days=1),
                "hash": HASH,
            }
        ],
        "disclaimer": "synthetic",
    }
    fields.update(overrides)
    return ResearchBrief.model_validate(fields)


def test_a_numeric_claim_without_evidence_cannot_be_constructed() -> None:
    with pytest.raises(ValidationError, match="must cite at least one evidence item"):
        claim(evidence_ids=[])


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "missing", "reason": "no_evidence"},  # a value on a claim that is not supported
        {"status": "contradiction"},
        {"unit": None},
        {"value": None},  # supported without its value
        {"status": "missing", "value": None, "unit": None, "evidence_ids": []},  # missing without a reason
        {"status": "contradiction", "value": None, "observations": []},  # contradiction without both sides
        {"evidence_ids": ["ev_1", "ev_1"]},
    ],
)
def test_claim_invariants(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        claim(**overrides)


def test_an_observation_must_be_cited_by_its_claim() -> None:
    observation = {
        "value": Decimal(1),
        "unit": "INR",
        "reported_text": "1",
        "reported_scale": "unit",
        "version_id": "doc@1",
        "fact_id": "fact_1",
        "evidence_id": "ev_other",
    }
    with pytest.raises(ValidationError, match="every observation must be cited"):
        claim(observations=[observation])


def test_amounts_reject_floats_and_serialise_as_exact_strings() -> None:
    with pytest.raises(ValidationError, match="never float"):
        claim(value=1.1)
    exact = claim(value=Decimal("51160803000.00"))
    assert exact.model_dump(mode="json")["value"] == "51160803000"
    assert ResearchClaim.model_validate_json(exact.model_dump_json()).value == Decimal("51160803000")


def test_a_brief_cannot_contain_a_document_published_after_its_as_of() -> None:
    assert brief().documents[0].version_id == "doc@1"
    late = brief().documents[0].model_copy(update={"published_at": AS_OF + timedelta(seconds=1)})
    with pytest.raises(ValidationError, match="published after the as_of instant"):
        brief(documents=[late])


def test_a_brief_must_include_every_cited_evidence_item() -> None:
    with pytest.raises(ValidationError, match="cited evidence is not included"):
        brief(evidence={})
    with pytest.raises(ValidationError, match="outside this brief"):
        brief(evidence={"ev_1": evidence(version_id="other@1")})
    with pytest.raises(ValidationError, match="does not match"):
        brief(evidence={"ev_1": evidence(evidence_id="ev_2")})


def test_a_fact_has_a_value_or_a_reason_never_both() -> None:
    fields: dict[str, Any] = {
        "fact_id": "fact_1",
        "issuer_id": "iss-zenfix",
        "version_id": "doc@1",
        "metric": "net_profit",
        "basis": "consolidated",
        "period": PERIOD,
        "unit": "INR",
        "reported_text": "-",
        "reported_scale": "lakh",
        "evidence_id": "ev_1",
    }
    assert FinancialFact(**fields, missing_reason="not_reported").value is None
    with pytest.raises(ValidationError):
        FinancialFact(**fields)
    with pytest.raises(ValidationError):
        FinancialFact(
            **fields,
            value=Decimal(0),
            reported_value=Decimal(0),
            precision=Decimal(1),
            missing_reason="not_reported",
        )
    with pytest.raises(ValidationError):
        FinancialFact(**fields, value=Decimal(0))  # a value needs its reported value and precision


def manifest_entry(**overrides: Any) -> ManifestEntry:
    fields: dict[str, Any] = {
        "document_id": "doc-one",
        "revision": 1,
        "issuer_id": "iss-zenfix",
        "source_id": "fixture-nse-filings",
        "source_url": "https://nse-filings.example/corporate/doc.html",
        "kind": "financial_results",
        "title": "Doc",
        "published_at": "2025-05-21T17:40:00+05:30",
        "observed_at": "2025-05-21T17:55:00+05:30",
        "media_type": "text/html",
        "path": "documents/doc.html",
        "sha256": "a" * 64,
    }
    fields.update(overrides)
    return ManifestEntry.model_validate(fields)


@pytest.mark.parametrize(
    "overrides",
    [
        {"published_at": "2025-05-21T17:40:00"},  # naive timestamp
        {"observed_at": "2025-05-21T17:00:00+05:30"},  # observed before it was published
        {"sha256": None},
        {"path": None},
        {"revision": 2},  # a revision must name what it supersedes
        {"revision": 2, "supersedes": "doc-one@3"},
        {"supersedes": "doc-one@1"},  # a first revision supersedes nothing
        {"access": {"status": "unavailable"}},  # unavailable without a reason
        {"unexpected": 1},
        {"sha256": "A" * 64},
    ],
)
def test_manifest_entry_invariants(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        manifest_entry(**overrides)


def test_manifest_entry_accepts_a_revision_and_an_unavailable_document() -> None:
    assert manifest_entry(revision=2, supersedes="doc-one@1").supersedes == "doc-one@1"
    blocked = manifest_entry(path=None, sha256=None, access={"status": "unavailable", "reason": "http_403"})
    assert blocked.access.reason == "http_403"
    assert manifest_entry().published_at == datetime(2025, 5, 21, 12, 10, tzinfo=timezone.utc)


def test_brief_request_requires_an_explicit_offset_and_bounded_input() -> None:
    ok = BriefRequest(issuer="NSE:ZENFIX", as_of="2025-06-30T18:00:00+05:30", periods=["FY25"])
    assert ok.as_of == AS_OF
    assert ok.basis == "consolidated"
    for bad in (
        {"as_of": "2025-06-30T18:00:00"},
        {"periods": []},
        {"periods": ["FY25"] * 9},
        {"basis": "unknown"},
        {"issuer": ""},
        {"metrics": []},
    ):
        with pytest.raises(ValidationError):
            BriefRequest(
                **{"issuer": "NSE:ZENFIX", "as_of": "2025-06-30T18:00:00+05:30", "periods": ["FY25"], **bad}
            )


def test_timestamps_need_an_offset() -> None:
    assert parse_timestamp("2025-06-30T12:30:00Z") == AS_OF
    assert parse_timestamp("2025-06-30T18:00:00+05:30") == AS_OF
    with pytest.raises(ValueError):
        parse_timestamp("2025-06-30T18:00:00")

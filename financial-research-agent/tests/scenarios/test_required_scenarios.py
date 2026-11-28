"""The five scenarios plan.md requires, each asserted directly against the pipeline.

1. every numeric claim cites evidence
2. lakh/crore conversion exact
3. no future filing in historical report
4. restatement preserves prior version
5. inaccessible document is flagged rather than hallucinated
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from research_agent.container import Container
from research_agent.domain.ids import parse_timestamp
from research_agent.domain.models import BriefRequest, ResearchBrief, SearchRequest
from research_agent.services.render import citation_problems, render_markdown

from ..conftest import only

BEFORE = "2025-05-31T18:00:00+05:30"  # after the original FY2025 results, before the restatement
AFTER = "2025-06-30T18:00:00+05:30"  # after the restatement, before the FY2026 Q1 results
RESTATED = "zenfix-results-fy2025-q4@2"
ORIGINAL = "zenfix-results-fy2025-q4@1"
Q4, FY = "quarter:2025-03-31", "year:2025-03-31"


def build(box: Container, issuer: str, as_of: str, periods: list[str], **extra: Any) -> ResearchBrief:
    return box.briefs.build(BriefRequest(issuer=issuer, as_of=as_of, periods=periods, **extra))


def reported(brief: ResearchBrief, metric: str, period: str):
    return next(
        c for c in brief.claims if c.kind == "reported" and c.metric == metric and c.period.key == period
    )


def all_briefs(box: Container, golden: dict[str, Any]) -> list[ResearchBrief]:
    briefs = [box.briefs.build(BriefRequest.model_validate(s["request"])) for s in golden["briefs"]]
    briefs.append(
        build(
            box,
            "NSE:ZENFIX",
            AFTER,
            ["Q4 FY2024-25", "FY2024-25", "FY2023-24"],
            basis="standalone",
            metrics=["revenue_from_operations", "net_profit", "total_expenses", "eps_basic"],
            topics=["final dividend", "auditors opinion", "cryptocurrency holdings"],
        )
    )
    return briefs


# --- 1. every numeric claim cites evidence -----------------------------------------------------


def test_every_numeric_claim_cites_verifiable_evidence(corpus: Container, golden: dict[str, Any]) -> None:
    numeric = 0
    for brief in all_briefs(corpus, golden):
        for claim in brief.claims:
            if claim.value is None:
                continue
            numeric += 1
            assert claim.evidence_ids, claim.statement
            for evidence_id in claim.evidence_ids:
                item = brief.evidence[evidence_id]
                assert (
                    corpus.evidence.resolve(evidence_id, brief.request.as_of) == item
                )  # re-verified against the source hash
                assert item.published_at <= brief.request.as_of
            if claim.kind == "reported":
                assert claim.observations, claim.statement
                for observation in claim.observations:
                    assert observation.reported_text in brief.evidence[observation.evidence_id].quote
    assert numeric >= 40


def test_derived_figures_are_recomputable_from_their_cited_inputs(
    corpus: Container, golden: dict[str, Any]
) -> None:
    checked = 0
    for brief in all_briefs(corpus, golden):
        for claim in brief.claims:
            if claim.kind != "derived" or claim.value is None:
                continue
            first, second = claim.inputs
            assert set(first.evidence_ids) | set(second.evidence_ids) == set(claim.evidence_ids)
            ratio = (
                (first.value - second.value) / second.value
                if claim.metric.startswith("yoy_growth:")
                else first.value / second.value
            )
            assert claim.value == (ratio * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            assert claim.unit == "percent"
            checked += 1
    assert checked >= 6


def test_rendered_briefs_pass_the_citation_audit_and_the_audit_detects_removal(
    corpus: Container, golden: dict[str, Any]
) -> None:
    for brief in all_briefs(corpus, golden):
        markdown = render_markdown(brief)
        assert citation_problems(brief, markdown) == []
        assert "not investment advice" in markdown
    brief = build(corpus, "NSE:ZENFIX", AFTER, ["Q4 FY2024-25"])
    markdown = render_markdown(brief)
    row = next(line for line in markdown.splitlines() if line.startswith("| Net profit |"))
    stripped = markdown.replace(row, row.replace("[E", "(E"))
    assert citation_problems(brief, stripped), "a figure whose citation was removed must be reported"


def test_a_topic_with_no_matching_passage_is_reported_missing_not_invented(corpus: Container) -> None:
    brief = build(corpus, "NSE:ZENFIX", AFTER, ["FY2024-25"], topics=["cryptocurrency holdings"])
    (passage,) = [c for c in brief.claims if c.kind == "passage"]
    assert passage.status == "missing"
    assert passage.reason == "no_matching_passage"
    assert passage.evidence_ids == []


# --- 2. lakh/crore conversion exact ------------------------------------------------------------

SCALE = {"unit": 1, "thousand": 10**3, "lakh": 10**5, "million": 10**6, "crore": 10**7, "billion": 10**9}


def independent_rupees(reported_text: str, scale: str) -> Fraction:
    """Exact rational arithmetic that shares no code with the package under test."""
    text = reported_text.strip()
    negative = text.startswith("(") and text.endswith(")")
    return Fraction(text.strip("()").replace(",", "")) * SCALE[scale] * (-1 if negative else 1)


def test_every_stored_value_equals_its_printed_figure_times_the_declared_unit(
    corpus: Container, golden: dict[str, Any]
) -> None:
    documents = corpus.store.list_documents(None, parse_timestamp("2026-01-01T00:00:00Z"))
    facts = corpus.store.facts_for_versions([d.version_id for d in documents])
    valued = [f for f in facts if f.value is not None]
    scales = {f.reported_scale for f in valued if f.unit == "INR"}
    assert {"lakh", "crore"} <= scales
    for fact in valued:
        assert Fraction(fact.value) == independent_rupees(fact.reported_text, fact.reported_scale), (
            fact.fact_id
        )
    assert len(valued) >= 400

    expected = {
        (g["version_id"], g["table_index"], g["metric"], g["period"]): g["value"] for g in golden["facts"]
    }
    locators = {e: corpus.store.get_evidence(e).locator.table_index for e in {f.evidence_id for f in facts}}
    actual = {
        (f.version_id, locators[f.evidence_id], f.metric, f.period.key): (
            None if f.value is None else format(f.value, "f")
        )
        for f in facts
    }
    assert actual == expected


def test_the_same_figure_in_lakh_and_in_crore_reconciles_exactly(corpus: Container) -> None:
    brief = build(corpus, "NSE:ZENFIX", AFTER, ["FY2024-25"])
    revenue = reported(brief, "revenue_from_operations", FY)
    by_scale = {o.reported_scale: o for o in revenue.observations}
    assert by_scale["lakh"].reported_text == "5,11,608.03"
    assert by_scale["lakh"].value == Decimal("51160803000")
    assert by_scale["crore"].reported_text == "5,116.1"
    assert by_scale["crore"].value == Decimal("51161000000")
    assert revenue.status == "supported"
    assert revenue.value == Decimal("51160803000"), (
        "the more precise filing figure is stated, not the rounded one"
    )
    assert len(revenue.evidence_ids) == 2


def test_a_real_disagreement_is_a_contradiction_not_rounding(corpus: Container) -> None:
    brief = build(corpus, "NSE:ZENFIX", AFTER, ["FY2024-25"])
    profit = reported(brief, "net_profit", FY)
    assert profit.status == "contradiction"
    assert profit.value is None
    assert {o.value for o in profit.observations} == {Decimal("5326274000"), Decimal("5368000000")}
    assert any(f.code == "contradiction" and f.severity == "critical" for f in brief.flags)
    growth = next(c for c in brief.claims if c.metric == "yoy_growth:net_profit" and c.period.key == FY)
    assert growth.status == "missing", "nothing is derived from a contradicted input"


def test_values_without_a_declared_unit_are_withheld(corpus: Container) -> None:
    brief = build(corpus, "NSE:NILSAMP", AFTER, ["Q4 FY2024-25"], basis="standalone")
    assert {"unit_unknown", "basis_unknown", "number_unparseable"} <= {f.code for f in brief.flags}
    undeclared = [
        f for f in corpus.store.facts_for_versions(["nilsamp-results-fy2025-q4@1"]) if f.basis == "unknown"
    ]
    assert undeclared, "the table with an undeclared basis is still recorded"
    for claim in brief.claims:
        if claim.kind == "reported" and claim.value is not None:
            assert all(o.version_id == "nilsamp-results-fy2025-q4@1" for o in claim.observations)
            assert claim.basis == "standalone"


# --- 3. no future filing in historical report --------------------------------------------------


def test_no_brief_or_search_ever_uses_a_filing_published_after_its_as_of(corpus: Container) -> None:
    documents = corpus.store.list_documents("iss-zenfix", parse_timestamp("2026-01-01T00:00:00Z"))
    instants = sorted({d.published_at for d in documents})
    assert len(instants) >= 6
    checked = 0
    for published in instants:
        for as_of in (published - timedelta(microseconds=1), published, published + timedelta(days=3)):
            brief = corpus.briefs.build(
                BriefRequest(
                    issuer="iss-zenfix",
                    as_of=as_of,
                    periods=["Q1 FY2025-26", "Q4 FY2024-25", "FY2024-25", "FY2023-24"],
                    topics=["order book", "dividend"],
                )
            )
            assert all(d.published_at <= as_of for d in brief.documents)
            assert all(e.published_at <= as_of for e in brief.evidence.values())
            visible = {d.version_id for d in documents if d.published_at <= as_of}
            assert {d.version_id for d in brief.documents} <= visible
            hits = corpus.search.search(
                SearchRequest(query="record order book export contracts", as_of=as_of, k=20)
            ).hits
            assert all(h.evidence.published_at <= as_of for h in hits)
            checked += 1
    assert checked >= 18


def test_a_filing_becomes_visible_at_exactly_its_publication_instant(corpus: Container) -> None:
    published = corpus.store.get_document("zenfix-results-fy2026-q1@1").published_at
    just_before = corpus.briefs.build(
        BriefRequest(
            issuer="NSE:ZENFIX", as_of=published - timedelta(microseconds=1), periods=["Q1 FY2025-26"]
        )
    )
    assert all(c.value is None for c in just_before.claims)
    assert "zenfix-results-fy2026-q1@1" not in {d.version_id for d in just_before.documents}
    at = corpus.briefs.build(BriefRequest(issuer="NSE:ZENFIX", as_of=published, periods=["Q1 FY2025-26"]))
    assert reported(at, "revenue_from_operations", "quarter:2025-06-30").status == "supported"


def test_history_is_unchanged_by_documents_ingested_later(
    corpus: Container, empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    """A store that only ever saw the documents published by BEFORE answers exactly as the full store does."""

    def early_only(manifest: dict[str, Any]) -> None:
        only(
            manifest,
            "zenfix-results-fy2024-q4@1",
            "zenfix-bse-results-fy2024-q4@1",
            "zenfix-results-fy2025-q4@1",
            "zenfix-presentation-fy2025-q4@1",
        )

    empty_box.ingestion.ingest(corpus_copy(early_only))
    request = BriefRequest(
        issuer="NSE:ZENFIX",
        as_of=BEFORE,
        periods=["Q4 FY2024-25", "FY2024-25"],
        topics=["dividend", "tax expense"],
    )
    then, now = empty_box.briefs.build(request), corpus.briefs.build(request)
    assert now.brief_id == then.brief_id
    assert now == then


# --- 4. restatement preserves prior version ----------------------------------------------------


def test_restatement_supersedes_without_erasing_the_original(corpus: Container) -> None:
    before = build(corpus, "NSE:ZENFIX", BEFORE, ["Q4 FY2024-25"])
    after = build(corpus, "NSE:ZENFIX", AFTER, ["Q4 FY2024-25"])

    old, new = reported(before, "net_profit", Q4), reported(after, "net_profit", Q4)
    assert (old.status, old.value) == ("supported", Decimal("1443059000"))
    assert (new.status, new.value) == ("supported", Decimal("1401799000"))
    assert {o.version_id for o in old.observations} == {ORIGINAL}
    assert {o.version_id for o in new.observations} == {RESTATED}
    assert old.value - new.value == Decimal("41260000"), "the ₹412.60 lakh tax correction"

    assert not [f for f in before.flags if f.code == "restatement"]
    assert RESTATED not in {d.version_id for d in before.documents}

    roles = {d.version_id: d.role for d in after.documents}
    assert roles[RESTATED] == "current"
    assert roles[ORIGINAL] == "superseded"
    flag = next(
        f for f in after.flags if f.code == "restatement" and f.metric == "net_profit" and f.period == Q4
    )
    cited = {after.evidence[e].version_id for e in flag.evidence_ids}
    assert cited == {ORIGINAL, RESTATED}
    assert "14,430.59" in "".join(after.evidence[e].quote for e in flag.evidence_ids)

    unchanged = reported(after, "revenue_from_operations", Q4)
    assert unchanged.value == reported(before, "revenue_from_operations", Q4).value
    assert not [f for f in after.flags if f.code == "restatement" and f.metric == "revenue_from_operations"]


def test_both_revisions_remain_stored_with_their_own_hash_and_facts(corpus: Container) -> None:
    original, restated = corpus.store.get_document(ORIGINAL), corpus.store.get_document(RESTATED)
    assert original.status == restated.status == "available"
    assert restated.supersedes == ORIGINAL
    assert original.hash != restated.hash
    assert original.published_at < restated.published_at
    value = {
        version: next(
            f.value
            for f in corpus.store.facts_for_versions([version])
            if (f.metric, f.period.key, f.basis) == ("net_profit", Q4, "consolidated")
        )
        for version in (ORIGINAL, RESTATED)
    }
    assert value == {ORIGINAL: Decimal("1443059000"), RESTATED: Decimal("1401799000")}
    raw, _ = corpus.store.get_content(ORIGINAL)
    assert b"14,430.59" in raw


# --- 5. inaccessible document is flagged rather than hallucinated ------------------------------


def test_an_inaccessible_filing_is_flagged_and_nothing_is_asserted_in_its_place(corpus: Container) -> None:
    blocked = "kavdemo-results-fy2026-q1@1"
    brief = build(corpus, "NSE:KAVDEMO", "2025-08-31T18:00:00+05:30", ["Q1 FY2025-26", "Q4 FY2024-25"])

    flag = next(f for f in brief.flags if f.code == "inaccessible_document")
    assert flag.severity == "critical"
    assert flag.version_ids == [blocked]
    assert "http_403" in flag.message

    q1 = [c for c in brief.claims if c.period is not None and c.period.key == "quarter:2025-06-30"]
    assert q1
    for claim in q1:
        assert claim.value is None
        assert claim.status == "missing"
        assert claim.evidence_ids == []
    assert all(c.reason == f"document_inaccessible:{blocked}" for c in q1 if c.kind == "reported")

    assert blocked not in {d.version_id for d in brief.documents}
    assert blocked not in {e.version_id for e in brief.evidence.values()}
    assert reported(brief, "revenue_from_operations", Q4).status == "supported", (
        "readable filings are still used"
    )

    markdown = render_markdown(brief)
    assert citation_problems(brief, markdown) == []
    assert "could not be read: http_403" in markdown


def test_a_blank_cell_is_reported_missing_and_a_loss_stays_negative(corpus: Container) -> None:
    brief = build(
        corpus,
        "NSE:KAVDEMO",
        AFTER,
        ["Q4 FY2023-24", "Q3 FY2024-25"],
        metrics=["other_income", "net_profit", "revenue_from_operations"],
    )
    blank = reported(brief, "other_income", "quarter:2024-03-31")
    assert (blank.status, blank.value, blank.reason) == ("missing", None, "reported_blank_in_source")
    loss = reported(brief, "net_profit", "quarter:2024-12-31")
    assert loss.value == Decimal("-92400000")
    assert [o.reported_text for o in loss.observations] == ["(9.24)"]
    margin = next(
        c for c in brief.claims if c.metric == "net_profit_margin" and c.period.key == "quarter:2024-12-31"
    )
    assert margin.status == "supported"
    assert margin.value < 0


def test_growth_from_a_loss_making_base_is_not_meaningful(
    empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    import hashlib

    html = (
        b"<html><body><h1>Kaveri Demo Foods Limited</h1><p>(Rs. in Crore)</p>"
        b"<table><caption>Consolidated results</caption>"
        b"<tr><th>Particulars</th><th>Quarter ended 31.12.2025 (Unaudited)</th><th>Quarter ended 31.12.2024 (Unaudited)</th></tr>"
        b"<tr><td>Revenue from operations</td><td>210.00</td><td>190.00</td></tr>"
        b"<tr><td>Net profit for the period</td><td>4.00</td><td>(9.24)</td></tr>"
        b"</table></body></html>"
    )

    def add(manifest: dict[str, Any]) -> None:
        manifest["documents"] = [
            {
                "document_id": "kavdemo-results-fy2026-q3",
                "revision": 1,
                "supersedes": None,
                "issuer_id": "iss-kavdemo",
                "source_id": "fixture-nse-filings",
                "source_url": "https://nse-filings.example/corporate/KAVDEMO/results-fy2026-q3.html",
                "kind": "financial_results",
                "title": "Kaveri Demo Foods Limited: Unaudited Financial Results for the Quarter ended 31 December 2025",
                "published_at": "2026-02-05T18:00:00+05:30",
                "observed_at": "2026-02-05T18:10:00+05:30",
                "period_end": "2025-12-31",
                "media_type": "text/html",
                "path": "documents/kavdemo-results-fy2026-q3.html",
                "sha256": hashlib.sha256(html).hexdigest(),
            }
        ]

    manifest_path = corpus_copy(add)
    (manifest_path.parent / "documents" / "kavdemo-results-fy2026-q3.html").write_bytes(html)
    assert empty_box.ingestion.ingest(manifest_path).counts["ingested"] == 1

    brief = build(empty_box, "NSE:KAVDEMO", "2026-02-28T18:00:00+05:30", ["Q3 FY2025-26"])
    growth = {c.metric: c for c in brief.claims if c.kind == "derived"}
    profit_growth = growth["yoy_growth:net_profit"]
    assert profit_growth.status == "not_meaningful"
    assert profit_growth.value is None
    assert profit_growth.reason == "denominator_not_positive"
    assert profit_growth.evidence_ids, "the inputs are still cited"
    assert growth["yoy_growth:revenue_from_operations"].value == Decimal("10.53")
    assert citation_problems(brief, render_markdown(brief)) == []


def test_an_issuer_with_no_documents_yet_gets_flags_not_figures(corpus: Container) -> None:
    brief = build(corpus, "NSE:ZENFIX", "2024-01-01T09:00:00+05:30", ["FY2023-24"])
    assert brief.documents == []
    assert brief.evidence == {}
    assert all(c.value is None and c.reason == "no_evidence" for c in brief.claims if c.kind == "reported")
    assert "no_documents" in {f.code for f in brief.flags}


def test_old_inputs_are_flagged_as_stale(corpus: Container) -> None:
    brief = build(corpus, "NSE:ZENFIX", "2026-11-28T10:00:00+05:30", ["Q1 FY2025-26"])
    assert "stale_input" in {f.code for f in brief.flags}
    assert "stale_input" not in {f.code for f in build(corpus, "NSE:ZENFIX", AFTER, ["Q4 FY2024-25"]).flags}

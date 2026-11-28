from decimal import Decimal

import pytest

from research_agent.adapters.parsers import parse_document
from research_agent.config import PROJECT_ROOT
from research_agent.services.catalog import MetricCatalog, normalize_label
from research_agent.services.extraction import detect_basis, extract_facts

from .helpers import document

CATALOG = MetricCatalog.load(PROJECT_ROOT / "config" / "metric_catalog.v1.json")


def page(unit: str = "(Rs. in Lakhs)", caption: str = "Consolidated results", body: str = "") -> bytes:
    rows = body or (
        "<tr><td>1. Revenue from operations</td><td>1,000.50</td><td>(20.00)</td></tr>"
        "<tr><td>7. Net profit for the period (5-6)</td><td>-</td><td>12.00</td></tr>"
        "<tr><td>(a) Basic (₹)</td><td>1.25</td><td>abc</td></tr>"
        "<tr><td>Segment assets</td><td>5.00</td><td>6.00</td></tr>"
    )
    return (
        f"<html><body><h1>Sample</h1><p>{unit}</p><table><caption>{caption}</caption>"
        "<tr><th>Particulars</th><th>Quarter ended 31.03.2025 (Audited)</th><th>Quarter ended 31.12.2024 (Unaudited)</th></tr>"
        f"{rows}</table></body></html>"
    ).encode()


def extract(raw: bytes):
    doc = document(raw)
    return doc, extract_facts(parse_document("text/html", raw), doc, CATALOG)


def by_key(facts):
    return {(f.metric, f.period.key): f for f in facts}


def test_money_is_normalised_to_rupees_and_per_share_values_are_not_scaled() -> None:
    _, out = extract(page())
    facts = by_key(out.facts)
    revenue = facts[("revenue_from_operations", "quarter:2025-03-31")]
    assert revenue.value == Decimal("100050000")
    assert revenue.unit == "INR"
    assert revenue.reported_text == "1,000.50"
    assert revenue.reported_scale == "lakh"
    assert revenue.precision == Decimal(1000)
    assert revenue.basis == "consolidated"
    assert revenue.audit_status == "audited"
    assert facts[("revenue_from_operations", "quarter:2024-12-31")].value == Decimal("-2000000")
    assert facts[("revenue_from_operations", "quarter:2024-12-31")].audit_status == "unaudited"
    eps = facts[("eps_basic", "quarter:2025-03-31")]
    assert eps.value == Decimal("1.25")
    assert eps.unit == "INR_per_share"
    assert eps.reported_scale == "unit"


def test_blank_and_unparseable_cells_become_missing_facts_never_zero() -> None:
    _, out = extract(page())
    facts = by_key(out.facts)
    blank = facts[("net_profit", "quarter:2025-03-31")]
    assert blank.value is None
    assert blank.missing_reason == "not_reported"
    garbled = facts[("eps_basic", "quarter:2024-12-31")]
    assert garbled.value is None
    assert garbled.missing_reason == "unparseable"
    assert "number_unparseable" in {d.code for d in out.diagnostics}


def test_rows_outside_the_catalog_are_ignored() -> None:
    _, out = extract(page())
    assert {f.metric for f in out.facts} == {"revenue_from_operations", "net_profit", "eps_basic"}


def test_every_fact_has_evidence_that_quotes_its_cell() -> None:
    doc, out = extract(page())
    text = parse_document("text/html", page()).canonical_text
    evidence = {e.evidence_id: e for e in out.evidence}
    assert len(evidence) == len(out.facts)
    for fact in out.facts:
        item = evidence[fact.evidence_id]
        assert item.hash == doc.hash
        assert text[item.start : item.end] == item.quote
        assert fact.reported_text in item.quote
        assert item.locator is not None
        assert item.locator.row_label in item.quote


@pytest.mark.parametrize(
    ("unit", "code"),
    [
        ("Statement of results", "unit_unknown"),
        ("(Rs. in Lakhs) and (Rs. in Crore)", "unit_ambiguous"),
        ("(US$ in million)", "unsupported_currency"),
    ],
)
def test_money_is_not_valued_without_one_clear_inr_unit(unit: str, code: str) -> None:
    _, out = extract(page(unit=unit))
    assert code in {d.code for d in out.diagnostics}
    assert not [f for f in out.facts if f.unit == "INR"], "no money fact without a declared unit"
    assert all(f.value is None or f.unit == "INR_per_share" for f in out.facts)


def test_undeclared_basis_is_recorded_as_unknown() -> None:
    _, out = extract(page(caption="Statement of results"))
    assert {f.basis for f in out.facts} == {"unknown"}
    assert "basis_unknown" in {d.code for d in out.diagnostics}


def test_a_period_ending_after_publication_is_not_extracted() -> None:
    body = "<tr><td>Revenue from operations</td><td>1.00</td><td>2.00</td></tr>"
    raw = page(body=body).replace(b"31.03.2025 (Audited)", b"31.03.2026 (Audited)")
    _, out = extract(raw)
    assert "period_after_publication" in {d.code for d in out.diagnostics}
    assert {f.period.key for f in out.facts} == {"quarter:2024-12-31"}


def test_duplicate_metric_rows_are_reported_and_not_guessed_between() -> None:
    body = (
        "<tr><td>Net profit for the period</td><td>1.00</td><td>2.00</td></tr>"
        "<tr><td>Profit after tax</td><td>9.00</td><td>8.00</td></tr>"
    )
    _, out = extract(page(body=body))
    assert "duplicate_metric_row" in {d.code for d in out.diagnostics}
    assert not [f for f in out.facts if f.metric == "net_profit" and f.value is not None]


@pytest.mark.parametrize(
    ("label", "metric"),
    [
        ("3. Total income (1+2)", "total_income"),
        ("(a) Basic (₹)", "eps_basic"),
        ("7. Net profit for the period (5-6)", "net_profit"),
        ("Profit / (Loss) before tax", "profit_before_tax"),
        ("REVENUE FROM OPERATIONS", "revenue_from_operations"),
        ("Paid-up equity share capital (Face value ₹10 each)", "paid_up_equity_capital"),
        ("Revenue from operations (net of returns)", None),  # exact aliases only: no fuzzy matching
        ("Other comprehensive income", None),
    ],
)
def test_catalog_matches_exact_aliases_only(label: str, metric) -> None:
    match = CATALOG.match(label)
    assert (match.metric if match else None) == metric


def test_label_normalisation_keeps_meaningful_parentheses() -> None:
    assert normalize_label("Profit / (Loss) before tax") == "profit/(loss) before tax"
    assert normalize_label("3. Total income (1+2)") == "total income"


@pytest.mark.parametrize(
    ("texts", "basis"),
    [
        (["Standalone results"], "standalone"),
        (["Stand-alone financial results"], "standalone"),
        (["Consolidated financial results"], "consolidated"),
        (["Statement of results"], "unknown"),
        (["Standalone and consolidated results"], "unknown"),
    ],
)
def test_basis_detection(texts, basis: str) -> None:
    assert detect_basis(texts) == basis

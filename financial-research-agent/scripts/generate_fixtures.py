#!/usr/bin/env python3
"""Generate the synthetic filing corpus and its golden truth.

Everything here is fictional: the companies, symbols, ISINs, URLs and numbers. The script is
deliberately independent of the ``research_agent`` package. It formats numbers and computes the
expected rupee values with its own integer arithmetic, so the golden corpus is not produced by
the parser it is used to grade.

    python scripts/generate_fixtures.py          # rewrite fixtures/filings and fixtures/golden
    python scripts/generate_fixtures.py --check  # fail if committed fixtures differ
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import sys
from datetime import date
from pathlib import Path
from typing import Any, Optional

SEED = 20261128
ROOT = Path(__file__).resolve().parents[1]
FILINGS = ROOT / "fixtures" / "filings"
GOLDEN = ROOT / "fixtures" / "golden" / "golden.v1.json"
NOTICE = "SYNTHETIC FIXTURE: fictional company and figures generated for software testing. Not a real filing."

LAKH = 100_000
CRORE = 10_000_000
MONEY_METRICS = (
    "revenue_from_operations",
    "other_income",
    "total_income",
    "total_expenses",
    "profit_before_tax",
    "tax_expense",
    "net_profit",
    "paid_up_equity_capital",
)


# --- independent number formatting ------------------------------------------------------------


def indian_group(whole: str) -> str:
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join([*groups, tail])


def fixed(units: int, decimals: int) -> str:
    """Render an integer count of 10^-decimals units; negatives in accounting parentheses."""
    digits = str(abs(units)).rjust(decimals + 1, "0")
    whole, fraction = (digits[:-decimals], digits[-decimals:]) if decimals else (digits, "")
    text = indian_group(whole) + ("." + fraction if decimals else "")
    return f"({text})" if units < 0 else text


def plain_decimal(units: int, decimals: int) -> str:
    """Canonical decimal string (no grouping, no trailing zeros) for golden values."""
    sign = "-" if units < 0 else ""
    digits = str(abs(units)).rjust(decimals + 1, "0")
    text = digits[:-decimals] + "." + digits[-decimals:] if decimals else digits
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return sign + text if text != "0" else "0"


def round_half_up(numerator: int, denominator: int) -> int:
    sign = -1 if numerator < 0 else 1
    return sign * ((abs(numerator) * 2 + denominator) // (2 * denominator))


def quarter_ends(first: date, count: int) -> list[date]:
    month_ends = {3: 31, 6: 30, 9: 30, 12: 31}
    out, year, month = [], first.year, first.month
    for _ in range(count):
        out.append(date(year, month, month_ends[month]))
        month += 3
        if month > 12:
            month, year = month - 12, year + 1
    return out


def dotted(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def worded(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


# --- ledgers: the single source of truth for every printed number -----------------------------


def build_ledger(
    rng: random.Random, quarters: list[date], base: int, step: int, shares: int, face: int
) -> dict:
    """Quarterly and April-March annual figures in rupees (multiples of ``step``); EPS in paise."""
    ledger: dict[tuple[str, date], dict[str, int]] = {}
    revenue = float(base)
    for end in quarters:
        revenue *= 1.0 + rng.uniform(0.005, 0.045)
        rev = int(revenue) // step * step
        other = int(rev * rng.uniform(0.012, 0.020)) // step * step
        total = rev + other
        expenses = int(total * rng.uniform(0.84, 0.88)) // step * step
        pbt = total - expenses
        tax = int(pbt * 0.2517) // step * step
        ledger[("quarter", end)] = {
            "revenue_from_operations": rev,
            "other_income": other,
            "total_income": total,
            "total_expenses": expenses,
            "profit_before_tax": pbt,
            "tax_expense": tax,
            "net_profit": pbt - tax,
            "paid_up_equity_capital": shares * face,
        }
    for end in [q for q in quarters if q.month == 3]:
        parts = [ledger[("quarter", q)] for q in quarters if date(end.year - 1, 3, 31) < q <= end]
        if len(parts) == 4:
            year = {m: sum(p[m] for p in parts) for m in MONEY_METRICS if m != "paid_up_equity_capital"}
            year["paid_up_equity_capital"] = shares * face
            ledger[("year", end)] = year
    for figures in ledger.values():
        set_eps(figures, shares)
    return ledger


def set_eps(figures: dict[str, int], shares: int) -> None:
    figures["eps_basic"] = round_half_up(figures["net_profit"] * 100, shares)
    figures["eps_diluted"] = round_half_up(figures["net_profit"] * 100, shares + shares // 80)


def with_tax_error(ledger: dict, keys: list[tuple[str, date]], understated: int, shares: int) -> dict:
    """Copy of a ledger in which tax was understated for the given periods (the pre-restatement view)."""
    copy = {key: dict(value) for key, value in ledger.items()}
    for key in keys:
        copy[key]["tax_expense"] -= understated
        copy[key]["net_profit"] += understated
        set_eps(copy[key], shares)
    return copy


# --- corpus builder ---------------------------------------------------------------------------


class Corpus:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.entries: list[dict[str, Any]] = []
        self.facts: list[dict[str, Any]] = []
        self.documents: list[dict[str, Any]] = []

    def add(
        self,
        document_id: str,
        revision: int,
        issuer_id: str,
        source_id: str,
        source_url: str,
        kind: str,
        title: str,
        published_at: str,
        observed_at: str,
        period_end: Optional[date],
        media_type: str,
        body: Optional[bytes],
        expect: dict[str, Any],
        unavailable: Optional[dict[str, str]] = None,
        suffix: str = "html",
    ) -> None:
        version = f"{document_id}@{revision}"
        entry: dict[str, Any] = {
            "document_id": document_id,
            "revision": revision,
            "supersedes": f"{document_id}@{revision - 1}" if revision > 1 else None,
            "issuer_id": issuer_id,
            "source_id": source_id,
            "source_url": source_url,
            "kind": kind,
            "title": title,
            "published_at": published_at,
            "observed_at": observed_at,
            "period_end": period_end.isoformat() if period_end else None,
            "media_type": media_type,
        }
        if body is not None:
            path = f"documents/{document_id}-r{revision}.{suffix}"
            self.files[path] = body
            entry.update(path=path, sha256=hashlib.sha256(body).hexdigest())
        if unavailable:
            entry["access"] = {"status": "unavailable", **unavailable}
        self.entries.append(entry)
        self.documents.append({"version_id": version, **expect})


class TableSpec:
    """Collects rows for one table and records the golden fact behind every numeric cell."""

    def __init__(
        self,
        corpus: Corpus,
        version: str,
        index: int,
        basis: str,
        unit_rupees: int,
        decimals: int,
        scale: str,
        columns: list[tuple[str, date, str]],
    ) -> None:
        self.corpus, self.version, self.index, self.basis = corpus, version, index, basis
        self.unit_rupees, self.decimals, self.scale, self.columns = unit_rupees, decimals, scale, columns
        self.rows: list[tuple[str, list[str]]] = []

    def _record(
        self, label: str, metric: str, column: tuple[str, date, str], unit: str, scale: str, **fact: Any
    ) -> None:
        kind, end, audit = column
        self.corpus.facts.append(
            {
                "version_id": self.version,
                "table_index": self.index,
                "row_label": label,
                "metric": metric,
                "basis": self.basis,
                "period": f"{kind}:{end.isoformat()}",
                "unit": unit,
                "reported_scale": scale,
                "audit_status": audit,
                **fact,
            }
        )

    def money(self, label: str, metric: str, rupees: list[Optional[int]], rounded: bool = False) -> None:
        cells = []
        tick = self.unit_rupees // 10**self.decimals  # rupees represented by the last printed digit
        for column, amount in zip(self.columns, rupees):
            if amount is None:
                cells.append("-")
                self._record(
                    label,
                    metric,
                    column,
                    "INR",
                    self.scale,
                    value=None,
                    reported_text="-",
                    missing_reason="not_reported",
                )
                continue
            units = round_half_up(amount, tick) if rounded else amount // tick
            if not rounded and amount % tick:
                raise ValueError(f"{label}: {amount} is not exactly representable at this precision")
            text = fixed(units, self.decimals)
            cells.append(text)
            self._record(
                label,
                metric,
                column,
                "INR",
                self.scale,
                value=str(units * tick),
                reported_text=text,
                missing_reason=None,
            )
        self.rows.append((label, cells))

    def per_share(self, label: str, metric: str, paise: list[int]) -> None:
        cells = []
        for column, amount in zip(self.columns, paise):
            text = fixed(amount, 2)
            cells.append(text)
            self._record(
                label,
                metric,
                column,
                "INR_per_share",
                "unit",
                value=plain_decimal(amount, 2),
                reported_text=text,
                missing_reason=None,
            )
        self.rows.append((label, cells))

    def raw(self, label: str, cells: list[str]) -> None:
        """A row whose cells are printed verbatim and produce no golden fact from this helper."""
        self.rows.append((label, cells))

    def section(self, label: str) -> None:
        self.rows.append((label, [""] * len(self.columns)))


def html_page(title: str, parts: list[str]) -> bytes:
    body = "\n".join(parts)
    page = (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)}</title>\n<style>table {{ border-collapse: collapse; }}</style>\n</head>\n<body>\n"
        f"<h1>{html.escape(title)}</h1>\n<p>{NOTICE}</p>\n{body}\n</body>\n</html>\n"
    )
    return page.encode("utf-8")


def p(text: str) -> str:
    return f"<p>{html.escape(text)}</p>"


def h2(text: str) -> str:
    return f"<h2>{html.escape(text)}</h2>"


def grouped_table(
    caption: str, groups: list[tuple[str, list[str]]], rows: list[tuple[str, list[str]]]
) -> str:
    """Two header rows using colspan and rowspan, as exchange result formats usually print them."""
    top = '<th rowspan="2">Particulars</th>' + "".join(
        f'<th colspan="{len(labels)}">{html.escape(name)}</th>' for name, labels in groups
    )
    second = "".join(f"<th>{html.escape(label)}</th>" for _, labels in groups for label in labels)
    body = "\n".join(
        "<tr><td>"
        + html.escape(label)
        + "</td>"
        + "".join(f"<td>{html.escape(c)}</td>" for c in cells)
        + "</tr>"
        for label, cells in rows
    )
    return (
        f"<table>\n<caption>{html.escape(caption)}</caption>\n<thead>\n<tr>{top}</tr>\n<tr>{second}</tr>\n</thead>\n"
        f"<tbody>\n{body}\n</tbody>\n</table>"
    )


def flat_table(caption: str, headers: list[str], rows: list[tuple[str, list[str]]]) -> str:
    """Single header row written with <td> inside <thead>, and unclosed row/cell tags in the body."""
    head = "<td>Particulars</td>" + "".join(f"<td>{html.escape(h)}</td>" for h in headers)
    body = "\n".join(
        "<tr><td>" + html.escape(label) + "".join(f"<td>{html.escape(c)}" for c in cells)
        for label, cells in rows
    )
    return f"<table>\n<caption>{html.escape(caption)}</caption>\n<thead><tr>{head}</tr></thead>\n<tbody>\n{body}\n</tbody>\n</table>"


# --- Zentara Fixture Industries: lakhs, both bases, restatement, contradiction -----------------

ZEN_SHARES = 120_000_000
ZEN_TAX_ERROR = 41_260_000  # Rs 412.60 lakh understated in the first FY2025 Q4 filing


def zen_columns(quarters: list[date], years: list[date], audits: dict[date, str]) -> tuple[list, list]:
    columns = [("quarter", q, audits.get(q, "unaudited")) for q in quarters] + [
        ("year", y, "audited") for y in years
    ]
    groups = [
        ("Quarter ended", [f"{dotted(q)} ({audits.get(q, 'unaudited').capitalize()})" for q in quarters]),
        ("Year ended", [f"{dotted(y)} (Audited)" for y in years]),
    ]
    return columns, groups


def zen_statement(
    corpus: Corpus,
    version: str,
    index: int,
    basis: str,
    ledger: dict,
    columns: list,
    groups: list,
    heading: str,
) -> str:
    table = TableSpec(corpus, version, index, basis, LAKH, 2, "lakh", columns)
    figures = [ledger[(kind, end)] for kind, end, _ in columns]
    rows = [
        ("1. Revenue from operations", "revenue_from_operations"),
        ("2. Other income", "other_income"),
        ("3. Total income (1+2)", "total_income"),
        ("4. Total expenses", "total_expenses"),
        ("5. Profit before tax (3-4)", "profit_before_tax"),
        ("6. Tax expense", "tax_expense"),
        ("7. Net profit for the period (5-6)", "net_profit"),
        ("8. Paid-up equity share capital (Face value ₹10 each)", "paid_up_equity_capital"),
    ]
    for label, metric in rows:
        table.money(label, metric, [f[metric] for f in figures])
    table.section("9. Earnings per share (not annualised)")
    table.per_share("(a) Basic (₹)", "eps_basic", [f["eps_basic"] for f in figures])
    table.per_share("(b) Diluted (₹)", "eps_diluted", [f["eps_diluted"] for f in figures])
    caption = f"Statement of {basis.capitalize()} {heading} (₹ in Lakhs, except per share data)"
    return grouped_table(caption, groups, table.rows)


def zen_results(
    corpus: Corpus,
    consolidated: dict,
    standalone: dict,
    document_id: str,
    revision: int,
    source: str,
    url: str,
    published: str,
    observed: str,
    quarters: list[date],
    years: list[date],
    heading: str,
    notes: list[str],
    title: str,
) -> None:
    version = f"{document_id}@{revision}"
    audits = {q: "audited" for q in quarters if q.month == 3}
    columns, groups = zen_columns(quarters, years, audits)
    parts = [
        p(
            "Zentara Fixture Industries Limited is a fictional manufacturer of industrial fasteners used only in test fixtures."
        ),
        h2("Consolidated results"),
        zen_statement(corpus, version, 1, "consolidated", consolidated, columns, groups, heading),
        h2("Standalone results"),
        zen_statement(corpus, version, 2, "standalone", standalone, columns, groups, heading),
        h2("Notes"),
        *[p(note) for note in notes],
    ]
    corpus.add(
        document_id,
        revision,
        "iss-zenfix",
        source,
        url,
        "financial_results",
        title,
        published,
        observed,
        quarters[0],
        "text/html",
        html_page(title, parts),
        {"outcome": "ingested", "diagnostics": [], "fact_count": 2 * 10 * len(columns)},
    )


def build_zenfix(corpus: Corpus, rng: random.Random) -> dict[str, Any]:
    quarters = quarter_ends(date(2022, 6, 30), 13)  # Q1 FY2022-23 .. Q1 FY2025-26
    final = build_ledger(rng, quarters, 9_500_000_000, 1_000, ZEN_SHARES, 10)
    standalone = build_ledger(rng, quarters, 7_400_000_000, 1_000, ZEN_SHARES, 10)
    q4_fy25, fy25, fy24, q4_fy24 = date(2025, 3, 31), date(2025, 3, 31), date(2024, 3, 31), date(2024, 3, 31)
    original = with_tax_error(final, [("quarter", q4_fy25), ("year", fy25)], ZEN_TAX_ERROR, ZEN_SHARES)
    dividend = "The Board of Directors has recommended a final dividend of ₹2.50 per equity share of face value ₹10 each, subject to shareholder approval."
    auditor = "The statutory auditors have issued an unmodified opinion on the standalone and consolidated financial results."

    fy24_title = "Zentara Fixture Industries Limited: Audited Financial Results for the Quarter and Year ended 31 March 2024"
    fy24_args = dict(
        quarters=[q4_fy24, date(2023, 12, 31), date(2023, 3, 31)],
        years=[fy24, date(2023, 3, 31)],
        heading="Audited Financial Results for the Quarter and Year ended 31 March 2024",
        notes=[
            "The above results were reviewed by the Audit Committee and approved by the Board of Directors on 22 May 2024.",
            "The Board of Directors has recommended a final dividend of ₹2.00 per equity share of face value ₹10 each.",
            auditor,
        ],
        title=fy24_title,
    )
    zen_results(
        corpus,
        final,
        standalone,
        "zenfix-results-fy2024-q4",
        1,
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/ZENFIX/results-fy2024-q4.html",
        "2024-05-22T18:05:00+05:30",
        "2024-05-22T18:20:00+05:30",
        **fy24_args,
    )
    zen_results(
        corpus,
        final,
        standalone,
        "zenfix-bse-results-fy2024-q4",
        1,
        "fixture-bse-filings",
        "https://bse-filings.example/corporate/599001/results-fy2024-q4.html",
        "2024-05-22T18:11:00+05:30",
        "2024-05-22T18:30:00+05:30",
        **fy24_args,
    )

    fy25_title = "Zentara Fixture Industries Limited: Audited Financial Results for the Quarter and Year ended 31 March 2025"
    fy25_args = dict(
        quarters=[q4_fy25, date(2024, 12, 31), q4_fy24],
        years=[fy25, fy24],
        heading="Audited Financial Results for the Quarter and Year ended 31 March 2025",
        title=fy25_title,
    )
    zen_results(
        corpus,
        original,
        standalone,
        "zenfix-results-fy2025-q4",
        1,
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/ZENFIX/results-fy2025-q4.html",
        "2025-05-21T17:40:00+05:30",
        "2025-05-21T17:55:00+05:30",
        notes=[
            "The above results were reviewed by the Audit Committee and approved by the Board of Directors on 21 May 2025.",
            dividend,
            auditor,
        ],
        **fy25_args,
    )
    correction = (
        "This revised statement supersedes the results filed on 21 May 2025. Consolidated tax expense for the quarter "
        f"and year ended 31 March 2025 was understated by ₹{fixed(ZEN_TAX_ERROR // 1000, 2)} lakhs because of an error "
        "in the deferred tax computation of a subsidiary. Net profit and earnings per share have been restated accordingly. "
        "Standalone results are unchanged."
    )
    zen_results(
        corpus,
        final,
        standalone,
        "zenfix-results-fy2025-q4",
        2,
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/ZENFIX/results-fy2025-q4-revised.html",
        "2025-06-10T19:15:00+05:30",
        "2025-06-10T19:40:00+05:30",
        notes=[correction, dividend, auditor],
        **fy25_args,
    )

    # Investor presentation printed in crore to one decimal, from the figures as first filed.
    version = "zenfix-presentation-fy2025-q4@1"
    columns = [("year", fy25, "unknown"), ("year", fy24, "unknown")]
    table = TableSpec(corpus, version, 1, "consolidated", CRORE, 1, "crore", columns)
    figures = [original[("year", fy25)], original[("year", fy24)]]
    for label, metric in [
        ("Revenue from operations", "revenue_from_operations"),
        ("Total income", "total_income"),
        ("Profit before tax", "profit_before_tax"),
        ("Profit after tax", "net_profit"),
    ]:
        table.money(label, metric, [f[metric] for f in figures], rounded=True)
    table.per_share("Basic EPS (₹)", "eps_basic", [f["eps_basic"] for f in figures])
    title = "Zentara Fixture Industries Limited: Investor Presentation FY2024-25"
    parts = [
        h2("Management commentary"),
        p(
            "Demand for industrial fasteners from the railway and wind energy segments remained steady through the year, and the order book covers about seven months of production."
        ),
        p(
            "Capital expenditure of ₹180 crore is planned over two years to expand the forging capacity at the Hosur demonstration plant."
        ),
        h2("Financial highlights"),
        flat_table(
            "Consolidated financial highlights (₹ Crore)",
            [f"Year ended {dotted(fy25)}", f"Year ended {dotted(fy24)}"],
            table.rows,
        ),
    ]
    corpus.add(
        "zenfix-presentation-fy2025-q4",
        1,
        "iss-zenfix",
        "fixture-company-ir",
        "https://ir.zentara-fixture.example/presentations/fy2025-q4.html",
        "investor_presentation",
        title,
        "2025-05-21T18:30:00+05:30",
        "2025-05-21T19:00:00+05:30",
        fy25,
        "text/html",
        html_page(title, parts),
        {"outcome": "ingested", "diagnostics": [], "fact_count": 10},
    )

    q1_fy26 = date(2025, 6, 30)
    zen_results(
        corpus,
        final,
        standalone,
        "zenfix-results-fy2026-q1",
        1,
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/ZENFIX/results-fy2026-q1.html",
        "2025-08-12T16:20:00+05:30",
        "2025-08-12T16:45:00+05:30",
        quarters=[q1_fy26, q4_fy25, date(2024, 6, 30)],
        years=[fy25],
        heading="Unaudited Financial Results for the Quarter ended 30 June 2025",
        notes=[
            "The order book at 30 June 2025 stood at a record level following two export contracts won in July 2025.",
            "The statutory auditors have carried out a limited review of the results for the quarter ended 30 June 2025.",
        ],
        title="Zentara Fixture Industries Limited: Unaudited Financial Results for the Quarter ended 30 June 2025",
    )

    pdf = b"%PDF-1.4\n% Synthetic placeholder for a fictional annual report. Not a real PDF document or filing.\n%%EOF\n"
    corpus.add(
        "zenfix-annual-report-fy2025",
        1,
        "iss-zenfix",
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/ZENFIX/annual-report-fy2025.pdf",
        "annual_report",
        "Zentara Fixture Industries Limited: Annual Report FY2024-25",
        "2025-07-25T11:00:00+05:30",
        "2025-07-25T11:30:00+05:30",
        fy25,
        "application/pdf",
        pdf,
        {"outcome": "ingested", "diagnostics": ["unsupported_media_type"], "fact_count": 0},
        suffix="pdf",
    )
    return {"final": final, "original": original, "standalone": standalone}


# --- Kaveri Demo Foods: crores, consolidated only, blanks, a loss, an inaccessible filing ------

KAV_SHARES = 200_000_000


def build_kavdemo(corpus: Corpus, rng: random.Random) -> dict[str, Any]:
    quarters = quarter_ends(date(2023, 6, 30), 8)  # Q1 FY2023-24 .. Q4 FY2024-25
    ledger = build_ledger(rng, quarters, 8_200_000_000, 100_000, KAV_SHARES, 2)
    loss_quarter = date(2024, 12, 31)
    loss = ledger[("quarter", loss_quarter)]
    loss.update(total_expenses=loss["total_income"] + 123_400_000)
    loss.update(profit_before_tax=-123_400_000, tax_expense=-31_000_000, net_profit=-92_400_000)
    set_eps(loss, KAV_SHARES)
    fy25 = date(2025, 3, 31)
    parts_fy25 = [ledger[("quarter", q)] for q in quarters[4:]]
    year = ledger[("year", fy25)]
    for metric in ("total_expenses", "profit_before_tax", "tax_expense", "net_profit"):
        year[metric] = sum(part[metric] for part in parts_fy25)
    set_eps(year, KAV_SHARES)

    version = "kavdemo-results-fy2025-q4@1"
    q4_fy25, q4_fy24, fy24 = date(2025, 3, 31), date(2024, 3, 31), date(2024, 3, 31)
    columns = [
        ("quarter", q4_fy25, "audited"),
        ("quarter", loss_quarter, "unaudited"),
        ("quarter", q4_fy24, "audited"),
        ("year", fy25, "audited"),
        ("year", fy24, "audited"),
    ]
    headers = [
        f"{'Quarter' if kind == 'quarter' else 'Year'} ended {worded(end)} ({audit.capitalize()})"
        for kind, end, audit in columns
    ]
    figures = [ledger[(kind, end)] for kind, end, _ in columns]
    table = TableSpec(corpus, version, 1, "consolidated", CRORE, 2, "crore", columns)
    table.money(
        "Income from operations", "revenue_from_operations", [f["revenue_from_operations"] for f in figures]
    )
    other = [f["other_income"] for f in figures]
    other[2] = None  # printed as "-" in the source: the value is unknown, not zero
    table.money("Other income", "other_income", other)
    table.money("Total revenue", "total_income", [f["total_income"] for f in figures])
    table.money("Total expenses", "total_expenses", [f["total_expenses"] for f in figures])
    table.money("Profit / (Loss) before tax", "profit_before_tax", [f["profit_before_tax"] for f in figures])
    table.money("Total tax expense", "tax_expense", [f["tax_expense"] for f in figures])
    table.money("Profit after tax", "net_profit", [f["net_profit"] for f in figures])
    table.money(
        "Paid-up equity share capital (Face value ₹2 each)",
        "paid_up_equity_capital",
        [f["paid_up_equity_capital"] for f in figures],
    )
    table.per_share("Basic EPS (₹)", "eps_basic", [f["eps_basic"] for f in figures])
    title = "Kaveri Demo Foods Limited: Audited Consolidated Financial Results for the Quarter and Year ended March 31, 2025"
    parts = [
        p("Kaveri Demo Foods Limited is a fictional packaged foods company used only in test fixtures."),
        flat_table(
            "Consolidated Audited Financial Results for the Quarter and Year ended March 31, 2025 (Rs. in Crores)",
            headers,
            table.rows,
        ),
        h2("Notes"),
        p(
            "A one-time inventory write-down at the Mysuru demonstration warehouse led to a loss before tax in the quarter ended December 31, 2024."
        ),
        p(
            "The Company has a single reportable segment, packaged foods. Diluted earnings per share is not presented in this statement."
        ),
    ]
    corpus.add(
        "kavdemo-results-fy2025-q4",
        1,
        "iss-kavdemo",
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/KAVDEMO/results-fy2025-q4.html",
        "financial_results",
        title,
        "2025-05-28T20:00:00+05:30",
        "2025-05-28T20:25:00+05:30",
        q4_fy25,
        "text/html",
        html_page(title, parts),
        {"outcome": "ingested", "diagnostics": [], "fact_count": 45},
    )
    corpus.add(
        "kavdemo-results-fy2026-q1",
        1,
        "iss-kavdemo",
        "fixture-nse-filings",
        "https://nse-filings.example/corporate/KAVDEMO/results-fy2026-q1.html",
        "financial_results",
        "Kaveri Demo Foods Limited: Unaudited Financial Results for the Quarter ended June 30, 2025",
        "2025-08-08T19:00:00+05:30",
        "2025-08-08T19:30:00+05:30",
        date(2025, 6, 30),
        "text/html",
        None,
        {"outcome": "inaccessible", "code": "http_403", "diagnostics": [], "fact_count": 0},
        unavailable={
            "reason": "http_403",
            "detail": "The source listed this filing but returned HTTP 403 when the document was requested.",
        },
    )
    return {"ledger": ledger}


# --- Nilgiri Sample Finance: plain text, undeclared unit, undeclared basis, a malformed cell ---


def build_nilsamp(corpus: Corpus) -> None:
    version = "nilsamp-results-fy2025-q4@1"
    q4, fy = date(2025, 3, 31), date(2025, 3, 31)
    plain = [("quarter", q4, "unknown"), ("year", fy, "unknown")]
    audited = [("quarter", q4, "audited"), ("year", fy, "audited")]

    summary = TableSpec(corpus, version, 2, "unknown", LAKH, 2, "lakh", plain)
    summary.money("Revenue from operations", "revenue_from_operations", [462_875_000, 1_815_390_000])
    summary.money("Net profit for the period", "net_profit", [52_340_000, 198_765_000])

    standalone = TableSpec(corpus, version, 3, "standalone", LAKH, 2, "lakh", audited)
    standalone.money("Revenue from operations", "revenue_from_operations", [398_075_000, 1_564_020_000])
    standalone.raw("Total income", ["1,23,45", "15,905.60"])
    for column, text, value, reason in [
        (audited[0], "1,23,45", None, "unparseable"),
        (audited[1], "15,905.60", "1590560000", None),
    ]:
        standalone._record(
            "Total income",
            "total_income",
            column,
            "INR",
            "lakh",
            value=value,
            reported_text=text,
            missing_reason=reason,
        )
    standalone.money("Net profit for the period", "net_profit", [45_590_000, 171_235_000])

    def pipe(headers: list[str], rows: list[tuple[str, list[str]]]) -> list[str]:
        lines = ["| Particulars | " + " | ".join(headers) + " |", "|---|" + "---|" * len(headers)]
        return lines + ["| " + label + " | " + " | ".join(cells) + " |" for label, cells in rows]

    lines = [
        "# Nilgiri Sample Finance Limited: results for the quarter and year ended 31 March 2025",
        "",
        NOTICE,
        "",
        "Consolidated financial results",
        "",
        *pipe(
            ["Quarter ended 31.03.2025", "Year ended 31.03.2025"],
            [
                ("Revenue from operations", ["4,512.30", "17,820.45"]),
                ("Net profit for the period", ["512.10", "1,930.25"]),
            ],
        ),
        "",
        "Summary of results for the period (₹ in Lakhs)",
        "",
        *pipe(["Quarter ended 31.03.2025", "Year ended 31.03.2025"], summary.rows),
        "",
        "Standalone financial results (₹ in Lakhs)",
        "",
        *pipe(["Quarter ended 31.03.2025 (Audited)", "Year ended 31.03.2025 (Audited)"], standalone.rows),
        "",
        "The Company is a fictional non-banking finance company used only in test fixtures.",
        "",
    ]
    title = "Nilgiri Sample Finance Limited: Results for the Quarter and Year ended 31 March 2025"
    corpus.add(
        "nilsamp-results-fy2025-q4",
        1,
        "iss-nilsamp",
        "fixture-company-ir",
        "https://ir.nilgiri-sample.example/results/fy2025-q4.txt",
        "financial_results",
        title,
        "2025-05-30T15:00:00+05:30",
        "2025-05-30T15:10:00+05:30",
        q4,
        "text/plain",
        "\n".join(lines).encode("utf-8"),
        {
            "outcome": "ingested",
            "diagnostics": ["basis_unknown", "number_unparseable", "unit_unknown"],
            "fact_count": 10,
        },
        suffix="txt",
    )
    mirror = html_page(
        "Unofficial mirror of Nilgiri Sample Finance results",
        [p("Copied results table from an unofficial website.")],
    )
    corpus.add(
        "nilsamp-mirror-fy2025-q4",
        1,
        "iss-nilsamp",
        "fixture-company-ir",
        "https://unofficial-mirror.example/nilsamp/results-fy2025-q4.html",
        "financial_results",
        "Unofficial mirror of Nilgiri Sample Finance results",
        "2025-05-31T09:00:00+05:30",
        "2025-05-31T09:05:00+05:30",
        q4,
        "text/html",
        mirror,
        {"outcome": "rejected", "code": "source_not_allowlisted", "diagnostics": [], "fact_count": 0},
    )


# --- golden queries and brief scenarios -------------------------------------------------------


def golden_queries() -> list[dict[str, Any]]:
    mid_2025 = "2025-06-30T18:00:00+05:30"
    revised, deck = "zenfix-results-fy2025-q4@2", "zenfix-presentation-fy2025-q4@1"
    return [
        {
            "query": "final dividend recommended per equity share",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": revised, "contains": "final dividend of ₹2.50"}],
        },
        {
            "query": "statutory auditors opinion on the results",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": revised, "contains": "unmodified opinion"}],
        },
        {
            "query": "why was tax expense understated",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": revised, "contains": "deferred tax computation"}],
        },
        {
            "query": "demand for fasteners from railway and wind energy",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": deck, "contains": "railway and wind energy"}],
        },
        {
            "query": "capacity expansion capex plan",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": deck, "contains": "expand the forging capacity"}],
        },
        {
            "query": "restatements of earnings per share",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": revised, "contains": "earnings per share have been restated"}],
        },
        {
            "query": "inventory write-down loss",
            "issuer": "NSE:KAVDEMO",
            "as_of": mid_2025,
            "expected": [{"version_id": "kavdemo-results-fy2025-q4@1", "contains": "inventory write-down"}],
        },
        {
            "query": "reportable segments",
            "issuer": "NSE:KAVDEMO",
            "as_of": mid_2025,
            "expected": [
                {"version_id": "kavdemo-results-fy2025-q4@1", "contains": "single reportable segment"}
            ],
        },
        {
            "query": "consolidated profit after tax FY2024-25 crore",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [{"version_id": deck, "contains": "Profit after tax"}],
        },
        {
            "query": "record order book export contracts",
            "issuer": "NSE:ZENFIX",
            "as_of": mid_2025,
            "expected": [],
            "must_not_return_versions": ["zenfix-results-fy2026-q1@1"],
            "note": "The only matching passage is in a filing published after the as-of time.",
        },
    ]


def golden_briefs(zen: dict[str, Any], kav: dict[str, Any]) -> list[dict[str, Any]]:
    q4, fy = ("quarter", date(2025, 3, 31)), ("year", date(2025, 3, 31))
    original, final = zen["original"], zen["final"]
    periods = ["Q4 FY2024-25", "FY2024-25"]

    def inr(ledger: dict, key: tuple[str, date], metric: str) -> str:
        return str(ledger[key][metric])

    return [
        {
            "name": "zenfix_before_restatement",
            "request": {
                "issuer": "NSE:ZENFIX",
                "as_of": "2025-05-31T18:00:00+05:30",
                "periods": periods,
                "basis": "consolidated",
            },
            "claims": {
                "net_profit|quarter:2025-03-31": {
                    "status": "supported",
                    "value": inr(original, q4, "net_profit"),
                },
                "net_profit|year:2025-03-31": {
                    "status": "supported",
                    "value": inr(original, fy, "net_profit"),
                },
                "revenue_from_operations|year:2025-03-31": {
                    "status": "supported",
                    "value": inr(original, fy, "revenue_from_operations"),
                },
            },
            "flags_present": [],
            "flags_absent": ["restatement", "contradiction", "inaccessible_document"],
            "documents_present": ["zenfix-results-fy2025-q4@1", "zenfix-presentation-fy2025-q4@1"],
            "documents_absent": [
                "zenfix-results-fy2025-q4@2",
                "zenfix-results-fy2026-q1@1",
                "zenfix-annual-report-fy2025@1",
            ],
        },
        {
            "name": "zenfix_after_restatement",
            "request": {
                "issuer": "NSE:ZENFIX",
                "as_of": "2025-06-30T18:00:00+05:30",
                "periods": periods,
                "basis": "consolidated",
            },
            "claims": {
                "net_profit|quarter:2025-03-31": {
                    "status": "supported",
                    "value": inr(final, q4, "net_profit"),
                },
                "net_profit|year:2025-03-31": {"status": "contradiction", "value": None},
                "revenue_from_operations|year:2025-03-31": {
                    "status": "supported",
                    "value": inr(final, fy, "revenue_from_operations"),
                },
                "profit_before_tax|year:2025-03-31": {
                    "status": "supported",
                    "value": inr(final, fy, "profit_before_tax"),
                },
            },
            "flags_present": ["restatement", "contradiction"],
            "flags_absent": ["inaccessible_document"],
            "documents_present": [
                "zenfix-results-fy2025-q4@2",
                "zenfix-results-fy2025-q4@1",
                "zenfix-presentation-fy2025-q4@1",
            ],
            "documents_absent": ["zenfix-results-fy2026-q1@1", "zenfix-annual-report-fy2025@1"],
        },
        {
            "name": "kavdemo_inaccessible_filing",
            "request": {
                "issuer": "NSE:KAVDEMO",
                "as_of": "2025-09-01T18:00:00+05:30",
                "periods": ["Q1 FY2025-26", "Q4 FY2024-25"],
                "basis": "consolidated",
            },
            "claims": {
                "revenue_from_operations|quarter:2025-06-30": {"status": "missing", "value": None},
                "net_profit|quarter:2025-06-30": {"status": "missing", "value": None},
                "net_profit|quarter:2025-03-31": {
                    "status": "supported",
                    "value": inr(kav["ledger"], q4, "net_profit"),
                },
                "eps_diluted|quarter:2025-03-31": {"status": "missing", "value": None},
            },
            "flags_present": ["inaccessible_document", "missing_data"],
            "flags_absent": ["contradiction", "restatement"],
            "no_values_for_periods": ["quarter:2025-06-30"],
            "documents_present": ["kavdemo-results-fy2025-q4@1"],
            "documents_absent": ["kavdemo-results-fy2026-q1@1"],
        },
        {
            "name": "nilsamp_undeclared_unit_and_basis",
            "request": {
                "issuer": "NSE:NILSAMP",
                "as_of": "2025-06-30T18:00:00+05:30",
                "periods": ["Q4 FY2024-25"],
                "basis": "consolidated",
            },
            "claims": {
                "revenue_from_operations|quarter:2025-03-31": {"status": "missing", "value": None},
                "net_profit|quarter:2025-03-31": {"status": "missing", "value": None},
            },
            "flags_present": ["unit_unknown", "basis_unknown", "number_unparseable", "missing_data"],
            "flags_absent": ["contradiction"],
            "documents_present": ["nilsamp-results-fy2025-q4@1"],
            "documents_absent": ["nilsamp-mirror-fy2025-q4@1"],
        },
    ]


def build() -> dict[str, bytes]:
    rng = random.Random(SEED)
    corpus = Corpus()
    zen = build_zenfix(corpus, rng)
    kav = build_kavdemo(corpus, rng)
    build_nilsamp(corpus)
    manifest = {
        "schema_version": 1,
        "corpus": "synthetic-indian-filings",
        "synthetic": True,
        "documents": corpus.entries,
    }
    golden = {
        "schema_version": 1,
        "seed": SEED,
        "generator": "scripts/generate_fixtures.py",
        "documents": corpus.documents,
        "facts": corpus.facts,
        "queries": golden_queries(),
        "briefs": golden_briefs(zen, kav),
    }

    def dump(value: Any) -> bytes:
        return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    outputs = {str((FILINGS / path).relative_to(ROOT)): body for path, body in corpus.files.items()}
    outputs[str((FILINGS / "manifest.v1.json").relative_to(ROOT))] = dump(manifest)
    outputs[str(GOLDEN.relative_to(ROOT))] = dump(golden)
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="verify committed fixtures instead of writing them"
    )
    args = parser.parse_args()
    outputs = build()
    if args.check:
        stale = [
            path
            for path, body in outputs.items()
            if not (ROOT / path).is_file() or (ROOT / path).read_bytes() != body
        ]
        expected = set(outputs)
        present = {str(f.relative_to(ROOT)) for f in (FILINGS / "documents").glob("*") if f.is_file()}
        stale += sorted(present - expected)
        if stale:
            print(
                "fixtures differ from the generator output:\n  " + "\n  ".join(sorted(set(stale))),
                file=sys.stderr,
            )
            return 1
        print(f"fixtures are up to date ({len(outputs)} files, seed {SEED})")
        return 0
    for path, body in outputs.items():
        target = ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    print(f"wrote {len(outputs)} files (seed {SEED})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

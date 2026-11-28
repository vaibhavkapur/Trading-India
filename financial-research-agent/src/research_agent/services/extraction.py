"""Turn parsed financial tables into citation-bound facts.

The extractor never fills a gap with an assumption. A table with no explicit INR unit yields no
values, an undeclared basis is recorded as ``unknown``, and a blank cell becomes a fact whose
value is missing. Each fact points at the exact table row it was read from.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..adapters.parsers import ParsedDocument, Table
from ..domain.ids import IST, stable_id
from ..domain.models import Diagnostic, Document, Evidence, FinancialFact, PeriodRef, TableLocator
from ..domain.periods import Period, parse_column_header
from ..domain.units import (
    NumberFormatError,
    detect_scale,
    normalize,
    parse_number,
    precision_in_base_units,
    to_base_units,
)
from .catalog import MetricCatalog

_STANDALONE = re.compile(r"\bstand[\s-]?alone\b", re.I)
_CONSOLIDATED = re.compile(r"\bconsolidated\b", re.I)


@dataclass
class Extraction:
    facts: list[FinancialFact] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def note(self, code: str, message: str, table_index: int) -> None:
        item = Diagnostic(code=code, message=message, table_index=table_index)
        if item not in self.diagnostics:
            self.diagnostics.append(item)


def detect_basis(texts: list[str]) -> str:
    """Use the closest text that names exactly one basis; never infer one from silence."""
    for text in texts:
        standalone, consolidated = bool(_STANDALONE.search(text)), bool(_CONSOLIDATED.search(text))
        if standalone and consolidated:
            return "unknown"
        if standalone or consolidated:
            return "standalone" if standalone else "consolidated"
    return "unknown"


def _scale(table: Table) -> tuple[str | None, str]:
    for text in [table.caption, " ".join(table.columns), *table.context]:
        found = detect_scale(text)
        if found.scale:
            return found.scale, ""
        if found.problem != "unit_unknown":
            return None, found.problem or "unit_unknown"
    return None, "unit_unknown"


def _period_columns(table: Table, document: Document, out: Extraction) -> list[tuple[int, Period, str]]:
    parsed = [(j, *parse_column_header(table.columns[j])) for j in range(1, len(table.columns))]
    with_period = [(j, period, audit) for j, period, audit in parsed if period is not None]
    repeated = {key for key, n in Counter(p.key for _, p, _ in with_period).items() if n > 1}
    if repeated:
        out.note(
            "duplicate_period_column",
            f"table {table.index} states {', '.join(sorted(repeated))} in more than one column; those columns were skipped",
            table.index,
        )
    published = document.published_at.astimezone(IST).date()
    columns = []
    for j, period, audit in with_period:
        if period.key in repeated:
            continue
        if period.end > published:
            out.note(
                "period_after_publication",
                f"table {table.index} column {table.columns[j]!r} ends after the document was published",
                table.index,
            )
            continue
        columns.append((j, period, audit))
    return columns


def extract_facts(parsed: ParsedDocument, document: Document, catalog: MetricCatalog) -> Extraction:
    out = Extraction()
    if document.hash is None:
        raise ValueError("facts can only be extracted from a document whose content is available")
    for table in parsed.tables:
        matched = [(row, catalog.match(row.cells[0])) for row in table.rows if row.cells]
        matched = [(row, definition) for row, definition in matched if definition is not None]
        if not matched:
            continue  # not a financial statement table
        repeated = {m for m, n in Counter(d.metric for _, d in matched).items() if n > 1}
        if repeated:
            out.note(
                "duplicate_metric_row",
                f"table {table.index} has more than one row for {', '.join(sorted(repeated))}; those rows were skipped",
                table.index,
            )
        columns = _period_columns(table, document, out)
        if not columns:
            out.note(
                "period_unknown",
                f"table {table.index} has no column with one clear period end date",
                table.index,
            )
            continue
        scale, problem = _scale(table)
        if scale is None:
            out.note(
                problem,
                f"table {table.index} does not declare a usable INR unit; no values were extracted",
                table.index,
            )
            continue
        basis = detect_basis([table.caption, *table.context])
        if basis == "unknown":
            out.note(
                "basis_unknown",
                f"table {table.index} does not say whether it is standalone or consolidated",
                table.index,
            )
        for row, definition in matched:
            if definition.metric in repeated:
                continue
            for j, period, audit in columns:
                text = row.cells[j] if j < len(row.cells) else ""
                money = definition.unit_kind == "money"
                fact_scale = scale if money else "unit"
                value = reported = precision = None
                missing = None
                try:
                    number = parse_number(text)
                except NumberFormatError:
                    number, missing = None, "unparseable"
                    out.note(
                        "number_unparseable",
                        f"table {table.index} row {row.cells[0]!r} has a cell that is not a recognisable number",
                        table.index,
                    )
                if number is None:
                    missing = missing or "not_reported"
                else:
                    reported = normalize(number.value)
                    value = to_base_units(number.value, fact_scale)
                    precision = precision_in_base_units(number.decimals, fact_scale)
                key = (document.version_id, table.index, row.index, j)
                evidence_id = stable_id("ev", *key)
                out.evidence.append(
                    Evidence(
                        evidence_id=evidence_id,
                        kind="table_cell",
                        version_id=document.version_id,
                        document_id=document.document_id,
                        revision=document.revision,
                        source_id=document.source_id,
                        source_url=document.source_url,
                        title=document.title,
                        published_at=document.published_at,
                        hash=document.hash,
                        start=row.start,
                        end=row.end,
                        quote=parsed.canonical_text[row.start : row.end],
                        locator=TableLocator(
                            table_index=table.index,
                            row_index=row.index,
                            column_index=j,
                            row_label=row.cells[0],
                            column_label=table.columns[j],
                            caption=table.caption,
                        ),
                    )
                )
                out.facts.append(
                    FinancialFact(
                        fact_id=stable_id("fact", *key),
                        issuer_id=document.issuer_id,
                        version_id=document.version_id,
                        metric=definition.metric,
                        basis=basis,
                        period=PeriodRef.of(period),
                        unit="INR" if money else "INR_per_share",
                        value=value,
                        reported_text=text,
                        reported_value=reported,
                        reported_scale=fact_scale,
                        precision=precision,
                        audit_status=audit,
                        missing_reason=missing,
                        evidence_id=evidence_id,
                    )
                )
    return out

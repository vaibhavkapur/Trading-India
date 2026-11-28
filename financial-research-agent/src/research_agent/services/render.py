"""Markdown rendering of a brief, plus an independent check that every printed figure is cited."""

from __future__ import annotations

import re

from ..domain.ids import iso_utc, ist_display
from ..domain.models import Evidence, ResearchBrief, ResearchClaim
from .brief import format_value

_MARKER = re.compile(r"\[E(\d+)\]")


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _numbering(brief: ResearchBrief) -> dict[str, int]:
    ordered = [e for c in brief.claims for e in c.evidence_ids] + [
        e for f in brief.flags for e in f.evidence_ids
    ]
    return {evidence_id: n for n, evidence_id in enumerate(dict.fromkeys(ordered), start=1)}


def _markers(evidence_ids: list[str], numbers: dict[str, int]) -> str:
    return " ".join(f"[E{numbers[e]}]" for e in evidence_ids) or "—"


def _value_cell(claim: ResearchClaim) -> str:
    if claim.value is None or claim.unit is None:
        return "—"
    text = format_value(claim.value, claim.unit)
    if claim.kind == "reported" and claim.observations:
        lead = claim.observations[0]
        scale = f", ₹ {lead.reported_scale}" if lead.reported_scale != "unit" else ""
        text += f" (reported as {lead.reported_text}{scale})"
    return text


def _status_cell(claim: ResearchClaim, numbers: dict[str, int]) -> str:
    if claim.status == "contradiction":
        parts = [f"{format_value(o.value, o.unit)} [E{numbers[o.evidence_id]}]" for o in claim.observations]
        return "contradiction: " + " vs ".join(parts)
    if claim.status in ("missing", "not_meaningful"):
        return f"{claim.status.replace('_', ' ')}: {claim.reason}"
    return claim.status


def _evidence_line(number: int, item: Evidence) -> str:
    where = ""
    if item.locator is not None:
        where = f' Table {item.locator.table_index}, row "{item.locator.row_label}", column "{item.locator.column_label}".'
    return (
        f"- **[E{number}]** {item.title} (`{item.version_id}`), published {ist_display(item.published_at)}.{where} "
        f"Quote: `{item.quote}` Source: <{item.source_url}> `{item.hash[:19]}…`"
    )


def render_markdown(brief: ResearchBrief) -> str:
    numbers = _numbering(brief)
    listings = ", ".join(f"{i.exchange}:{i.symbol}" for i in brief.issuer.instruments) or "no active listing"
    lines = [
        f"# Research brief: {brief.issuer.name}",
        "",
        f"> {brief.disclaimer}",
        "",
        f"- **Issuer:** {brief.issuer.name} ({listings})",
        f"- **As of:** {ist_display(brief.request.as_of)} ({iso_utc(brief.request.as_of)})",
        f"- **Basis:** {brief.request.basis}",
        f"- **Brief ID:** `{brief.brief_id}`",
        "",
        "## Reported figures",
    ]
    for period in brief.request.periods:
        lines += ["", f"### {period.label} ({period.kind.replace('_', ' ')} ended {period.end:%d %b %Y})", ""]
        lines += ["| Metric | Value | Status | Evidence |", "|---|---|---|---|"]
        for claim in brief.claims:
            if claim.kind == "reported" and claim.period == period:
                lines.append(
                    f"| {_cell(claim.label or claim.metric or '')} | {_cell(_value_cell(claim))} | {_cell(_status_cell(claim, numbers))} "
                    f"| {_markers(claim.evidence_ids, numbers)} |"
                )
    derived = [c for c in brief.claims if c.kind == "derived"]
    if derived:
        lines += [
            "",
            "## Derived figures",
            "",
            "| Measure | Period | Value | Status | Evidence |",
            "|---|---|---|---|---|",
        ]
        for claim in derived:
            label = claim.label or claim.metric or ""
            period_label = claim.period.label if claim.period else ""
            lines.append(
                f"| {_cell(label)} | {period_label} | {_cell(_value_cell(claim))} "
                f"| {_cell(_status_cell(claim, numbers))} | {_markers(claim.evidence_ids, numbers)} |"
            )
        lines += ["", "Formulas: " + "; ".join(dict.fromkeys(c.formula for c in derived if c.formula)) + "."]
    passages = [c for c in brief.claims if c.kind == "passage"]
    if passages:
        lines += ["", "## Passages", ""]
        lines += [f"- {c.statement} {_markers(c.evidence_ids, numbers)}".rstrip(" —") for c in passages]
    lines += ["", "## Flags", ""]
    if brief.flags:
        for flag in brief.flags:
            cited = _markers(flag.evidence_ids, numbers)
            lines.append(
                f"- **{flag.severity}** `{flag.code}`: {flag.message}" + (f" {cited}" if cited != "—" else "")
            )
    else:
        lines.append("- None.")
    lines += ["", "## Evidence", ""]
    lines += [_evidence_line(n, brief.evidence[e]) for e, n in numbers.items()] or ["- None cited."]
    lines += ["", "## Documents considered", ""]
    for document in brief.documents:
        lines.append(
            f"- `{document.version_id}` ({document.role}): {document.title}, published "
            f"{ist_display(document.published_at)}, `{document.hash[:19]}…`"
        )
    if not brief.documents:
        lines.append("- None.")
    return "\n".join(lines) + "\n"


def citation_problems(brief: ResearchBrief, markdown: str) -> list[str]:
    """Independent audit used by tests and reports. An empty list means every figure is cited.

    Checks the structured brief (numeric claims cite evidence whose quote contains the reported
    figure) and the rendered text (every table row that prints a figure carries a defined marker).
    """
    problems: list[str] = []
    for claim in brief.claims:
        if claim.value is not None and not claim.evidence_ids:
            problems.append(f"{claim.claim_id}: numeric claim without evidence")
        for evidence_id in claim.evidence_ids:
            if evidence_id not in brief.evidence:
                problems.append(f"{claim.claim_id}: cites unknown evidence {evidence_id}")
        for observation in claim.observations:
            quote = (
                brief.evidence[observation.evidence_id].quote
                if observation.evidence_id in brief.evidence
                else ""
            )
            if observation.reported_text not in quote:
                problems.append(
                    f"{claim.claim_id}: cited quote does not contain {observation.reported_text!r}"
                )
        for item in claim.inputs:
            if not set(item.evidence_ids) <= set(claim.evidence_ids):
                problems.append(f"{claim.claim_id}: derived input is not cited by the claim")
    defined = {
        int(n)
        for line in markdown.splitlines()
        if line.startswith("- **[E")
        for n in _MARKER.findall(line[:12])
    }
    used = {int(n) for n in _MARKER.findall(markdown)}
    if used - defined:
        problems.append(f"markers without an evidence entry: {sorted(used - defined)}")
    value_column = None
    section = ""
    for line in markdown.splitlines():
        if line.startswith("## "):
            section, value_column = line[3:], None
        if section not in ("Reported figures", "Derived figures") or not line.startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if "Value" in cells:
            value_column = cells.index("Value")
        elif (
            value_column is not None
            and not set(line) <= set("|-: ")
            and re.search(r"\d", cells[value_column])
            and not _MARKER.search(cells[-1])
        ):
            problems.append(f"uncited figure in rendered row: {line}")
    return problems

"""Company research brief with contradiction, restatement and missing-data flags.

The brief is assembled only from stored facts and passages that were published by ``as_of``.
Nothing is generated: a figure is either quoted from a cited table cell, computed from cited
figures with a stated formula, or reported as unavailable with the reason.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Optional

from ..adapters.instrument_master import InstrumentResolver
from ..domain.errors import ErrorCode, ResearchError
from ..domain.ids import IST, canonical_json, ist_display, sha256_hex, stable_id
from ..domain.models import (
    BriefRequest,
    DerivedInput,
    Document,
    DocumentRef,
    Evidence,
    FinancialFact,
    Flag,
    Observation,
    PeriodRef,
    ResearchBrief,
    ResearchClaim,
    ResolvedRequest,
)
from ..domain.periods import Period, PeriodError, parse_period
from ..domain.units import NumberFormatError, consistent, format_inr, parse_number, to_base_units
from .catalog import MetricCatalog
from .evidence import EvidenceService
from .point_in_time import Selection, select_versions
from .ports import Store
from .search import SearchService

DISCLAIMER = (
    "Built in fixture mode from synthetic documents. Research output only: not investment advice, "
    "not a recommendation to trade, and not evidence about any real company."
)
_HUNDREDTH = Decimal("0.01")
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
PASSAGES_PER_TOPIC = 2


def format_value(value: Decimal, unit: str) -> str:
    if unit == "percent":
        return f"{value:.2f}%"
    return f"₹{format_inr(value)}" + (" per share" if unit == "INR_per_share" else "")


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


@dataclass
class _Assessment:
    status: str  # supported | contradiction | missing
    value: Optional[Decimal] = None
    unit: Optional[str] = None
    observations: list[Observation] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    reason: Optional[str] = None


class _Builder:
    """State for one brief: indexes over point-in-time facts plus the evidence and flags gathered."""

    def __init__(
        self, service: BriefService, selection: Selection, basis: str, facts: list[FinancialFact]
    ) -> None:
        self.service = service
        self.selection = selection
        self.basis = basis
        self.current = {d.version_id: d for d in selection.current}
        self.superseded = {d.version_id: d for chain in selection.superseded.values() for d in chain}
        self.by_key: dict[tuple[str, str], list[FinancialFact]] = defaultdict(list)
        self.by_version: dict[str, list[FinancialFact]] = defaultdict(list)
        for fact in facts:
            self.by_version[fact.version_id].append(fact)
            if fact.version_id in self.current:
                self.by_key[(fact.metric, fact.period.key)].append(fact)
        self.evidence: dict[str, Evidence] = {}
        self.flags: list[Flag] = []
        self._cache: dict[tuple[str, str], _Assessment] = {}

    def cite(self, evidence_id: str) -> str:
        if evidence_id not in self.evidence:
            item = self.service.store.get_evidence(evidence_id)
            if item is None:
                raise ResearchError(
                    ErrorCode.INTEGRITY_ERROR, f"fact evidence {evidence_id} is missing from the store"
                )
            self.evidence[evidence_id] = item
        return evidence_id

    def bind(self, fact: FinancialFact) -> str:
        """Cite a valued fact, first proving that its value is what the cited quote says.

        The stored value is re-derived from the printed figure and the declared unit, and the
        printed figure must appear in the quoted row of the same document revision.
        """
        evidence_id = self.cite(fact.evidence_id)
        item = self.evidence[evidence_id]
        try:
            number = parse_number(fact.reported_text)
            derived = None if number is None else to_base_units(number.value, fact.reported_scale)
        except (NumberFormatError, ArithmeticError, KeyError):
            derived = None
        if (
            derived is None
            or derived != fact.value
            or item.version_id != fact.version_id
            or fact.reported_text not in item.quote
        ):
            raise ResearchError(
                ErrorCode.INTEGRITY_ERROR, f"fact {fact.fact_id} is not supported by its cited evidence"
            )
        return evidence_id

    def flag(self, code: str, severity: str, message: str, **extra: object) -> None:
        candidate = Flag(code=code, severity=severity, message=message, **extra)
        if candidate not in self.flags:
            self.flags.append(candidate)

    def label(self, metric: str) -> str:
        return self.service.catalog.metrics[metric].label

    # --- one metric for one period -----------------------------------------------------------

    def assess(self, metric: str, period: Period) -> _Assessment:
        key = (metric, period.key)
        if key not in self._cache:
            self._cache[key] = self._assess(metric, period)
        return self._cache[key]

    def _assess(self, metric: str, period: Period) -> _Assessment:
        candidates = self.by_key.get((metric, period.key), [])
        same_basis = [f for f in candidates if f.basis == self.basis]
        valued = sorted(
            (f for f in same_basis if f.value is not None),
            key=lambda f: (f.precision, f.version_id, f.fact_id),
        )
        if not valued:
            return self._missing(candidates, same_basis, period)
        groups: list[list[FinancialFact]] = []
        for fact in valued:  # most precise first, so each group is led by its most precise value
            for group in groups:
                lead = group[0]
                if lead.unit == fact.unit and consistent(
                    lead.value, lead.precision, fact.value, fact.precision
                ):
                    group.append(fact)
                    break
            else:
                groups.append([fact])
        observations = [
            Observation(
                value=f.value,
                unit=f.unit,
                reported_text=f.reported_text,
                reported_scale=f.reported_scale,
                version_id=f.version_id,
                fact_id=f.fact_id,
                evidence_id=self.bind(f),
            )
            for f in valued
        ]
        evidence_ids = _unique([o.evidence_id for o in observations])
        for fact in valued:
            self._flag_restatement(fact, metric, period)
        where = f"{self.label(metric)} ({self.basis}, {period.label})"
        if len(groups) == 1:
            return _Assessment("supported", valued[0].value, valued[0].unit, observations, evidence_ids)
        values = "; ".join(f"{format_value(o.value, o.unit)} in {o.version_id}" for o in observations)
        self.flag(
            "contradiction",
            "critical",
            f"{where}: current documents disagree ({values}). No single value is asserted.",
            metric=metric,
            period=period.key,
            version_ids=_unique([o.version_id for o in observations]),
            evidence_ids=evidence_ids,
        )
        return _Assessment("contradiction", None, None, observations, evidence_ids, "sources_disagree")

    def _missing(
        self, candidates: list[FinancialFact], same_basis: list[FinancialFact], period: Period
    ) -> _Assessment:
        blanks = [f for f in same_basis if f.value is None]
        if blanks:
            ids = _unique([self.cite(f.evidence_id) for f in blanks])
            reason = (
                "unparseable_in_source"
                if all(f.missing_reason == "unparseable" for f in blanks)
                else "reported_blank_in_source"
            )
            return _Assessment("missing", evidence_ids=ids, reason=reason)
        other = sorted({f.basis for f in candidates if f.basis != self.basis and f.value is not None})
        if other:
            return _Assessment("missing", reason="only_reported_on_other_basis:" + ",".join(other))
        blocking = [
            d.version_id
            for d in self.selection.inaccessible
            if d.period_end is None or period.end <= d.period_end
        ]
        if blocking:
            return _Assessment("missing", reason="document_inaccessible:" + ",".join(blocking))
        return _Assessment("missing", reason="no_evidence")

    def _flag_restatement(self, fact: FinancialFact, metric: str, period: Period) -> None:
        document = self.current[fact.version_id]
        earlier = self.selection.superseded.get(document.document_id)
        if not earlier:
            return
        prior_document = earlier[0]
        prior = [
            f
            for f in self.by_version.get(prior_document.version_id, [])
            if f.metric == metric and f.basis == fact.basis and f.period.key == period.key
        ]
        if not prior or prior[0].value == fact.value:
            return
        before = format_value(prior[0].value, prior[0].unit) if prior[0].value is not None else "not reported"
        self.flag(
            "restatement",
            "warning",
            f"{self.label(metric)} ({fact.basis}, {period.label}) was restated from {before} in "
            f"{prior_document.version_id} to {format_value(fact.value, fact.unit)} in {document.version_id}. "
            "The earlier revision is preserved and still answers queries dated before the restatement.",
            metric=metric,
            period=period.key,
            version_ids=[prior_document.version_id, document.version_id],
            evidence_ids=[self.bind(prior[0]), self.bind(fact)],
        )


class BriefService:
    def __init__(
        self,
        store: Store,
        instruments: InstrumentResolver,
        catalog: MetricCatalog,
        search: SearchService,
        evidence: EvidenceService,
        stale_after_days: int,
        mode: str,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.store = store
        self.instruments = instruments
        self.catalog = catalog
        self.search = search
        self.evidence = evidence
        self.stale_after_days = stale_after_days
        self.mode = mode
        self.clock = clock

    def get(self, brief_id: str) -> ResearchBrief:
        body = self.store.get_brief(brief_id)
        if body is None:
            raise ResearchError(ErrorCode.NOT_FOUND, "no such brief")
        return ResearchBrief.model_validate_json(body)

    def build(self, request: BriefRequest) -> ResearchBrief:
        as_of = request.as_of
        issuer = self.instruments.resolve(request.issuer, as_of.astimezone(IST).date())
        try:
            periods = list(dict.fromkeys(parse_period(p) for p in request.periods))
        except PeriodError as exc:
            raise ResearchError(ErrorCode.INVALID_INPUT, str(exc)) from exc
        metrics = _unique(list(request.metrics or self.catalog.model.brief_defaults))
        for metric in metrics:
            self.catalog.require(metric)

        selection = select_versions(self.store.list_documents(issuer.issuer_id, as_of), as_of)
        history = [d.version_id for chain in selection.superseded.values() for d in chain]
        facts = self.store.facts_for_versions([*selection.current_ids, *history])
        builder = _Builder(self, selection, request.basis, facts)

        claims: list[ResearchClaim] = []
        for period in periods:
            for metric in metrics:
                claims.append(self._reported_claim(builder, metric, period))
        for period in periods:
            claims.extend(self._derived_claims(builder, metrics, period))
        for topic in _unique(list(request.topics)):
            claims.extend(self._passage_claims(builder, topic, as_of, issuer.issuer_id))
        self._document_flags(builder, as_of)

        self.evidence.verify(builder.evidence.values())  # fail closed before anything is returned
        cited_versions = {e.version_id for e in builder.evidence.values()}
        documents = [self._document_ref(d, "current") for d in selection.current]
        documents += [
            self._document_ref(d, "superseded")
            for d in sorted(builder.superseded.values(), key=lambda d: d.version_id)
            if d.version_id in cited_versions
        ]
        flags = sorted(
            builder.flags,
            key=lambda f: (_SEVERITY_ORDER[f.severity], f.code, f.period or "", f.metric or "", f.message),
        )
        resolved = ResolvedRequest(
            issuer_id=issuer.issuer_id,
            as_of=as_of,
            periods=[PeriodRef.of(p) for p in periods],
            basis=request.basis,
            metrics=metrics,
            topics=_unique(list(request.topics)),
        )
        body = {
            "mode": self.mode,
            "request": resolved,
            "issuer": issuer,
            "claims": claims,
            "flags": flags,
            "evidence": dict(sorted(builder.evidence.items())),
            "documents": documents,
            "disclaimer": DISCLAIMER,
        }
        draft = ResearchBrief(brief_id="pending", **body)
        digest = sha256_hex(
            canonical_json(draft.model_dump(mode="json", exclude={"brief_id"})).encode("utf-8")
        )
        brief = draft.model_copy(update={"brief_id": "brf_" + digest[:24]})
        self.store.save_brief(brief.brief_id, brief.model_dump_json(), self.clock())
        self.store.increment("briefs_built")
        for status, count in Counter(c.status for c in claims).items():
            self.store.increment(f"brief_claims_{status}", count)
        for code, count in Counter(f.code for f in flags).items():
            self.store.increment(f"brief_flags_{code}", count)
        return brief

    # --- claims ------------------------------------------------------------------------------

    def _reported_claim(self, builder: _Builder, metric: str, period: Period) -> ResearchClaim:
        result = builder.assess(metric, period)
        where = f"{builder.label(metric)} ({builder.basis}, {period.label})"
        if result.status == "supported":
            lead = result.observations[0]
            detail = f" (reported as {lead.reported_text}" + (
                f" in ₹ {lead.reported_scale})" if lead.reported_scale != "unit" else ")"
            )
            statement = f"{where}: {format_value(result.value, result.unit)}{detail}"
        elif result.status == "contradiction":
            values = " vs ".join(format_value(o.value, o.unit) for o in result.observations)
            statement = f"{where}: sources disagree ({values})"
        else:
            statement = f"{where}: not available ({result.reason})"
            builder.flag(
                "missing_data",
                "warning",
                statement,
                metric=metric,
                period=period.key,
                evidence_ids=result.evidence_ids,
            )
        return ResearchClaim(
            claim_id=stable_id("clm", "reported", metric, builder.basis, period.key),
            kind="reported",
            status=result.status,
            statement=statement,
            label=builder.label(metric),
            metric=metric,
            basis=builder.basis,
            period=PeriodRef.of(period),
            value=result.value,
            unit=result.unit,
            evidence_ids=result.evidence_ids,
            observations=result.observations,
            reason=result.reason,
        )

    def _derived_claims(self, builder: _Builder, metrics: list[str], period: Period) -> list[ResearchClaim]:
        claims = []
        for metric in metrics:
            if metric in self.catalog.model.growth_metrics:
                claims.append(
                    self._ratio_claim(
                        builder,
                        name=f"yoy_growth:{metric}",
                        title=f"Year-on-year growth in {builder.label(metric).lower()}",
                        period=period,
                        numerator=(metric, period),
                        denominator=(metric, period.prior_year()),
                        growth=True,
                    )
                )
        if "net_profit" in metrics and "revenue_from_operations" in metrics:
            claims.append(
                self._ratio_claim(
                    builder,
                    name="net_profit_margin",
                    title="Net profit margin on revenue from operations",
                    period=period,
                    numerator=("net_profit", period),
                    denominator=("revenue_from_operations", period),
                    growth=False,
                )
            )
        return claims

    def _ratio_claim(
        self,
        builder: _Builder,
        name: str,
        title: str,
        period: Period,
        numerator: tuple[str, Period],
        denominator: tuple[str, Period],
        growth: bool,
    ) -> ResearchClaim:
        top, bottom = builder.assess(*numerator), builder.assess(*denominator)
        where = f"{title} ({builder.basis}, {period.label})"
        formula = (
            "(current - prior year) / prior year x 100"
            if growth
            else "net profit / revenue from operations x 100"
        ) + ", rounded half-even to 2 decimal places"
        common = {
            "claim_id": stable_id("clm", "derived", name, builder.basis, period.key),
            "kind": "derived",
            "label": title,
            "metric": name,
            "basis": builder.basis,
            "period": PeriodRef.of(period),
            "formula": formula,
        }
        unsupported = [
            f"{metric}@{p.key}:{result.status}"
            for (metric, p), result in ((numerator, top), (denominator, bottom))
            if result.status != "supported"
        ]
        if unsupported:
            reason = "input_unavailable:" + ",".join(_unique(unsupported))
            statement = f"{where}: not computed ({reason})"
            builder.flag("missing_data", "info", statement, metric=name, period=period.key)
            return ResearchClaim(status="missing", statement=statement, reason=reason, **common)
        evidence_ids = _unique([*top.evidence_ids, *bottom.evidence_ids])
        inputs = [
            DerivedInput(
                metric=metric, period=PeriodRef.of(p), value=result.value, evidence_ids=result.evidence_ids
            )
            for (metric, p), result in ((numerator, top), (denominator, bottom))
        ]
        if bottom.value <= 0:
            reason = "denominator_not_positive"
            return ResearchClaim(
                status="not_meaningful",
                statement=f"{where}: not meaningful ({reason})",
                reason=reason,
                evidence_ids=evidence_ids,
                inputs=inputs,
                **common,
            )
        ratio = (top.value - bottom.value) / bottom.value if growth else top.value / bottom.value
        value = (ratio * 100).quantize(_HUNDREDTH, rounding=ROUND_HALF_EVEN)
        return ResearchClaim(
            status="supported",
            statement=f"{where}: {format_value(value, 'percent')}",
            value=value,
            unit="percent",
            evidence_ids=evidence_ids,
            inputs=inputs,
            **common,
        )

    def _passage_claims(
        self, builder: _Builder, topic: str, as_of: datetime, issuer_id: str
    ) -> list[ResearchClaim]:
        hits = self.search.find(topic, as_of, issuer_id, k=10)
        distinct = {}
        for hit in hits:
            if hit.lexical_rank is not None:  # a quoted passage must share at least one query term
                distinct.setdefault(hit.evidence.quote, hit)  # the same sentence filed twice is quoted once
        usable = sorted(
            list(distinct.values())[:PASSAGES_PER_TOPIC], key=lambda h: h.evidence.published_at, reverse=True
        )
        if not usable:
            statement = f'On "{topic}": no matching passage in the documents available at the as-of time'
            builder.flag("missing_data", "info", statement)
            return [
                ResearchClaim(
                    claim_id=stable_id("clm", "passage", topic, "none"),
                    kind="passage",
                    status="missing",
                    statement=statement,
                    reason="no_matching_passage",
                )
            ]
        claims = []
        for hit in usable:
            builder.evidence[hit.evidence.evidence_id] = hit.evidence
            claims.append(
                ResearchClaim(
                    claim_id=stable_id("clm", "passage", topic, hit.evidence.evidence_id),
                    kind="passage",
                    status="supported",
                    statement=(
                        f'On "{topic}" ({hit.evidence.version_id}, published '
                        f'{ist_display(hit.evidence.published_at)}): "{hit.evidence.quote}"'
                    ),
                    evidence_ids=[hit.evidence.evidence_id],
                )
            )
        return claims

    # --- document-level flags ----------------------------------------------------------------

    def _document_flags(self, builder: _Builder, as_of: datetime) -> None:
        selection = builder.selection
        for document in selection.inaccessible:
            builder.flag(
                "inaccessible_document",
                "critical",
                f"{document.title} ({document.version_id}, published {ist_display(document.published_at)}) could not "
                f"be read: {document.access_reason}. Nothing from it is used and no figures were inferred in its place.",
                version_ids=[document.version_id],
            )
        for document in selection.current:
            for diagnostic in document.diagnostics:
                builder.flag(
                    diagnostic.code,
                    "warning",
                    f"{document.version_id}: {diagnostic.message}",
                    version_ids=[document.version_id],
                )
        if not selection.current:
            builder.flag(
                "no_documents",
                "critical",
                "No readable document for this issuer was published by the as-of time.",
            )
            return
        newest = max(d.published_at for d in selection.current)
        age = (as_of - newest).days
        if age > self.stale_after_days:
            builder.flag(
                "stale_input",
                "warning",
                f"The newest readable document is {age} days older than the as-of time "
                f"(threshold {self.stale_after_days} days); later filings may exist but are not in the store.",
            )

    @staticmethod
    def _document_ref(document: Document, role: str) -> DocumentRef:
        return DocumentRef(
            version_id=document.version_id,
            role=role,
            kind=document.kind,
            title=document.title,
            source_url=document.source_url,
            published_at=document.published_at,
            hash=document.hash,
        )

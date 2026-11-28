"""Versioned data contracts, validated at ingestion and service boundaries.

Invariants that the plan requires are enforced here rather than left to callers:

* monetary values are exact decimals; floats are rejected,
* a numeric claim cannot exist without evidence,
* a brief cannot reference a document published after its ``as_of`` instant.

Annotations use ``typing.Optional``/``List`` because Pydantic evaluates them at runtime on Python 3.9.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from .ids import to_utc
from .periods import Period
from .units import decimal_text

SCHEMA_VERSION = 1

_ID = r"^[a-z0-9][a-z0-9-]{1,79}$"
_HASH = r"^sha256:[0-9a-f]{64}$"
_CODE = r"^[a-z][a-z0-9_]{1,63}$"

Basis = Literal["standalone", "consolidated", "unknown"]
RequestBasis = Literal["standalone", "consolidated"]
DocumentKind = Literal[
    "financial_results", "investor_presentation", "annual_report", "press_release", "announcement"
]
AuditStatus = Literal["audited", "unaudited", "reviewed", "unknown"]
Unit = Literal["INR", "INR_per_share", "percent"]
Scale = Literal["unit", "thousand", "lakh", "million", "crore", "billion"]
PeriodKind = Literal["quarter", "half_year", "nine_months", "year"]


def _no_floats(value: Any) -> Any:
    if isinstance(value, (float, bool)):
        raise ValueError("amounts must be decimal strings or Decimal, never float")
    return value


Dec = Annotated[
    Decimal,
    BeforeValidator(_no_floats),
    PlainSerializer(decimal_text, return_type=str, when_used="json"),
]
UtcDatetime = Annotated[AwareDatetime, AfterValidator(to_utc)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Source registry and ingestion manifest -------------------------------------------------


class SourceEntry(Contract):
    source_id: str = Field(pattern=_ID)
    name: str = Field(min_length=1, max_length=200)
    url_prefixes: List[str] = Field(min_length=1)
    document_kinds: List[DocumentKind] = Field(min_length=1)
    access: Literal["fixture", "disabled"]
    rights_basis: str = Field(min_length=1)
    rights_verified: bool
    notes: Optional[str] = None


class SourceRegistry(Contract):
    schema_version: Literal[1]
    registry_version: str = Field(min_length=1)
    sources: List[SourceEntry] = Field(min_length=1)


class Access(Contract):
    status: Literal["available", "unavailable"] = "available"
    reason: Optional[str] = Field(default=None, pattern=_CODE)
    detail: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _reason_required(self) -> "Access":
        if self.status == "unavailable" and not self.reason:
            raise ValueError("an unavailable document must state a reason code")
        return self


class ManifestEntry(Contract):
    document_id: str = Field(pattern=_ID)
    revision: int = Field(ge=1, le=999)
    supersedes: Optional[str] = None
    issuer_id: str = Field(pattern=_ID)
    source_id: str = Field(pattern=_ID)
    source_url: str = Field(min_length=1, max_length=2000)
    kind: DocumentKind
    title: str = Field(min_length=1, max_length=300)
    published_at: UtcDatetime
    observed_at: UtcDatetime
    period_end: Optional[date] = None
    media_type: str = Field(min_length=1, max_length=100)
    path: Optional[str] = None
    sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    access: Access = Access()

    @model_validator(mode="after")
    def _consistent(self) -> "ManifestEntry":
        if self.observed_at < self.published_at:
            raise ValueError("observed_at cannot precede published_at")
        if self.access.status == "available" and not (self.path and self.sha256):
            raise ValueError("an available document needs both path and sha256")
        expected = None if self.revision == 1 else f"{self.document_id}@{self.revision - 1}"
        if self.supersedes != expected:
            raise ValueError(f"revision {self.revision} must declare supersedes={expected!r}")
        return self


class Manifest(Contract):
    schema_version: Literal[1]
    corpus: str = Field(min_length=1)
    synthetic: bool
    documents: List[ManifestEntry] = Field(min_length=1)


# --- Documents, facts and evidence ----------------------------------------------------------


class Diagnostic(Contract):
    code: str = Field(pattern=_CODE)
    message: str
    table_index: Optional[int] = None


class Document(Contract):
    """One immutable revision of a filing. ``hash`` pins the exact source bytes."""

    schema_version: int = SCHEMA_VERSION
    version_id: str
    document_id: str = Field(pattern=_ID)
    revision: int = Field(ge=1)
    supersedes: Optional[str] = None
    issuer_id: str
    source_id: str
    source_url: str
    kind: DocumentKind
    title: str
    published_at: UtcDatetime
    observed_at: UtcDatetime
    ingested_at: UtcDatetime
    period_end: Optional[date] = None
    media_type: str
    hash: Optional[str] = Field(default=None, pattern=_HASH)
    status: Literal["available", "inaccessible"]
    access_reason: Optional[str] = None
    registry_version: str
    parse_status: Literal["parsed", "unparsed", "not_applicable"]
    diagnostics: List[Diagnostic] = []

    @model_validator(mode="after")
    def _consistent(self) -> "Document":
        if self.status == "available" and self.hash is None:
            raise ValueError("an available document must carry its content hash")
        if self.status == "inaccessible" and not self.access_reason:
            raise ValueError("an inaccessible document must state why")
        return self


class PeriodRef(Contract):
    kind: PeriodKind
    end: date
    key: str
    label: str

    @classmethod
    def of(cls, period: Period) -> "PeriodRef":
        return cls(kind=period.kind, end=period.end, key=period.key, label=period.label)

    def to_period(self) -> Period:
        return Period(self.kind, self.end)


class FinancialFact(Contract):
    """A single reported table cell, normalised to base units (rupees) without rounding."""

    schema_version: int = SCHEMA_VERSION
    fact_id: str
    issuer_id: str
    version_id: str
    metric: str
    basis: Basis
    period: PeriodRef
    unit: Unit
    value: Optional[Dec] = None
    reported_text: str
    reported_value: Optional[Dec] = None
    reported_scale: Scale
    precision: Optional[Dec] = None
    audit_status: AuditStatus = "unknown"
    missing_reason: Optional[Literal["not_reported", "unparseable"]] = None
    evidence_id: str

    @model_validator(mode="after")
    def _value_or_reason(self) -> "FinancialFact":
        if (self.value is None) == (self.missing_reason is None):
            raise ValueError("a fact has either a value or a missing_reason, never both or neither")
        if self.value is not None and (self.reported_value is None or self.precision is None):
            raise ValueError("a valued fact must keep its reported value and precision")
        return self


class TableLocator(Contract):
    table_index: int
    row_index: int
    column_index: int
    row_label: str
    column_label: str
    caption: str


class Evidence(Contract):
    """A verifiable span of a document's canonical text plus its provenance."""

    schema_version: int = SCHEMA_VERSION
    evidence_id: str
    kind: Literal["table_cell", "passage"]
    version_id: str
    document_id: str
    revision: int
    source_id: str
    source_url: str
    title: str
    published_at: UtcDatetime
    hash: str = Field(pattern=_HASH)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    quote: str = Field(min_length=1)
    locator: Optional[TableLocator] = None


# --- Research output ------------------------------------------------------------------------


class Observation(Contract):
    value: Dec
    unit: Unit
    reported_text: str
    reported_scale: Scale
    version_id: str
    fact_id: str
    evidence_id: str


class DerivedInput(Contract):
    metric: str
    period: PeriodRef
    value: Dec
    evidence_ids: List[str] = Field(min_length=1)


class ResearchClaim(Contract):
    """One statement in a brief. A claim that carries a number must cite evidence."""

    schema_version: int = SCHEMA_VERSION
    claim_id: str
    kind: Literal["reported", "derived", "passage"]
    status: Literal["supported", "contradiction", "missing", "not_meaningful"]
    statement: str
    label: Optional[str] = None
    metric: Optional[str] = None
    basis: Optional[RequestBasis] = None
    period: Optional[PeriodRef] = None
    value: Optional[Dec] = None
    unit: Optional[Unit] = None
    evidence_ids: List[str] = []
    observations: List[Observation] = []
    inputs: List[DerivedInput] = []
    formula: Optional[str] = None
    reason: Optional[str] = None

    @model_validator(mode="after")
    def _citation_bound(self) -> "ResearchClaim":
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids must be unique")
        if self.value is not None:
            if not self.evidence_ids:
                raise ValueError("a numeric claim must cite at least one evidence item")
            if self.status != "supported" or self.unit is None:
                raise ValueError("only a supported claim with a unit may carry a value")
        if self.status == "supported":
            if not self.evidence_ids:
                raise ValueError("a supported claim must cite evidence")
            if self.kind != "passage" and self.value is None:
                raise ValueError("a supported reported or derived claim must carry its value")
        if self.status == "contradiction" and len(self.observations) < 2:
            raise ValueError("a contradiction must list the conflicting observations")
        if self.status in ("missing", "not_meaningful") and not self.reason:
            raise ValueError("a claim without a value must explain why")
        cited = set(self.evidence_ids)
        if any(o.evidence_id not in cited for o in self.observations):
            raise ValueError("every observation must be cited by the claim")
        return self


class Flag(Contract):
    code: str = Field(pattern=_CODE)
    severity: Literal["info", "warning", "critical"]
    message: str
    metric: Optional[str] = None
    period: Optional[str] = None
    version_ids: List[str] = []
    evidence_ids: List[str] = []


class InstrumentRef(Contract):
    exchange: str
    symbol: str
    series: Optional[str] = None
    isin: Optional[str] = None


class IssuerRef(Contract):
    issuer_id: str
    name: str
    instruments: List[InstrumentRef] = []


class DocumentRef(Contract):
    version_id: str
    role: Literal["current", "superseded"]
    kind: DocumentKind
    title: str
    source_url: str
    published_at: UtcDatetime
    hash: str = Field(pattern=_HASH)


class BriefRequest(Contract):
    issuer: str = Field(min_length=1, max_length=80)
    as_of: UtcDatetime
    periods: List[str] = Field(min_length=1, max_length=8)
    basis: RequestBasis = "consolidated"
    metrics: Optional[List[str]] = Field(default=None, min_length=1, max_length=20)
    topics: List[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default=[], max_length=5)


class ResolvedRequest(Contract):
    issuer_id: str
    as_of: UtcDatetime
    periods: List[PeriodRef]
    basis: RequestBasis
    metrics: List[str]
    topics: List[str]


class ResearchBrief(Contract):
    schema_version: int = SCHEMA_VERSION
    brief_id: str
    mode: Literal["fixture"]
    request: ResolvedRequest
    issuer: IssuerRef
    claims: List[ResearchClaim]
    flags: List[Flag]
    evidence: Dict[str, Evidence]
    documents: List[DocumentRef]
    disclaimer: str

    @model_validator(mode="after")
    def _grounded_and_point_in_time(self) -> "ResearchBrief":
        known_documents = {d.version_id for d in self.documents}
        for document in self.documents:
            if document.published_at > self.request.as_of:
                raise ValueError(f"{document.version_id} was published after the as_of instant")
        for key, item in self.evidence.items():
            if key != item.evidence_id:
                raise ValueError("evidence map key does not match its evidence_id")
            if item.version_id not in known_documents:
                raise ValueError(f"evidence {key} refers to a document outside this brief")
        cited = [e for c in self.claims for e in c.evidence_ids] + [
            e for f in self.flags for e in f.evidence_ids
        ]
        missing = sorted(set(cited) - set(self.evidence))
        if missing:
            raise ValueError(f"cited evidence is not included in the brief: {missing}")
        return self


# --- Search and ingestion reporting ---------------------------------------------------------


class SearchRequest(Contract):
    query: str = Field(min_length=1, max_length=500)
    as_of: UtcDatetime
    issuer: Optional[str] = Field(default=None, max_length=80)
    k: int = Field(default=5, ge=1, le=20)
    channel: Literal["hybrid", "lexical", "vector"] = "hybrid"


class SearchHit(Contract):
    score: float
    lexical_rank: Optional[int] = None
    vector_rank: Optional[int] = None
    evidence: Evidence


class SearchResponse(Contract):
    schema_version: int = SCHEMA_VERSION
    as_of: UtcDatetime
    channel: str
    hits: List[SearchHit]


class IngestionOutcome(Contract):
    version_id: str
    outcome: Literal["ingested", "unchanged", "inaccessible", "rejected"]
    code: Optional[str] = None
    message: Optional[str] = None
    facts: int = 0
    chunks: int = 0
    diagnostics: List[str] = []


class IngestionReport(Contract):
    schema_version: int = SCHEMA_VERSION
    run_id: str
    correlation_id: str
    status: Literal["completed", "completed_with_errors"]
    manifest_hash: str
    started_at: UtcDatetime
    finished_at: UtcDatetime
    counts: Dict[str, int]
    outcomes: List[IngestionOutcome]

"""Wire contracts shared with the Go policy gate, and the agent's own types.

Every model forbids unknown fields. For data the gate sends, that turns any
drift between the two implementations into a loud failure in the contract
tests. For data a planner produces, it means a model cannot smuggle in a
field such as ``"approved": true``.

Money is integer paise. Timestamps are timezone-aware and serialise as
RFC 3339 UTC with millisecond precision, which is the gate's precision.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer

SCHEMA_VERSION = "1.0"


def rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


Timestamp = Annotated[AwareDatetime, PlainSerializer(rfc3339, return_type=str)]

Side = Literal["BUY", "SELL"]
Product = Literal["CNC", "MIS"]
Exchange = Literal["NSE", "BSE"]
MatchType = Literal["EXACT_KEY", "EXACT_SYMBOL", "SYMBOL_PREFIX", "NAME"]

Paise = Annotated[int, Field(ge=0, le=9_000_000_000_000_000_000)]
ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$"
INSTRUMENT_KEY_PATTERN = r"^[A-Z]{2,8}:[A-Z0-9][A-Z0-9&_.-]{0,47}$"
DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"
Identifier = Annotated[str, Field(pattern=ID_PATTERN)]
Digest = Annotated[str, Field(pattern=DIGEST_PATTERN)]


class Contract(BaseModel):
    """Base for every contract: immutable, and unknown fields are an error."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# --- market and portfolio data (returned by the read-only tools) ----------------


class Instrument(Contract):
    instrument_key: Annotated[str, Field(pattern=INSTRUMENT_KEY_PATTERN)]
    exchange: str
    segment: str
    symbol: str
    series: str
    isin: str | None  # None for instruments that have no ISIN, such as derivatives
    name: str
    lot_size: Annotated[int, Field(gt=0)]
    tick_size_paise: Annotated[int, Field(gt=0)]


class InstrumentRecord(Instrument):
    tradable: bool
    scrip_code: str | None = None

    def instrument(self) -> Instrument:
        return Instrument.model_validate(self.model_dump(exclude={"tradable", "scrip_code"}))


class SearchResult(InstrumentRecord):
    match_type: MatchType

    def record(self) -> InstrumentRecord:
        return InstrumentRecord.model_validate(self.model_dump(exclude={"match_type"}))


class Quote(Contract):
    instrument_key: str
    bid_paise: Paise
    ask_paise: Paise
    ltp_paise: Paise
    prev_close_paise: Paise
    lower_circuit_paise: Paise
    upper_circuit_paise: Paise
    exchange_ts: Timestamp  # when the exchange stamped the quote
    received_at: Timestamp  # when it was received; never merged with exchange_ts
    source: str
    synthetic: bool


class QuoteRef(Contract):
    bid_paise: Paise
    ask_paise: Paise
    ltp_paise: Paise
    exchange_ts: Timestamp
    received_at: Timestamp
    source: str


class Funds(Contract):
    cash_paise: int
    blocked_paise: int
    available_paise: int


class Holding(Contract):
    isin: str
    quantity: int
    avg_price_paise: int


class Position(Contract):
    instrument_key: str
    product: str
    net_quantity: int
    buy_quantity: int
    sell_quantity: int


class Fill(Contract):
    fill_id: str
    quantity: int
    price_paise: int
    exchange_ts: Timestamp
    received_at: Timestamp


class VenueOrder(Contract):
    client_order_id: str
    venue_order_id: str
    terms_hash: str
    instrument_key: str
    exchange: str
    isin: str | None
    side: str
    product: str
    order_type: str
    quantity: int
    limit_price_paise: int | None
    status: str
    filled_quantity: int
    avg_fill_price_paise: int | None
    charges_paise: int | None
    fills: list[Fill]
    reject_reason: str = ""
    trading_date: str
    placed_at: Timestamp
    updated_at: Timestamp


class BrokerEnvelope(Contract):
    """Read-tool envelope: BrokerResult(as_of, scope, partial, source)."""

    schema_version: str
    as_of: Timestamp
    scope: str
    partial: bool
    source: str
    data: Any


# --- proposal, decision, approval, execution -------------------------------------


class OrderProposal(Contract):
    schema_version: str = SCHEMA_VERSION
    proposal_id: Identifier
    intent_id: Identifier
    correlation_id: Identifier
    account_id: Identifier
    principal_id: Identifier
    agent_id: Identifier
    mode: Literal["fixture", "paper", "sandbox", "live_read_only"]
    instrument: Instrument
    side: Side
    product: Literal["CNC", "MIS", "NRML"]
    order_type: Literal["LIMIT", "MARKET"]
    validity: Literal["DAY", "IOC"]
    quantity: Annotated[int, Field(gt=0)]
    limit_price_paise: Annotated[int, Field(gt=0)] | None
    price_basis: Literal["USER_LIMIT", "TOUCH", "NONE"]
    notional_paise: Paise
    reference_quote: QuoteRef
    evidence: dict[str, Any] | None  # the gate omits the body in decision inputs
    evidence_digest: Digest
    supersedes: Identifier | None
    created_at: Timestamp
    expires_at: Timestamp
    terms_hash: Digest | Literal[""] = ""


class Check(Contract):
    code: str
    category: str
    passed: bool
    detail: str
    observed: str = ""
    limit: str = ""


class ChargeLine(Contract):
    code: str
    amount_paise: int


class ChargeEstimate(Contract):
    total_paise: int
    breakdown: list[ChargeLine]
    schedule_id: str
    schedule_version: str
    synthetic: bool


class PolicyDecision(Contract):
    schema_version: str
    decision_id: str
    proposal_id: str
    terms_hash: str
    stage: Literal["PRE_APPROVAL", "PRE_EXECUTION"]
    result: Literal["ALLOW", "DENY"]
    policy_id: str
    policy_version: str
    policy_hash: str
    fee_schedule_hash: str
    checks: list[Check]
    violations: list[str]
    charges: ChargeEstimate | None  # None when no schedule applies: unknown, not zero
    quote_age_ms: int | None  # None when no quote was available
    inputs: dict[str, Any]  # opaque here; the gate replays decisions from it
    evaluated_at: Timestamp

    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]


class Approval(Contract):
    schema_version: str
    approval_id: str
    proposal_id: str
    terms_hash: str
    account_id: str
    approver_id: str
    decision: Literal["APPROVE", "REJECT"]
    status: Literal["ISSUED", "CONSUMED", "REVOKED", "REJECTED"]
    nonce: str
    issued_at: Timestamp
    expires_at: Timestamp
    consumed_at: Timestamp | None
    execution_id: str | None


class PaperExecution(Contract):
    schema_version: str
    execution_id: str
    proposal_id: str
    approval_id: str
    terms_hash: str
    correlation_id: str
    decision_id: str
    mode: str
    environment: Literal["PAPER_SIMULATED"]
    client_order_id: str
    venue_order_id: str | None
    outcome: Literal["ACKED", "REJECTED", "NOT_PLACED", "UNKNOWN"]
    status: Literal["SUBMITTING", "OPEN", "PARTIALLY_FILLED", "COMPLETE", "REJECTED", "NOT_PLACED", "UNKNOWN"]
    instrument_key: str
    side: str
    product: str
    order_type: str
    quantity: int
    limit_price_paise: int | None
    filled_quantity: int
    avg_fill_price_paise: int | None
    charges_paise: int | None
    fills: list[Fill]
    reject_reason: str = ""
    submitted_at: Timestamp
    updated_at: Timestamp


ProposalStatus = Literal[
    "POLICY_DENIED", "AWAITING_APPROVAL", "APPROVED", "REJECTED", "SUBMITTED", "EXPIRED", "SUPERSEDED"
]


class ProposalView(Contract):
    proposal: OrderProposal
    status: ProposalStatus
    decision: PolicyDecision | None
    decisions: list[PolicyDecision]
    approval: Approval | None
    execution: PaperExecution | None
    superseded_by: str = ""
    registered_at: Timestamp

    @property
    def proposal_id(self) -> str:
        return self.proposal.proposal_id

    @property
    def terms_hash(self) -> str:
        return self.proposal.terms_hash


class DecideResponse(Contract):
    approval: Approval
    approval_token: str | None = Field(repr=False)
    proposal: ProposalView


class GateTime(Contract):
    schema_version: str
    now: Timestamp
    mode: str
    account_id: str
    principal_id: str


class AuditEvent(Contract):
    seq: int
    event_id: str
    ts: Timestamp
    correlation_id: str
    proposal_id: str = ""
    actor: str
    type: str
    payload: Any
    prev_hash: str
    hash: str


# --- the agent's own types ---------------------------------------------------------


class IntentDraft(BaseModel):
    """What a planner must return. Strict: no coercion, no extra fields.

    Every field is a claim about what the user asked for. None of them is
    trusted until it has been grounded in the user's own words.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    action: Literal["BUY", "SELL", "NONE"]
    symbol_query: (
        Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9:&_. -]*$")] | None
    ) = None
    exchange: Exchange | None = None
    quantity: Annotated[int, Field(gt=0, le=10_000_000)] | None = None
    amount_paise: Annotated[int, Field(gt=0, le=10**15)] | None = None
    product: Product | None = None
    limit_price_paise: Annotated[int, Field(gt=0, le=10**12)] | None = None
    rationale: Annotated[str, Field(max_length=500)] = ""


class Selections(Contract):
    """Structured answers to an earlier clarification, chosen by the user."""

    instrument_key: Annotated[str, Field(pattern=INSTRUMENT_KEY_PATTERN)] | None = None
    product: Product | None = None


class IntentRequest(Contract):
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    selections: Selections = Selections()
    # Set by the console when the user revises an earlier proposal. The gate
    # then retires that proposal and revokes any approval issued for it.
    supersedes: Identifier | None = None


class TradeIntent(Contract):
    schema_version: str = SCHEMA_VERSION
    intent_id: Identifier
    correlation_id: Identifier
    principal_id: Identifier
    account_id: Identifier
    text: str
    planner: str
    draft: IntentDraft
    selections: Selections
    received_at: Timestamp


class ToolSpec(Contract):
    name: str
    description: str
    parameters: dict[str, Any]
    read_only: Literal[True] = True


class ToolRequest(BaseModel):
    """A planner's request to call a tool. The gateway decides whether to."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    tool: Annotated[str, Field(min_length=1, max_length=64)]
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(Contract):
    tool: str
    arguments: dict[str, Any]
    as_of: Timestamp
    scope: str
    partial: bool
    source: str
    data: Any
    result_digest: Digest


class ToolCallRecord(Contract):
    tool: str
    arguments: dict[str, Any]
    requested_by: Literal["planner", "orchestrator"]
    as_of: Timestamp
    source: str
    partial: bool
    result_digest: Digest


class Sizing(Contract):
    basis: Literal["USER_QUANTITY", "AMOUNT"]
    quantity: int
    amount_paise: int | None
    price_used_paise: int
    lot_size: int


class ResearchEvidence(Contract):
    """Everything the proposal was derived from. Hashed into the terms."""

    schema_version: str = SCHEMA_VERSION
    intent_id: Identifier
    correlation_id: Identifier
    request_text: str
    planner: str
    intent: IntentDraft
    selections: Selections
    instrument: InstrumentRecord
    quote: Quote
    funds: Funds | None  # None means "not available", never "zero"
    held_quantity: int | None
    sizing: Sizing
    price_basis: Literal["USER_LIMIT", "TOUCH"]
    tool_calls: list[ToolCallRecord]
    warnings: list[str]
    untrusted_narrative: str  # planner prose; shown to the user, never acted on
    generated_at: Timestamp


class ClarificationOption(Contract):
    value: str
    label: str


class Clarification(Contract):
    field: Literal["request", "side", "instrument", "quantity", "product", "price"]
    code: str
    question: str
    options: list[ClarificationOption] = Field(default_factory=list)


class Refusal(Contract):
    code: str
    message: str


OutcomeStatus = Literal["PROPOSED", "POLICY_DENIED", "NEEDS_CLARIFICATION", "REFUSED", "NO_ACTION"]


class AgentOutcome(Contract):
    """The agent's whole answer. It never contains an approval or an order."""

    schema_version: str = SCHEMA_VERSION
    status: OutcomeStatus
    correlation_id: Identifier
    summary: str
    intent: TradeIntent | None = None
    clarification: Clarification | None = None
    refusal: Refusal | None = None
    proposal: ProposalView | None = None
    warnings: list[str] = Field(default_factory=list)

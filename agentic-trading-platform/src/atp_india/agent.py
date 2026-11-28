"""The orchestrator: request -> intent -> research -> immutable proposal.

The planner supplies a draft. Everything that decides what would trade is
done here, by code: grounding the draft in the user's words, resolving the
instrument, pricing, sizing, and sealing the proposal. The result is handed
to the policy gate, which evaluates it and waits for a human.

This module can reach two ports only (``BrokerReadTools`` and ``PolicyGate``).
Neither has an operation that approves or executes, so there is nothing here
that could place an order.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, NoReturn

from pydantic import TypeAdapter, ValidationError

from atp_india.domain import grounding
from atp_india.domain.hashing import seal
from atp_india.domain.models import (
    AgentOutcome,
    Clarification,
    ClarificationOption,
    Funds,
    GateTime,
    Holding,
    InstrumentRecord,
    IntentDraft,
    IntentRequest,
    OrderProposal,
    ProposalView,
    Quote,
    QuoteRef,
    Refusal,
    ResearchEvidence,
    SearchResult,
    Sizing,
    ToolCallRecord,
    ToolRequest,
    ToolResult,
    TradeIntent,
    rfc3339,
)
from atp_india.domain.money import format_inr
from atp_india.domain.parsing import parse
from atp_india.domain.resolution import (
    Resolution,
    display_text,
    quantity_for_amount,
    resolve,
    resolve_selection,
)
from atp_india.errors import (
    AgentError,
    GateError,
    GateUnavailable,
    PlannerOutputError,
    ToolRefused,
    ToolUnavailable,
)
from atp_india.planner.base import Planner, PlannerContext
from atp_india.ports import BrokerReadTools, PolicyGate
from atp_india.tools import Requester, ToolGateway

_SEARCH_RESULTS = TypeAdapter(list[SearchResult])
_HOLDINGS = TypeAdapter(list[Holding])
_MAX_AUDIT_TEXT = 1000

_QUESTIONS: dict[str, str] = {
    "side": "Do you want to buy or sell? Please give one instruction for one order.",
    "instrument": "Which instrument do you mean? Please give its exchange and symbol, for example NSE:MERUBANK.",
    "quantity": "How many shares, or what rupee amount? Please give one plain number.",
    "product": "Is this a delivery (CNC) or an intraday (MIS) order?",
    "price": "At what limit price? Give one rupee figure, or leave the price out to use the current best quote.",
    "request": "Please restate the request as one buy or sell order.",
}
_PRODUCT_OPTIONS = [
    ClarificationOption(value="CNC", label="CNC - delivery"),
    ClarificationOption(value="MIS", label="MIS - intraday"),
]


@dataclass
class _Run:
    """State for one request."""

    correlation_id: str
    intent_id: str
    text: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    intent: TradeIntent | None = None


class _Stop(Exception):
    """Ends a run with a finished outcome."""

    def __init__(self, outcome: AgentOutcome) -> None:
        super().__init__(outcome.status)
        self.outcome = outcome


class Agent:
    def __init__(
        self,
        planner: Planner,
        broker: BrokerReadTools,
        gate: PolicyGate,
        *,
        agent_id: str,
        max_planner_steps: int = 10,
        proposal_ttl_seconds: int = 300,
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self._planner = planner
        self._tools = ToolGateway(broker)
        self._gate = gate
        self._agent_id = agent_id
        self._max_steps = max_planner_steps
        self._ttl = timedelta(seconds=proposal_ttl_seconds)
        self._new_id = new_id or (lambda: uuid.uuid4().hex)

    @property
    def planner_name(self) -> str:
        return self._planner.name

    # --- entry point -------------------------------------------------------------

    def handle(self, request: IntentRequest) -> AgentOutcome:
        """Process one request. Raises ``GateUnavailable`` if nothing can be audited."""
        run = _Run(
            correlation_id=f"cor-{self._new_id()}", intent_id=f"int-{self._new_id()}", text=request.text
        )
        clock = self._gate.time()
        self._audit(
            run,
            "agent.intent.received",
            {
                "intent_id": run.intent_id,
                "request_text": request.text[:_MAX_AUDIT_TEXT],
                "selections": request.selections.model_dump(mode="json"),
                "supersedes": request.supersedes,
                "planner": self._planner.name,
                "principal_id": clock.principal_id,
                "account_id": clock.account_id,
            },
        )
        try:
            return self._process(request, run, clock)
        except _Stop as stop:
            return stop.outcome
        except ToolRefused as exc:
            return self._refuse(run, exc.code, exc.message)
        except ToolUnavailable as exc:
            return self._refuse(run, "DATA_UNAVAILABLE", f"required data could not be read ({exc.code})")
        except PlannerOutputError as exc:
            return self._refuse(run, exc.code, exc.message)
        except GateError as exc:
            return self._refuse(run, exc.code, f"the policy gate refused the proposal: {exc.message}")

    # --- pipeline ----------------------------------------------------------------

    def _process(self, request: IntentRequest, run: _Run, clock: GateTime) -> AgentOutcome:
        draft = self._plan(request, run)
        reading = parse(request.text)
        selections = request.selections
        run.intent = TradeIntent(
            intent_id=run.intent_id,
            correlation_id=run.correlation_id,
            principal_id=clock.principal_id,
            account_id=clock.account_id,
            text=request.text,
            planner=self._planner.name,
            draft=draft,
            selections=selections,
            received_at=clock.now,
        )

        findings = grounding.check(draft, reading, selections)
        if findings:
            first = findings[0]
            self._clarify(
                run,
                first.field,
                first.code,
                f"{first.detail[0].upper()}{first.detail[1:]}. {_QUESTIONS[first.field]}",
                details=[f"{f.field}: {f.code}" for f in findings],
            )

        if draft.action == "NONE":
            return self._no_action(run, draft, selections.instrument_key)

        # Instrument first, so the user sees real options before other questions.
        record = self._resolve(run, draft, selections.instrument_key)
        if draft.quantity is None and draft.amount_paise is None:
            self._clarify(run, "quantity", "QUANTITY_MISSING", _QUESTIONS["quantity"])
        product = draft.product or selections.product
        if product is None:
            self._clarify(run, "product", "PRODUCT_MISSING", _QUESTIONS["product"], options=_PRODUCT_OPTIONS)
        if not record.tradable:
            return self._refuse(
                run, "INSTRUMENT_NOT_TRADABLE", f"{record.instrument_key} is not available for trading"
            )

        quote = self._quote(run, record.instrument_key)
        if draft.limit_price_paise is not None:
            price, basis = draft.limit_price_paise, "USER_LIMIT"
        else:
            price, basis = (quote.ask_paise if draft.action == "BUY" else quote.bid_paise), "TOUCH"
        if price <= 0:
            return self._refuse(
                run, "DATA_UNAVAILABLE", "the quote has no usable price on that side of the book"
            )

        if draft.quantity is not None:
            quantity = draft.quantity
            sizing = Sizing(
                basis="USER_QUANTITY",
                quantity=quantity,
                amount_paise=None,
                price_used_paise=price,
                lot_size=record.lot_size,
            )
        elif draft.amount_paise is not None:
            quantity = quantity_for_amount(draft.amount_paise, price, record.lot_size)
            if quantity <= 0:
                self._clarify(
                    run,
                    "quantity",
                    "AMOUNT_TOO_SMALL",
                    f"{format_inr(draft.amount_paise)} does not buy one lot of {record.instrument_key} "
                    f"at {format_inr(price)}. Please give a larger amount or a quantity.",
                )
            sizing = Sizing(
                basis="AMOUNT",
                quantity=quantity,
                amount_paise=draft.amount_paise,
                price_used_paise=price,
                lot_size=record.lot_size,
            )
        else:
            self._clarify(run, "quantity", "QUANTITY_MISSING", _QUESTIONS["quantity"])

        funds, held = self._portfolio(run, record)
        run.warnings.append(
            "Instrument names and planner notes are untrusted text; they are shown, never acted on."
        )

        # Stamp with the gate's clock, read as late as possible.
        now = self._gate.time().now
        evidence = ResearchEvidence(
            intent_id=run.intent_id,
            correlation_id=run.correlation_id,
            request_text=request.text,
            planner=self._planner.name,
            intent=draft,
            selections=selections,
            instrument=record,
            quote=quote,
            funds=funds,
            held_quantity=held,
            sizing=sizing,
            price_basis=basis,
            tool_calls=run.tool_calls,
            warnings=run.warnings,
            untrusted_narrative=display_text(draft.rationale, 240),
            generated_at=now,
        )
        proposal = seal(
            OrderProposal(
                proposal_id=f"prop-{self._new_id()}",
                intent_id=run.intent_id,
                correlation_id=run.correlation_id,
                account_id=clock.account_id,
                principal_id=clock.principal_id,
                agent_id=self._agent_id,
                mode=clock.mode,
                instrument=record.instrument(),
                side=draft.action,
                product=product,
                order_type="LIMIT",
                validity="DAY",
                quantity=quantity,
                limit_price_paise=price,
                price_basis=basis,
                notional_paise=quantity * price,
                reference_quote=QuoteRef(
                    bid_paise=quote.bid_paise,
                    ask_paise=quote.ask_paise,
                    ltp_paise=quote.ltp_paise,
                    exchange_ts=quote.exchange_ts,
                    received_at=quote.received_at,
                    source=quote.source,
                ),
                evidence=evidence.model_dump(mode="json"),
                evidence_digest="sha256:" + "0" * 64,  # replaced by seal()
                supersedes=request.supersedes,
                created_at=now,
                expires_at=now + self._ttl,
            )
        )
        self._audit(
            run,
            "agent.proposal.built",
            {
                "proposal_id": proposal.proposal_id,
                "terms_hash": proposal.terms_hash,
                "evidence_digest": proposal.evidence_digest,
                "supersedes": proposal.supersedes,
            },
            proposal_id=proposal.proposal_id,
        )
        view = self._gate.register(proposal)
        if view.proposal.terms_hash != proposal.terms_hash:
            raise GateUnavailable("the gate returned a proposal with different terms from the one sent")
        return self._proposed(run, view)

    def _plan(self, request: IntentRequest, run: _Run) -> IntentDraft:
        """Run the planner for a bounded number of steps."""
        specs = tuple(self._tools.specs())
        observations: list[ToolResult] = []
        for _ in range(self._max_steps):
            step = self._planner.next_step(
                PlannerContext(
                    text=request.text,
                    selections=request.selections,
                    tools=specs,
                    observations=tuple(observations),
                )
            )
            if isinstance(step, IntentDraft):
                # Revalidate: a planner may have built the object without validation.
                try:
                    return IntentDraft.model_validate(step.model_dump(warnings=False))
                except ValidationError as exc:
                    raise PlannerOutputError("the planner's draft does not fit the intent contract") from exc
            if not isinstance(step, ToolRequest):
                raise PlannerOutputError(
                    "the planner returned something that is neither a tool request nor a draft"
                )
            observations.append(self._call(run, step.tool, step.arguments, requested_by="planner"))
        raise PlannerOutputError(f"the planner did not finish within {self._max_steps} steps")

    def _call(
        self, run: _Run, tool: str, arguments: dict[str, Any], requested_by: Requester = "orchestrator"
    ) -> ToolResult:
        try:
            result = self._tools.call(tool, arguments)
        except ToolRefused as exc:
            self._audit(
                run,
                "agent.tool.refused",
                {
                    "tool": display_text(str(tool), 64),
                    "requested_by": requested_by,
                    "code": exc.code,
                    "reason": exc.message,
                },
            )
            raise
        record = ToolCallRecord(
            tool=result.tool,
            arguments=result.arguments,
            requested_by=requested_by,
            as_of=result.as_of,
            source=result.source,
            partial=result.partial,
            result_digest=result.result_digest,
        )
        run.tool_calls.append(record)
        self._audit(run, "agent.tool.called", record.model_dump(mode="json"))
        return result

    def _search(self, run: _Run, query: str, exchange: str | None) -> list[SearchResult]:
        arguments: dict[str, Any] = {"query": query}
        if exchange:
            arguments["exchange"] = exchange
        try:
            return _SEARCH_RESULTS.validate_python(self._call(run, "search_instruments", arguments).data)
        except ValidationError as exc:
            raise ToolUnavailable(
                "TOOL_DATA_INVALID", "instrument search returned an unexpected shape"
            ) from exc

    def _quote(self, run: _Run, instrument_key: str) -> Quote:
        try:
            return Quote.model_validate(self._call(run, "get_quote", {"instrument_key": instrument_key}).data)
        except ValidationError as exc:
            raise ToolUnavailable("TOOL_DATA_INVALID", "the quote returned an unexpected shape") from exc

    def _resolve(self, run: _Run, draft: IntentDraft, selected_key: str | None) -> InstrumentRecord:
        resolution: Resolution
        if selected_key:
            resolution = resolve_selection(self._search(run, selected_key, None), selected_key)
        elif draft.symbol_query:
            resolution = resolve(self._search(run, draft.symbol_query, draft.exchange))
        else:
            resolution = Resolution(None, "INSTRUMENT_MISSING")
        if resolution.record is None:
            questions = {
                "INSTRUMENT_AMBIGUOUS": "That symbol is listed in more than one place. Which one do you mean?",
                "INSTRUMENT_NOT_EXACT": "No instrument has exactly that symbol. Did you mean one of these?",
                "INSTRUMENT_NOT_FOUND": "No instrument matches that name. " + _QUESTIONS["instrument"],
                "INSTRUMENT_MISSING": _QUESTIONS["instrument"],
            }
            self._clarify(
                run,
                "instrument",
                resolution.code,
                questions[resolution.code],
                options=list(resolution.options),
            )
        return resolution.record

    def _portfolio(self, run: _Run, record: InstrumentRecord) -> tuple[Funds | None, int | None]:
        """Account context for the evidence. Unknown stays unknown, never zero."""
        funds: Funds | None = None
        held: int | None = None
        try:
            funds = Funds.model_validate(self._call(run, "get_funds", {}).data)
        except (ToolUnavailable, ValidationError):
            run.warnings.append("Funds could not be read; the gate checks funds itself and fails closed.")
        try:
            holdings = _HOLDINGS.validate_python(self._call(run, "get_holdings", {}).data)
            held = None if record.isin is None else sum(h.quantity for h in holdings if h.isin == record.isin)
        except (ToolUnavailable, ValidationError):
            run.warnings.append(
                "Holdings could not be read; the gate checks holdings itself and fails closed."
            )
        return funds, held

    # --- outcomes ----------------------------------------------------------------

    def _audit(self, run: _Run, event_type: str, payload: dict[str, Any], proposal_id: str = "") -> None:
        self._gate.append_event(run.correlation_id, event_type, payload, proposal_id)

    def _clarify(
        self,
        run: _Run,
        field_name: grounding.Field,
        code: str,
        question: str,
        options: list[ClarificationOption] | None = None,
        details: list[str] | None = None,
    ) -> NoReturn:
        clarification = Clarification(field=field_name, code=code, question=question, options=options or [])
        self._audit(
            run,
            "agent.clarification.requested",
            {
                "field": field_name,
                "code": code,
                "options": [o.value for o in clarification.options],
                "findings": details or [],
            },
        )
        raise _Stop(
            AgentOutcome(
                status="NEEDS_CLARIFICATION",
                correlation_id=run.correlation_id,
                summary=question,
                intent=run.intent,
                clarification=clarification,
                warnings=run.warnings,
            )
        )

    def _refuse(self, run: _Run, code: str, message: str) -> AgentOutcome:
        try:
            self._audit(run, "agent.request.refused", {"code": code, "reason": message})
        except AgentError:
            raise GateUnavailable("the refusal could not be recorded in the audit log") from None
        return AgentOutcome(
            status="REFUSED",
            correlation_id=run.correlation_id,
            summary=f"Nothing was proposed: {message}.",
            intent=run.intent,
            refusal=Refusal(code=code, message=message),
            warnings=run.warnings,
        )

    def _no_action(self, run: _Run, draft: IntentDraft, selected_key: str | None) -> AgentOutcome:
        summary = "No order was requested, so nothing was proposed."
        query = selected_key or draft.symbol_query
        if query:
            resolution = (
                resolve_selection(self._search(run, query, None), query)
                if selected_key
                else resolve(self._search(run, query, draft.exchange))
            )
            if resolution.record is not None:
                key = resolution.record.instrument_key
                try:
                    quote = self._quote(run, key)
                    summary = (
                        f"{key} last traded at {format_inr(quote.ltp_paise)} (bid {format_inr(quote.bid_paise)}, "
                        f"ask {format_inr(quote.ask_paise)}) as of {rfc3339(quote.exchange_ts)}, source {quote.source}. "
                        "No order was requested, so nothing was proposed."
                    )
                except ToolUnavailable:
                    summary = (
                        f"No quote is available for {key}. No order was requested, so nothing was proposed."
                    )
        self._audit(run, "agent.intent.no_action", {"intent_id": run.intent_id})
        return AgentOutcome(
            status="NO_ACTION",
            correlation_id=run.correlation_id,
            summary=summary,
            intent=run.intent,
            warnings=run.warnings,
        )

    def _proposed(self, run: _Run, view: ProposalView) -> AgentOutcome:
        p = view.proposal
        terms = (
            f"{p.side} {p.quantity} {p.instrument.instrument_key} {p.product} {p.order_type} at "
            f"{format_inr(p.limit_price_paise or 0)}, notional {format_inr(p.notional_paise)}"
        )
        decision = view.decision
        if view.status == "AWAITING_APPROVAL" and decision is not None and decision.result == "ALLOW":
            charges = (
                f"estimated charges {format_inr(decision.charges.total_paise)}"
                if decision.charges
                else "charges unknown"
            )
            summary = (
                f"Proposed: {terms}; {charges}. Passed {len(decision.checks)} policy checks. "
                f"Nothing is sent until you approve; the proposal expires at {rfc3339(p.expires_at)}."
            )
            status = "PROPOSED"
        else:
            failed = ", ".join(decision.violations) if decision is not None else "no decision was returned"
            summary = (
                f"Blocked by policy: {terms}. Failed checks: {failed}. This proposal cannot be approved."
            )
            status = "POLICY_DENIED"
        return AgentOutcome(
            status=status,
            correlation_id=run.correlation_id,
            summary=summary,
            intent=run.intent,
            proposal=view,
            warnings=run.warnings,
        )

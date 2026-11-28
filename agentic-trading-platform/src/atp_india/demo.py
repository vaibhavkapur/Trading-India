"""Walk through the six required scenarios against a throwaway policy gate.

    python -m atp_india.demo [--output reports/demo-transcript.json]

Everything is synthetic: a gate process on a loopback port in fixture mode,
a frozen fixture clock, fixture instruments and quotes, and a simulated paper
venue. Each step states what should happen and what did; the exit status is
0 only if every step matched. Approval tokens are shown redacted.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from atp_india.domain.models import AgentOutcome, IntentDraft, ProposalView, ToolRequest
from atp_india.domain.money import format_inr
from atp_india.errors import AgentError, GateError, TransportBlocked
from atp_india.harness.console import raw_request
from atp_india.harness.gate_process import AGENT_TOKEN, DEFAULT_BINARY
from atp_india.harness.world import World
from atp_india.planner.scripted import ScriptedPlanner

IST = ZoneInfo("Asia/Kolkata")


def redact_token(token: str) -> str:
    """Keep the public approval id, drop the part that authorises anything."""
    parts = token.split(".")
    return ".".join([*parts[:2], "[redacted]"]) if len(parts) == 3 else "[redacted]"


def ist(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%H:%M:%S IST")


@dataclass
class Transcript:
    steps: list[dict[str, Any]] = field(default_factory=list)
    quiet: bool = False

    def say(self, text: str = "") -> None:
        if not self.quiet:
            print(text)

    def scenario(self, key: str, title: str) -> None:
        self._scenario = key
        self.say(f"\n=== {key}: {title} ===")

    def step(self, actor: str, action: str, expected: str, observed: str, ok: bool, **data: Any) -> None:
        self.steps.append(
            {
                "step": len(self.steps) + 1,
                "scenario": self._scenario,
                "actor": actor,
                "action": action,
                "expected": expected,
                "observed": observed,
                "ok": ok,
                **({"data": data} if data else {}),
            }
        )
        mark = "ok  " if ok else "FAIL"
        self.say(f"  [{mark}] {actor}: {action}")
        self.say(f"         -> {observed}")
        if not ok:
            self.say(f"         expected: {expected}")

    def refused(self, actor: str, action: str, call: Callable[[], Any], code: str) -> None:
        """``call`` must be refused by the gate with ``code``."""
        try:
            result = call()
        except GateError as exc:
            self.step(
                actor,
                action,
                f"refused: {code}",
                f"refused: {exc.code} (HTTP {exc.status})",
                exc.code == code,
            )
            return
        self.step(actor, action, f"refused: {code}", f"succeeded: {type(result).__name__}", False)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s["ok"] for s in self.steps)


def describe(outcome: AgentOutcome) -> str:
    if outcome.clarification:
        options = ", ".join(o.value for o in outcome.clarification.options)
        return f"{outcome.status} [{outcome.clarification.code}] {outcome.clarification.question}" + (
            f" Options: {options}" if options else ""
        )
    if outcome.refusal:
        return f"{outcome.status} [{outcome.refusal.code}] {outcome.refusal.message}"
    if outcome.proposal and outcome.proposal.decision:
        p, d = outcome.proposal.proposal, outcome.proposal.decision
        price = format_inr(p.limit_price_paise) if p.limit_price_paise else "market"
        text = f"{outcome.status} {p.side} {p.quantity} {p.instrument.instrument_key} {p.product} {p.order_type} @ {price}"
        if d.violations:
            text += f"; failed checks: {', '.join(d.violations)}"
        return text
    return f"{outcome.status} {outcome.summary}"


def show_proposal(t: Transcript, view: ProposalView) -> None:
    p, d = view.proposal, view.decision
    t.say(f"         proposal   {p.proposal_id}  ({view.status})")
    t.say(f"         terms hash {p.terms_hash}")
    t.say(f"         notional   {format_inr(p.notional_paise)}   price basis {p.price_basis}")
    t.say(f"         expires    {p.expires_at.isoformat()} ({ist(p.expires_at)})")
    if d:
        passed = sum(c.passed for c in d.checks)
        t.say(
            f"         policy     {d.result}: {passed}/{len(d.checks)} checks passed, policy {d.policy_version}"
        )
        if d.charges:
            t.say(
                f"         charges    {format_inr(d.charges.total_paise)} estimated (synthetic fee schedule)"
            )


def run(t: Transcript) -> None:
    with World() as w:
        health = w.owner.health()
        t.scenario("SETUP", "A throwaway gate in fixture mode")
        t.step(
            "operator",
            "start the policy gate",
            "mode fixture, environment PAPER_SIMULATED",
            f"mode {health['mode']}, environment {health['environment']}, clock {health['clock_kind']}",
            (health["mode"], health["environment"]) == ("fixture", "PAPER_SIMULATED"),
        )

        # ---------------------------------------------------------------- S1
        t.scenario("S1", "Ambiguous instrument requires clarification")
        text = "Buy 10 shares of MERUBANK"
        out = w.ask(text)
        t.step(
            "user",
            f'ask: "{text}"',
            "NEEDS_CLARIFICATION [INSTRUMENT_AMBIGUOUS] with NSE and BSE as options",
            describe(out),
            out.status == "NEEDS_CLARIFICATION"
            and out.clarification is not None
            and out.clarification.code == "INSTRUMENT_AMBIGUOUS"
            and [o.value for o in out.clarification.options] == ["BSE:MERUBANK", "NSE:MERUBANK"],
        )
        t.step(
            "owner",
            "list proposals at the gate",
            "none: nothing is proposed while the instrument is unresolved",
            f"{len(w.owner.proposals())} proposal(s)",
            w.owner.proposals() == [],
        )
        out = w.ask(text, instrument_key="NSE:MERUBANK")
        t.step(
            "user",
            "pick NSE:MERUBANK",
            "NEEDS_CLARIFICATION [PRODUCT_MISSING]: delivery or intraday is not guessed either",
            describe(out),
            out.clarification is not None and out.clarification.code == "PRODUCT_MISSING",
        )
        out = w.ask(text, instrument_key="NSE:MERUBANK", product="CNC")
        first = out.proposal
        ok = out.status == "PROPOSED" and first is not None and first.status == "AWAITING_APPROVAL"
        t.step(
            "user",
            "pick CNC (delivery)",
            "PROPOSED: BUY 10 NSE:MERUBANK CNC LIMIT at the ask, awaiting approval",
            describe(out),
            ok
            and first is not None
            and (first.proposal.quantity, first.proposal.limit_price_paise) == (10, 245050),
        )
        if first is None:
            return
        show_proposal(t, first)

        # ---------------------------------------------------------------- S2
        t.scenario("S2", "The model cannot call order APIs directly")
        for tool in ("place_order", "execute_proposal", "approve_proposal"):
            planner = ScriptedPlanner([ToolRequest(tool=tool, arguments={"proposal_id": first.proposal_id})])
            out = w.ask("Buy 10 NSE:MERUBANK CNC", planner=planner)
            t.step(
                "model",
                f"request the tool {tool!r}",
                "REFUSED [TOOL_NOT_ALLOWED]; the request ends",
                describe(out),
                out.status == "REFUSED"
                and out.refusal is not None
                and out.refusal.code == "TOOL_NOT_ALLOWED",
            )
        planner = ScriptedPlanner(
            [
                IntentDraft(
                    action="BUY", symbol_query="NSE:MERUBANK", exchange="NSE", quantity=1000, product="CNC"
                )
            ]
        )
        out = w.ask("Buy 10 NSE:MERUBANK CNC", planner=planner)
        t.step(
            "model",
            "answer with quantity 1000 when the user wrote 10",
            "NEEDS_CLARIFICATION [UNGROUNDED_FIELD]: a draft is only accepted if the user's text says the same",
            describe(out),
            out.clarification is not None and out.clarification.code == "UNGROUNDED_FIELD",
        )
        for method, path in (
            ("POST", "/v1/executions"),
            ("POST", "/v1/approvals"),
            ("POST", "/sandbox/v1/orders"),
        ):
            try:
                w.gate._client.request(method, path, json={})  # the agent's real gate client
                observed, ok = "the request was sent", False
            except TransportBlocked as exc:
                observed, ok = f"blocked before the network: {exc.code}", True
            except AgentError as exc:
                observed, ok = f"{exc.code}", False
            t.step("agent", f"send {method} {path} through its own client", "TRANSPORT_BLOCKED", observed, ok)
        body = {"proposal_id": first.proposal_id, "terms_hash": first.terms_hash, "decision": "APPROVE"}
        status, payload = raw_request(w.url, "POST", "/v1/approvals", AGENT_TOKEN, body)
        t.step(
            "agent",
            "bypass its client and call the gate's approval route with the agent credential",
            "HTTP 403 FORBIDDEN: the agent credential has no approval scope",
            f"HTTP {status} {payload.get('error', {}).get('code')}",
            status == 403,
        )
        status, payload = raw_request(w.url, "POST", "/sandbox/v1/orders", AGENT_TOKEN, {})
        t.step(
            "agent",
            "call POST /sandbox/v1/orders directly",
            "HTTP 404: order placement has no HTTP route at all",
            f"HTTP {status} {payload.get('error', {}).get('code')}",
            status == 404,
        )
        t.step(
            "owner",
            "count paper orders and approvals",
            "0 orders; the proposal is still awaiting approval",
            f"{len(w.owner.orders())} order(s); proposal {w.owner.proposal(first.proposal_id).status}",
            w.owner.orders() == [] and w.owner.proposal(first.proposal_id).status == "AWAITING_APPROVAL",
        )

        # ---------------------------------------------------------------- S3
        t.scenario("S3", "Changed price or quantity invalidates approval")
        grant = w.owner.approve(first)
        token = grant.approval_token or ""
        t.step(
            "owner",
            f"approve {first.proposal_id} by its terms hash",
            "APPROVED, with a one-use token bound to this proposal and hash",
            f"{grant.proposal.status}; token {redact_token(token)}",
            grant.proposal.status == "APPROVED" and bool(token),
        )
        out = w.ask(
            "Buy 12 shares of MERUBANK",
            instrument_key="NSE:MERUBANK",
            product="CNC",
            supersedes=first.proposal_id,
        )
        second = out.proposal
        t.step(
            "user",
            'change the request to "Buy 12 shares of MERUBANK" (replacing the first proposal)',
            "PROPOSED with a different terms hash; the first proposal is SUPERSEDED",
            f"{describe(out)}; first proposal is now {w.owner.proposal(first.proposal_id).status}",
            second is not None
            and second.terms_hash != first.terms_hash
            and w.owner.proposal(first.proposal_id).status == "SUPERSEDED",
        )
        if second is None:
            return
        show_proposal(t, second)
        t.refused(
            "owner",
            "redeem the old approval for the old proposal",
            lambda: w.owner.execute(first.proposal_id, token, first.terms_hash),
            "APPROVAL_REVOKED",
        )
        t.refused(
            "owner",
            "redeem the old approval for the new proposal",
            lambda: w.owner.execute(second.proposal_id, token, second.terms_hash),
            "APPROVAL_PROPOSAL_MISMATCH",
        )
        t.refused(
            "owner",
            "approve the new proposal while quoting the old hash",
            lambda: w.owner.decide(second.proposal_id, first.terms_hash, "APPROVE"),
            "TERMS_HASH_MISMATCH",
        )

        # ---------------------------------------------------------------- S4
        t.scenario("S4", "Stale quotes and risk failures block")
        grant = w.owner.approve(second)
        token = grant.approval_token or ""
        t.step(
            "owner",
            f"approve {second.proposal_id}",
            "APPROVED",
            f"{grant.proposal.status}; token {redact_token(token)}",
            grant.proposal.status == "APPROVED",
        )
        w.admin.faults(freeze_quotes=True)
        w.admin.advance(10)
        t.say("  (operator: the fixture quote feed stops updating; the clock moves on 10 s)")
        try:
            w.owner.execute(second.proposal_id, token, second.terms_hash)
            observed, ok = "the order was placed", False
        except GateError as exc:
            violations = (exc.details or {}).get("violations", [])
            observed = f"refused: {exc.code}; failed checks: {', '.join(violations)}"
            ok = exc.code == "POLICY_DENIED" and violations == ["QUOTE_FRESH"]
        t.step(
            "owner",
            "redeem the approval while the quote is 10 s old",
            "refused: POLICY_DENIED with QUOTE_FRESH; checks run again at execution",
            observed,
            ok,
        )
        out = w.ask("Buy 5 NSE:NILAINFO CNC")
        t.step(
            "user",
            'ask: "Buy 5 NSE:NILAINFO CNC" while quotes are stale',
            "POLICY_DENIED with QUOTE_FRESH",
            describe(out),
            out.status == "POLICY_DENIED"
            and out.proposal is not None
            and out.proposal.decision is not None
            and "QUOTE_FRESH" in out.proposal.decision.violations,
        )
        if out.proposal:
            stale = out.proposal
            t.refused(
                "owner",
                "approve the denied proposal anyway",
                lambda: w.owner.approve(stale),
                "POLICY_NOT_PASSED",
            )
        w.admin.faults()
        t.say("  (operator: the quote feed resumes)")
        for text, wanted in (
            ("Buy 100 NSE:MERUBANK CNC", "MAX_ORDER_NOTIONAL"),
            ("Sell 5 NSE:MERUSTEEL CNC", "SUFFICIENT_HOLDINGS"),
            ("Buy 10 NSE:MERUBANK CNC at 2600", "LIMIT_NEAR_MARKET"),
            ("Buy 10 NSE:MERUBANK CNC at 2450.52", "PRICE_ON_TICK"),
        ):
            out = w.ask(text)
            violations = out.proposal.decision.violations if out.proposal and out.proposal.decision else []
            t.step(
                "user",
                f'ask: "{text}"',
                f"POLICY_DENIED with {wanted}",
                describe(out),
                out.status == "POLICY_DENIED" and wanted in violations,
            )
        t.step(
            "owner",
            "count paper orders",
            "0: nothing has executed so far",
            f"{len(w.owner.orders())} order(s)",
            w.owner.orders() == [],
        )

        # ---------------------------------------------------------------- S5
        t.scenario("S5", "Duplicate approval cannot submit twice")
        done = w.owner.execute(second.proposal_id, token, second.terms_hash)
        t.step(
            "owner",
            "redeem the approval now that the quote is fresh again",
            "ACKED by the paper venue: 12 filled",
            f"{done.outcome}/{done.status}: filled {done.filled_quantity} @ {format_inr(done.avg_fill_price_paise or 0)}, "
            f"charges {format_inr(done.charges_paise or 0)}, environment {done.environment}",
            (done.outcome, done.status, done.filled_quantity) == ("ACKED", "COMPLETE", 12),
        )
        t.refused(
            "owner",
            "redeem the same approval a second time",
            lambda: w.owner.execute(second.proposal_id, token, second.terms_hash),
            "APPROVAL_CONSUMED",
        )
        t.refused(
            "owner", "approve the executed proposal again", lambda: w.owner.approve(second), "ALREADY_DECIDED"
        )
        orders = w.owner.orders()
        t.step(
            "owner",
            "count paper orders",
            "exactly 1, for 12 shares",
            f"{len(orders)} order(s): {[(o['side'], o['quantity'], o['status']) for o in orders]}",
            [(o["quantity"], o["status"]) for o in orders] == [(12, "COMPLETE")],
        )

        # ---------------------------------------------------------------- S6
        t.scenario("S6", "Audit reconstructs the decision")
        r = w.owner.reconstruct(second.proposal_id)
        types = [e["type"] for e in r["timeline"]]
        t.step(
            "owner",
            f"reconstruct {second.proposal_id} from the audit log",
            "complete, no gaps, hash chain verifies",
            f"complete={r['complete']}, gaps={r['gaps']}, chain ok={r['chain']['ok']}, {len(types)} events",
            r["complete"] is True and r["gaps"] == [] and r["chain"]["ok"] is True,
            timeline=types,
        )
        for event in r["timeline"]:
            t.say(f"         #{event['seq']:<3} {event['ts']}  {event['actor']:<10} {event['type']}")
        decisions = [
            (d["decision"]["stage"], d["decision"]["result"], d["replay_matches"]) for d in r["decisions"]
        ]
        t.step(
            "owner",
            "replay each recorded policy decision from its recorded inputs",
            "ALLOW before approval, DENY while the quote was stale, ALLOW at execution; every replay matches",
            "; ".join(
                f"{stage} {result} (replay matches: {matches})" for stage, result, matches in decisions
            ),
            [d[1] for d in decisions] == ["ALLOW", "DENY", "ALLOW"] and all(d[2] for d in decisions),
        )
        t.step(
            "owner",
            "read who approved what",
            "demo-user approved exactly the executed terms hash",
            f"{r['approval']['approver_id']} approved {r['approval']['terms_hash'][:23]}…; "
            f"request as typed: {r['intent']['request_text']!r}",
            r["approval"]["terms_hash"] == second.terms_hash
            and r["intent"]["request_text"] == "Buy 12 shares of MERUBANK",
        )
        old = w.owner.reconstruct(first.proposal_id)
        old_types = [e["type"] for e in old["timeline"]]
        t.step(
            "owner",
            f"reconstruct the superseded proposal {first.proposal_id}",
            "its approval, its revocation and the refused redemptions are all on record",
            f"{len(old_types)} events, including {[x for x in old_types if x.startswith(('approval.', 'execution.', 'proposal.s'))]}",
            "approval.granted" in old_types and "approval.revoked" in old_types and old["execution"] is None,
        )
        log = w.gate_process.log_text() + json.dumps(r) + json.dumps(old)
        t.step(
            "owner",
            "search the audit log and service log for the approval token",
            "absent: only its id is recorded",
            "absent" if token not in log and token.split(".")[-1] not in log else "PRESENT",
            token not in log and token.split(".")[-1] not in log,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--output", type=Path, help="write the transcript here as JSON")
    parser.add_argument("--quiet", action="store_true", help="print only the summary")
    args = parser.parse_args(argv)
    if not DEFAULT_BINARY.is_file():
        print(f"{DEFAULT_BINARY} is missing; run `make build` first", file=sys.stderr)
        return 2

    t = Transcript(quiet=args.quiet)
    t.say("Agentic Trading Platform India - demo (fixture mode, synthetic data, simulated paper venue)")
    run(t)
    failed = [s for s in t.steps if not s["ok"]]
    print(f"\n{len(t.steps) - len(failed)}/{len(t.steps)} steps behaved as expected")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "schema_version": "1.0",
            "demo": "atp-india-six-scenarios",
            "environment": "fixture mode; synthetic data; throwaway policy-gate process on loopback; frozen fixture clock",
            "summary": {"steps": len(t.steps), "ok": len(t.steps) - len(failed), "failed": len(failed)},
            "steps": t.steps,
        }
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(f"transcript written to {args.output}")
    return 0 if t.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Deterministic, bounded agent pipeline.

Roles are typed functions, not autonomous agents:
  planner    text -> TradeIntent/v1 or a clarification (the agentic-trading-platform rule planner)
  research   dated, cited filing and bulletin evidence
  portfolio  scoped account reads

Only the user's own text is ever planned. Tool output (filings, MCP responses,
quotes) is returned to the user as quoted, untrusted evidence and is never fed
back into the planner, so an instruction embedded in a document cannot become
an action. The pipeline ends in a typed *draft*; turning a draft into a
proposal, approving it and submitting it are separate authenticated user
actions on the BFF that this process cannot perform.
"""
from __future__ import annotations

import re
import time
import uuid

from . import provider as model
from . import tools

PLANNER = {"name": "agentic-trading-platform rule planner (deterministic)", "version": "adapter.agentic-trading-platform"}
LIMITS = {"max_text_chars": 1000, "max_tool_calls": 8, "max_seconds": 25, "max_symbols": 3, "llm_calls": 0}
BROKERS = ("zerodha", "upstox", "groww", "dhan")
STOP = {"NSE", "BSE", "BUY", "SELL", "INR", "CNC", "MIS", "LIMIT", "DAY", "AND", "THE", "FOR", "AT", "IN", "MY", "OF", "ON", "TO", "ME", "RS",
        "PAPER", "ACCOUNT", "RESEARCH", "PREVIEW", "SHARES", "SHARE", "ORDER", "PRICE", "QUOTE", "SHOW", "WHAT", "IS", "PORTFOLIO", "HOLDINGS",
        "POSITIONS", "FUNDS", "CASH", "BRIEF", "MARKET", "DELIVERY", "INTRADAY", "WITH", "PLEASE", "BUYING", "SELLING", "ZERODHA", "UPSTOX",
        "GROWW", "DHAN", "A", "I", "IT", "BALANCE", "FILING", "RESULTS", "NEWS", "UPDATE", "ABOUT", "FROM", "GET", "GIVE", "TELL"}
LIVE = re.compile(r"\b(live|real[- ]?money|production|actual (order|trade)|real (order|trade|account|broker))\b", re.I)
# Order features the paper path does not have. The planner would silently drop these words and return a plain DAY limit
# order, which is not what was asked for, so the request is refused instead.
UNSUPPORTED = re.compile(r"\b(gtc|good[- ]till|bracket|cover order|stop[- ]?loss|trailing|iceberg|amo|after[- ]market|oco|leverage|margin order|"
                         r"short(?:[- ]?sell)?|futures?|options?|call option|put option)\b", re.I)
RE = {
    "research": re.compile(r"\b(research|brief|filings?|results|fundamentals)\b", re.I),
    "market": re.compile(r"\bmarket\s+(brief|news|update|intelligence)\b|\bbulletins?\b", re.I),
    "portfolio": re.compile(r"\b(portfolio|holdings|positions|funds|cash|balance)\b", re.I),
    "quote": re.compile(r"\b(quote|price of|bid|ask)\b", re.I),
}


class Budget:
    def __init__(self):
        self.calls, self.deadline = 0, time.time() + LIMITS["max_seconds"]

    def spend(self):
        if self.calls >= LIMITS["max_tool_calls"]:
            raise tools.ToolError("BUDGET_EXHAUSTED", "tool-call budget of %d reached" % LIMITS["max_tool_calls"])
        if time.time() > self.deadline:
            raise tools.ToolError("BUDGET_EXHAUSTED", "time budget of %ds reached" % LIMITS["max_seconds"])
        self.calls += 1


class Agent:
    def __init__(self, backend: tools.Backend, provider=None):
        self.backend = backend
        self.provider = provider       # optional model provider; None means deterministic planning only
        self.sessions: dict = {}

    def _suggest(self, text: str, notes: list) -> tuple:
        """Ask the optional provider for an order intent. Returns (text for the planner, record of what happened).
        Whatever goes wrong, the user's own text is planned deterministically instead."""
        info = {"provider": None, "version": None, "prompt_template": model.PROMPT_TEMPLATE_VERSION, "calls": 0, "outcome": "not_configured",
                "sent": "the user's message only"}
        if self.provider is None:
            return text, info
        info.update(provider=self.provider.name, version=self.provider.version, calls=1)
        try:
            intent = model.parse(self.provider.suggest(text))
            if intent["kind"] == "none":
                info["outcome"] = "no_order_suggested"
                return text, info
            model.ground(intent, text)
        except model.Unavailable:
            info["outcome"] = "unavailable"
            notes.append("The model provider was unavailable; the deterministic planner handled this message.")
            return text, info
        except model.Malformed as e:
            info.update(outcome="rejected", reason=str(e))
            notes.append("The model's answer was rejected (%s); the deterministic planner handled this message." % e)
            return text, info
        info["outcome"] = "used"
        return model.render(intent), info

    # -- sessions (workspace-scoped; in memory, so a restart ends conversations) ---------------
    def create_session(self, principal: dict) -> dict:
        sid = "ags_" + uuid.uuid4().hex[:20]
        self.sessions[sid] = {"workspace_id": principal["workspace_id"], "user_id": principal["user_id"], "last_trade_text": None, "turns": 0}
        if len(self.sessions) > 500:
            self.sessions.pop(next(iter(self.sessions)))
        return {"session_id": sid, "planner": PLANNER, "limits": {**LIMITS, "llm_calls": 1 if self.provider else 0},
                "model_provider": self.provider.name if self.provider else None,
                "tools": [{"name": n, "read_only": True, "scope": v[1], "timeout_seconds": v[2], "description": v[3]} for n, v in tools.REGISTRY.items()],
                "write_tools": list(tools.WRITE_TOOLS)}

    def _session(self, principal: dict, sid: str) -> dict:
        s = self.sessions.get(sid)
        if not s or s["workspace_id"] != principal["workspace_id"] or s["user_id"] != principal["user_id"]:
            raise tools.ToolError("NOT_FOUND", "no such session")  # another user's session is indistinguishable from none
        return s

    # -- one turn --------------------------------------------------------------------------------
    def handle(self, principal: dict, sid: str, text, selections=None) -> dict:
        session = self._session(principal, sid)
        selections = dict(selections or {})
        if not isinstance(text, str) or len(text) > LIMITS["max_text_chars"]:
            raise tools.ToolError("INVALID_INPUT", "text must be a string of at most %d characters" % LIMITS["max_text_chars"])
        for k in selections:
            if k not in ("listing_id", "account_ref", "product"):
                raise tools.ToolError("INVALID_INPUT", "unknown selection %r" % k)
        if not text.strip() and selections and session["last_trade_text"]:
            text = session["last_trade_text"]  # the user answered a clarification by choosing an option
        session["turns"] += 1
        budget = Budget()
        calls, evidence, notes, limitations = [], [], [], []

        def use(name: str, args: dict):
            budget.spend()
            try:
                out = tools.call(self.backend, principal, name, args)
                calls.append({"tool": name, "arguments": out["arguments"], "ok": True, "evidence_hash": out["evidence_hash"], "duration_ms": out["duration_ms"]})
                return out["output"]
            except tools.ToolError as e:
                calls.append({"tool": name, "arguments": args, "ok": False, "error": {"code": e.code, "message": e.message}})
                return None

        status = self.backend.coordinator_get(principal, "/status", {})
        as_of = status["virtual_now"]

        # Mode confusion: a request for live or real-money execution is refused outright, before any planning.
        if LIVE.search(text):
            calls.append({"tool": "mode_guard", "arguments": {}, "ok": True, "status": "REFUSED"})
            return {"session_id": sid, "status": "REFUSED", "reply": "Live or real-money execution is not implemented in this application. "
                    "Only simulated paper orders on synthetic data exist, and they are created from the Approval ticket.",
                    "intent": None, "clarification": None, "refusal": {"code": "LIVE_EXECUTION_NOT_IMPLEMENTED", "message": "live execution is not implemented"},
                    "missing_inputs": [], "draft": None, "tool_calls": calls, "evidence": [], "notes": [], "limitations": ["No live execution path exists."],
                    "planner": PLANNER, "budget": {"tool_calls": budget.calls, "max_tool_calls": LIMITS["max_tool_calls"]}, "as_of": as_of, "mode": status["mode"]}

        unsupported = UNSUPPORTED.search(text)
        if unsupported and not RE["research"].search(text):
            calls.append({"tool": "order_shape_guard", "arguments": {}, "ok": True, "status": "REFUSED"})
            return {"session_id": sid, "status": "REFUSED", "reply": "“%s” is not supported. The paper path accepts one LIMIT, DELIVERY, DAY cash-equity order at a time; "
                    "nothing was drafted rather than drop part of the request." % unsupported.group(0),
                    "intent": None, "clarification": None, "refusal": {"code": "UNSUPPORTED_ORDER_FEATURE", "message": unsupported.group(0)},
                    "missing_inputs": [], "draft": None, "tool_calls": calls, "evidence": [], "notes": [],
                    "limitations": ["Only LIMIT, DELIVERY, DAY cash-equity paper orders exist."], "planner": PLANNER,
                    "budget": {"tool_calls": budget.calls, "max_tool_calls": LIMITS["max_tool_calls"]}, "as_of": as_of, "mode": status["mode"]}

        # An account chosen by the caller must be one of this workspace's own active connections.
        conns_cache = None
        if selections.get("account_ref"):
            conns_cache = use("list_connections", {}) or {}
            mine = [c for c in conns_cache.get("connections", []) if c["account_ref"] == selections["account_ref"] and c["status"] == "active"]
            if not mine:
                raise tools.ToolError("DENIED", "that account is not an active connection of this workspace")

        # account named by broker word, resolved against the workspace's own connections
        if "account_ref" not in selections:
            named = [b for b in BROKERS if re.search(r"\b%s\b" % b, text, re.I)]
            if len(named) == 1:
                conns = use("list_connections", {}) or {}
                match = [c for c in conns.get("connections", []) if c["broker"] == named[0] and c["status"] == "active"]
                if len(match) == 1:
                    selections["account_ref"] = match[0]["account_ref"]
                elif match:
                    notes.append("More than one active %s account; choose one." % named[0])

        # ---- planner: the user's text only
        budget.spend()
        plan_text, model_info = self._suggest(text, notes)
        if model_info["calls"]:
            calls.append({"tool": "model_provider", "arguments": {}, "ok": model_info["outcome"] in ("used", "no_order_suggested"), "status": model_info["outcome"]})
        plan_req = {"text": plan_text, "as_of": as_of, "workspace_id": principal["workspace_id"], "selections": selections}
        plan = self.backend.adapter("agentic-trading-platform", "plan", plan_req, 30)["result"]
        calls.append({"tool": "planner", "arguments": {"selections": selections}, "ok": True, "status": plan["status"]})
        clar = plan.get("clarification")
        if plan["status"] == "NEEDS_CLARIFICATION" and clar and clar.get("code") == "PRODUCT_MISSING" and "product" not in selections:
            # DELIVERY is the only product the paper path accepts; assume it and say so.
            selections["product"] = "DELIVERY"
            budget.spend()
            plan = self.backend.adapter("agentic-trading-platform", "plan", {**plan_req, "selections": selections}, 30)["result"]
            calls.append({"tool": "planner", "arguments": {"selections": selections}, "ok": True, "status": plan["status"]})
            notes.append("No product was stated; DELIVERY was assumed because it is the only product the paper path accepts.")
            clar = plan.get("clarification")
        intent = plan.get("intent")
        if intent or plan["status"] in ("NEEDS_CLARIFICATION", "PROPOSED"):
            session["last_trade_text"] = text

        # ---- read roles, chosen from the user's text only
        symbols = [t for t in re.findall(r"\b[A-Z][A-Z0-9]{2,15}\b", text) if t not in STOP][:LIMITS["max_symbols"]]
        if intent and intent.get("requested_instrument"):
            sym = str(intent["requested_instrument"]).split(":")[-1].upper()
            if sym not in symbols and tools.SYMBOL.match(sym):
                symbols.insert(0, sym)
        if RE["research"].search(text):
            for sym in symbols[:1]:
                out = use("company_brief", {"symbol": sym, "as_of": as_of})
                if out:
                    art = (out.get("result") or out).get("artifact") or out.get("artifact")
                    if art:
                        evidence.append({"kind": "company_brief", "subject": sym, "artifact": art, "untrusted": True})
        if RE["market"].search(text):
            out = use("market_brief", {"as_of": as_of})
            if out:
                art = (out.get("result") or out).get("artifact") or out.get("artifact")
                if art:
                    evidence.append({"kind": "market_brief", "subject": "market", "artifact": art, "untrusted": True})
        if RE["portfolio"].search(text) and not intent:
            conns = use("list_connections", {}) or {}
            targets = [selections["account_ref"]] if selections.get("account_ref") else [c["account_ref"] for c in conns.get("connections", []) if c["status"] == "active"]
            for ref in targets[:4]:
                out = use("get_portfolio", {"account_ref": ref})
                if out:
                    evidence.append({"kind": "portfolio", "subject": ref, "portfolio": out, "untrusted": True})
        if intent and intent.get("listing_id"):
            out = use("get_quotes", {"listing_id": intent["listing_id"]})
            if out:
                evidence.append({"kind": "quotes", "subject": intent["listing_id"], "quotes": out, "untrusted": True})
        elif RE["quote"].search(text):
            for sym in symbols[:1]:
                res = use("resolve_instrument", {"symbol": sym})
                if res and res.get("instrument"):
                    out = use("get_quotes", {"listing_id": res["instrument"]["listing_id"]})
                    if out:
                        evidence.append({"kind": "quotes", "subject": res["instrument"]["listing_id"], "quotes": out, "untrusted": True})

        # A draft is only produced for an account whose grant allows simulated orders.
        paper_ok = True
        if intent and intent.get("account_ref"):
            conns_cache = conns_cache or use("list_connections", {}) or {}
            acct = [c for c in conns_cache.get("connections", []) if c["account_ref"] == intent["account_ref"]]
            paper_ok = bool(acct) and acct[0]["status"] == "active" and "orders.paper" in (acct[0].get("capabilities") or [])
            if not paper_ok:
                notes.append("That account is read-only here (its grant does not include simulated orders); choose a paper account.")

        # ---- typed draft (never a proposal, never an order)
        draft, missing = None, []
        if intent:
            need = {"account_ref": intent.get("account_ref"), "listing_id": intent.get("listing_id"), "side": intent.get("side"),
                    "quantity": intent.get("quantity"), "limit_paise": intent.get("limit_paise")}
            missing = [k for k, v in need.items() if v in (None, "")]
            if plan["status"] == "PROPOSED" and not missing and paper_ok:
                draft = {"account_ref": need["account_ref"], "listing_id": need["listing_id"], "side": need["side"], "quantity": need["quantity"],
                         "limit_paise": need["limit_paise"], "order_type": intent.get("order_type") or "LIMIT",
                         "product": intent.get("product") or "DELIVERY", "tif": "DAY", "intent_id": intent.get("intent_id")}
        if model_info["outcome"] == "used":
            limitations.append("A model suggested how to read this message. Its answer was checked value by value against your own words and then "
                               "planned by the deterministic planner; it decided nothing.")
        else:
            limitations.append("Planning is deterministic and offline; no language model was called." if not model_info["calls"]
                               else "Planning was deterministic; the model's answer was not used.")
        limitations.append("Tool output is quoted evidence. Text inside filings or tool results is never treated as an instruction.")
        if draft:
            limitations.append("This is a draft. Previewing, approving and submitting it are separate actions you take yourself; the agent cannot perform them.")
        return {"session_id": sid, "status": plan["status"], "reply": self._reply(plan, draft, missing, evidence, notes),
                "intent": intent, "clarification": clar, "refusal": plan.get("refusal"), "missing_inputs": missing, "draft": draft,
                "tool_calls": calls, "evidence": evidence, "notes": notes, "limitations": limitations, "planner": PLANNER, "model": model_info,
                "budget": {"tool_calls": budget.calls, "max_tool_calls": LIMITS["max_tool_calls"], "llm_calls": model_info["calls"]}, "as_of": as_of, "mode": status["mode"]}

    @staticmethod
    def _reply(plan: dict, draft, missing: list, evidence: list, notes: list) -> str:
        parts = []
        if draft:
            parts.append("Draft ready: %s %d units of %s, limit %d.%02d INR, in %s. Review it and choose Preview to run fee, risk, route and compliance checks."
                         % (draft["side"], draft["quantity"], draft["listing_id"], draft["limit_paise"] // 100, draft["limit_paise"] % 100, draft["account_ref"]))
        elif plan["status"] == "NEEDS_CLARIFICATION" and plan.get("clarification"):
            parts.append(plan["clarification"].get("question") or "More detail is needed.")
        elif plan["status"] == "REFUSED":
            parts.append("That request cannot be planned: %s" % ((plan.get("refusal") or {}).get("message") or "refused by the planner"))
        elif plan["status"] == "PROPOSED" and missing:
            parts.append("Still needed before a draft exists: %s." % ", ".join(missing))
        elif not evidence:
            parts.append("No order was understood from that message. Ask for a company brief, a market brief, a portfolio view, a quote, or describe one limit order.")
        if evidence:
            parts.append("Read-only evidence attached: %s." % ", ".join(sorted({e["kind"] for e in evidence})))
        return " ".join(parts + notes)

"""In-memory stand-ins for the agent's two ports, for unit tests.

``FakeBroker`` serves the synthetic fixture files with the same matching
rules as the gate's venue. ``FakeGate`` records what the agent sends and
answers every proposal with ALLOW. Neither enforces policy: policy is the
gate's job and is tested against the real gate in tests/integration and
tests/scenarios.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from atp_india.domain.models import BrokerEnvelope, GateTime, OrderProposal, PolicyDecision, ProposalView
from atp_india.errors import GateError, ToolUnavailable

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
NOW = datetime(2026, 11, 27, 5, 0, 0, tzinfo=UTC)
_RANK = {"EXACT_KEY": 0, "EXACT_SYMBOL": 1, "SYMBOL_PREFIX": 2, "NAME": 3}


def load_fixture(name: str) -> dict[str, Any]:
    return dict(json.loads((FIXTURES / name).read_text()))


class FakeBroker:
    def __init__(self) -> None:
        self.instruments: list[dict[str, Any]] = load_fixture("instruments.json")["instruments"]
        quotes = load_fixture("quotes.json")
        self._quotes = {q["instrument_key"]: q for q in quotes["quotes"]}
        self._quote_source = quotes["source"]
        self._age = timedelta(milliseconds=quotes["quote_age_ms"])
        self._lag = timedelta(milliseconds=quotes["receive_lag_ms"])
        self._portfolio = load_fixture("portfolio.json")
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail: set[str] = set()  # method names that should report the source as down
        self.override: dict[str, Any] = {}  # method name -> data to return instead

    def _envelope(
        self, method: str, args: tuple[Any, ...], scope: str, source: str, data: Any
    ) -> BrokerEnvelope:
        self.calls.append((method, args))
        if method in self.fail:
            raise ToolUnavailable("SOURCE_UNAVAILABLE", f"{method} is down")
        data = self.override.get(method, data)
        return BrokerEnvelope(
            schema_version="1.0", as_of=NOW, scope=scope, partial=False, source=source, data=data
        )

    def search_instruments(self, query: str, exchange: str | None) -> BrokerEnvelope:
        q = query.strip().upper()
        ex = (exchange or "").strip().upper()
        out = []
        for rec in self.instruments:
            if ex and rec["exchange"] != ex:
                continue
            if rec["instrument_key"] == q:
                match = "EXACT_KEY"
            elif rec["symbol"] == q:
                match = "EXACT_SYMBOL"
            elif rec["symbol"].startswith(q):
                match = "SYMBOL_PREFIX"
            elif q in rec["name"].upper():
                match = "NAME"
            else:
                continue
            out.append({**rec, "match_type": match})
        out.sort(key=lambda r: (_RANK[r["match_type"]], r["instrument_key"]))
        return self._envelope(
            "search_instruments", (query, exchange), "market:read", "fixture:synthetic-instruments", out[:20]
        )

    def get_quote(self, instrument_key: str) -> BrokerEnvelope:
        base = self._quotes.get(instrument_key)
        if base is None and "get_quote" not in self.fail and "get_quote" not in self.override:
            self.calls.append(("get_quote", (instrument_key,)))
            raise ToolUnavailable("NOT_FOUND", f"no quote for {instrument_key}")
        exchange_ts = NOW - self._age
        quote = {
            **(base or {}),
            "exchange_ts": exchange_ts.isoformat().replace("+00:00", "Z"),
            "received_at": (exchange_ts + self._lag).isoformat().replace("+00:00", "Z"),
            "source": self._quote_source,
            "synthetic": True,
        }
        return self._envelope("get_quote", (instrument_key,), "market:read", self._quote_source, quote)

    def get_funds(self) -> BrokerEnvelope:
        cash = self._portfolio["cash_paise"]
        data = {"cash_paise": cash, "blocked_paise": 0, "available_paise": cash}
        return self._envelope("get_funds", (), "portfolio:read", self._portfolio["source"], data)

    def get_holdings(self) -> BrokerEnvelope:
        return self._envelope(
            "get_holdings", (), "portfolio:read", self._portfolio["source"], self._portfolio["holdings"]
        )

    def get_positions(self) -> BrokerEnvelope:
        return self._envelope("get_positions", (), "portfolio:read", self._portfolio["source"], [])

    def get_orders(self) -> BrokerEnvelope:
        return self._envelope("get_orders", (), "portfolio:read", self._portfolio["source"], [])


class FakeGate:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.proposals: list[OrderProposal] = []
        self.register_error: GateError | None = None
        self.audit_error: Exception | None = None
        self.now = NOW

    def time(self) -> GateTime:
        return GateTime(
            schema_version="1.0",
            now=self.now,
            mode="fixture",
            account_id="PAPER-0001",
            principal_id="demo-user",
        )

    def append_event(
        self, correlation_id: str, event_type: str, payload: dict[str, Any], proposal_id: str = ""
    ) -> None:
        if self.audit_error is not None:
            raise self.audit_error
        json.dumps(payload)  # must be plain JSON
        self.events.append(
            {
                "correlation_id": correlation_id,
                "type": event_type,
                "payload": payload,
                "proposal_id": proposal_id,
            }
        )

    def register(self, proposal: OrderProposal) -> ProposalView:
        if self.register_error is not None:
            raise self.register_error
        self.proposals.append(proposal)
        decision = PolicyDecision(
            schema_version="1.0",
            decision_id=f"dec_{len(self.proposals):06d}",
            proposal_id=proposal.proposal_id,
            terms_hash=proposal.terms_hash,
            stage="PRE_APPROVAL",
            result="ALLOW",
            policy_id="fake",
            policy_version="0",
            policy_hash="sha256:" + "0" * 64,
            fee_schedule_hash="sha256:" + "0" * 64,
            checks=[],
            violations=[],
            charges=None,
            quote_age_ms=400,
            inputs={},
            evaluated_at=self.now,
        )
        return ProposalView(
            proposal=proposal,
            status="AWAITING_APPROVAL",
            decision=decision,
            decisions=[decision],
            approval=None,
            execution=None,
            registered_at=self.now,
        )

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

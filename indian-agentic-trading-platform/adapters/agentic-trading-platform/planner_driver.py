"""Planner driver for the agentic-trading-platform adapter (runs on Python >= 3.12 inside the adapter's venv).

Runs the component's own orchestrator (`atp_india.agent.Agent`) with its deterministic
`RuleBasedPlanner` over two in-memory ports. The ports are the component's designed seam
(`atp_india.ports.BrokerReadTools` / `PolicyGate`):

* the broker port serves the gate fixture files projected from the shared scenario, with the
  matching rules of the component's own test double (tests/fakes.py FakeBroker);
* the gate port answers `time()` with the requested instant, keeps `agent.*` audit events in
  memory, and STOPS at `register()`: the sealed proposal is captured and nothing is registered.

No network, no LLM (the LLM planner module is never imported), no Go gate.

stdin : {"src": <component src dir>, "fixtures": <dir>, "text": ..., "selections": {...}, "now": "...Z", "id_seed": "<hex>"}
stdout: one JSON object.
"""
import json
import sys
from datetime import datetime, timedelta, timezone


class ReadyToRegister(Exception):
    """Raised by the in-memory gate port instead of registering a proposal."""

    def __init__(self, proposal):
        super().__init__("ready")
        self.proposal = proposal


def main() -> None:
    req = json.loads(sys.stdin.read())
    sys.path.insert(0, req["src"])

    import atp_india
    from pydantic import ValidationError

    from atp_india.agent import Agent
    from atp_india.domain.models import BrokerEnvelope, GateTime, IntentRequest
    from atp_india.domain.parsing import parse
    from atp_india.errors import ToolUnavailable
    from atp_india.planner.rules import RuleBasedPlanner

    fx = req["fixtures"]

    def load(name):
        with open(fx + "/" + name, encoding="utf-8") as f:
            return json.load(f)

    body = req["now"][:-1]
    fmt = "%Y-%m-%dT%H:%M:%S.%f" if "." in body else "%Y-%m-%dT%H:%M:%S"
    now = datetime.strptime(body, fmt).replace(tzinfo=timezone.utc)
    rank = {"EXACT_KEY": 0, "EXACT_SYMBOL": 1, "SYMBOL_PREFIX": 2, "NAME": 3}

    class Broker:
        def __init__(self):
            self.instruments = load("instruments.json")["instruments"]
            quotes = load("quotes.json")
            self.quotes = {q["instrument_key"]: q for q in quotes["quotes"]}
            self.source = quotes["source"]
            self.age = timedelta(milliseconds=quotes["quote_age_ms"])
            self.lag = timedelta(milliseconds=quotes["receive_lag_ms"])
            self.portfolio = load("portfolio.json")
            self.calls = []

        def _env(self, scope, source, data):
            return BrokerEnvelope(schema_version="1.0", as_of=now, scope=scope, partial=False, source=source, data=data)

        def search_instruments(self, query, exchange):
            self.calls.append(["search_instruments", query, exchange])
            q, ex, out = query.strip().upper(), (exchange or "").strip().upper(), []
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
            out.sort(key=lambda r: (rank[r["match_type"]], r["instrument_key"]))
            return self._env("market:read", "scenario:instruments", out[:20])

        def get_quote(self, instrument_key):
            self.calls.append(["get_quote", instrument_key])
            base = self.quotes.get(instrument_key)
            if base is None:
                raise ToolUnavailable("NOT_FOUND", "no quote for " + instrument_key)
            ts = now - self.age
            iso = lambda t: t.isoformat().replace("+00:00", "Z")  # noqa: E731
            return self._env("market:read", self.source, {**base, "exchange_ts": iso(ts), "received_at": iso(ts + self.lag),
                                                           "source": self.source, "synthetic": True})

        def get_funds(self):
            self.calls.append(["get_funds"])
            cash = self.portfolio["cash_paise"]
            return self._env("portfolio:read", self.portfolio["source"], {"cash_paise": cash, "blocked_paise": 0, "available_paise": cash})

        def get_holdings(self):
            self.calls.append(["get_holdings"])
            return self._env("portfolio:read", self.portfolio["source"], self.portfolio["holdings"])

        def get_positions(self):
            self.calls.append(["get_positions"])
            return self._env("portfolio:read", self.portfolio["source"], [])

        def get_orders(self):
            self.calls.append(["get_orders"])
            return self._env("portfolio:read", self.portfolio["source"], [])

    broker = Broker()

    class Gate:
        def __init__(self):
            self.events = []

        def time(self):
            return GateTime(schema_version="1.0", now=now, mode="fixture", account_id=broker.portfolio["account_id"],
                            principal_id=broker.portfolio["principal_id"])

        def append_event(self, correlation_id, event_type, payload, proposal_id=""):
            json.dumps(payload)
            self.events.append({"type": event_type, "payload": payload})

        def register(self, proposal):
            raise ReadyToRegister(proposal)

    gate = Gate()
    out = {"planner": RuleBasedPlanner.name, "component_version": atp_india.__version__, "stage": None, "outcome": None,
           "proposal": None, "reading": None, "invalid_fields": None}

    text = req.get("text")
    if isinstance(text, str):
        r = parse(text)
        out["reading"] = {"sides": sorted(r.sides), "negated": r.negated, "quantities": list(r.quantities),
                          "amounts_paise": list(r.amounts_paise), "limit_prices_paise": list(r.limit_prices_paise),
                          "exchanges": sorted(r.exchanges), "products": sorted(r.products),
                          "instrument_keys": list(r.instrument_keys), "candidates": list(r.candidates),
                          "unsupported": list(r.unsupported)}
    try:
        request = IntentRequest.model_validate({"text": text, "selections": req.get("selections") or {}})
    except ValidationError as exc:
        out["stage"] = "INVALID_REQUEST"
        out["invalid_fields"] = sorted({".".join(str(p) for p in e["loc"]) or "body" for e in exc.errors()})
        sys.stdout.write(json.dumps(out))
        return

    counter = iter(range(1, 1000))
    seed = req["id_seed"]
    agent = Agent(RuleBasedPlanner(), broker, gate, agent_id="atp-agent", new_id=lambda: "%s%04d" % (seed, next(counter)))
    try:
        outcome = agent.handle(request)
        out["stage"] = "OUTCOME"
        out["outcome"] = outcome.model_dump(mode="json")
    except ReadyToRegister as ready:
        p = ready.proposal.model_dump(mode="json")
        out["stage"] = "READY_TO_REGISTER"
        out["proposal"] = {k: p[k] for k in ("side", "product", "order_type", "validity", "quantity", "limit_price_paise", "price_basis",
                                              "notional_paise", "instrument", "reference_quote", "terms_hash", "expires_at")}
        out["proposal"]["draft"] = p["evidence"]["intent"]
        out["proposal"]["sizing"] = p["evidence"]["sizing"]
    out["events"] = [e["type"] for e in gate.events]
    out["clarification_findings"] = next((e["payload"].get("findings") for e in gate.events
                                          if e["type"] == "agent.clarification.requested"), None)
    out["tool_calls"] = broker.calls
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()

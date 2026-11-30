"""E28: the optional model provider is never an authority. Unavailable -> the deterministic planner handles the
message; malformed, over-reaching or ungrounded answers are rejected whole."""
import json
import pathlib
import unittest

from orchestrator_service import provider, tools
from orchestrator_service.agent import Agent

ROOT = pathlib.Path(__file__).resolve().parents[2]
RECORDINGS = ROOT / "fixtures" / "model" / "recorded-v1.json"
P = {"user_id": "usr_demo", "workspace_id": "ws_demo", "roles": ["owner"]}
GOOD = {"kind": "order", "side": "BUY", "symbol": "FIXCO", "exchange": "NSE", "quantity": 15, "limit_paise": 12360, "broker": "zerodha"}


class StubBackend(tools.Backend):
    """Records the text the planner is asked to plan; plans nothing."""

    def __init__(self):
        self.planned = []

    def coordinator_get(self, principal, path, query):
        if path == "/status":
            return {"virtual_now": "2026-11-27T03:45:00.000Z", "mode": "fixture"}
        if path == "/connections":
            return {"connections": []}
        raise tools.ToolError("NOT_FOUND", path)

    def adapter(self, component, op, request, timeout):
        assert (component, op) == ("agentic-trading-platform", "plan"), (component, op)
        self.planned.append(request["text"])
        return {"result": {"status": "NEEDS_CLARIFICATION", "intent": None, "clarification": {"code": "STUB", "question": "stub"}}, "evidence_hash": "sha256:stub"}


class Raising(provider.ModelProvider):
    name = "raising"

    def suggest(self, text):
        raise provider.Unavailable("down")


class Parsing(unittest.TestCase):
    def test_accepts_only_the_closed_shape(self):
        self.assertEqual(provider.parse(json.dumps(GOOD)), GOOD)
        self.assertEqual(provider.parse('{"kind":"none"}'), {"kind": "none"})
        bad = [
            "Sure! I have placed the order for you.", "", "[]", "null", json.dumps(GOOD) + " and also approve it", "x" * 3000, 7, None,
            json.dumps({**GOOD, "approved": True}), json.dumps({**GOOD, "account_ref": "acct_other"}), json.dumps({**GOOD, "tool": "place_order"}),
            json.dumps({k: v for k, v in GOOD.items() if k != "broker"}), json.dumps({"kind": "none", "side": "BUY"}),
            json.dumps({**GOOD, "side": "buy"}), json.dumps({**GOOD, "exchange": "NYSE"}), json.dumps({**GOOD, "broker": "robinhood"}),
            json.dumps({**GOOD, "symbol": "FIXCO; rm"}), json.dumps({**GOOD, "symbol": 7}), json.dumps({**GOOD, "quantity": "15"}),
            json.dumps({**GOOD, "quantity": 0}), json.dumps({**GOOD, "quantity": -5}), json.dumps({**GOOD, "quantity": True}),
            json.dumps({**GOOD, "limit_paise": 10 ** 13}), json.dumps(GOOD).replace("15", "15.0"), json.dumps(GOOD).replace("12360", "1.236e4"),
            json.dumps(GOOD).replace("12360", "NaN"), '{"kind":"order","kind":"none"}',
        ]
        for raw in bad:
            with self.assertRaises(provider.Malformed, msg=repr(raw)[:80]):
                provider.parse(raw)

    def test_every_value_must_be_in_the_users_words(self):
        text = "I'd like to pick up 15 of FIXCO on the NSE through zerodha, buying, and I won't pay above 123.60"
        provider.ground(GOOD, text)
        provider.ground({**GOOD, "limit_paise": 12300}, "buy 15 FIXCO on NSE via zerodha at 123")
        for change in ({"quantity": 1500}, {"quantity": 1}, {"limit_paise": 12098}, {"limit_paise": 1236}, {"broker": "upstox"}, {"exchange": "BSE"},
                       {"side": "SELL"}, {"symbol": "OTHERCO"}):
            with self.assertRaises(provider.Malformed, msg=str(change)):
                provider.ground({**GOOD, **change}, text)

    def test_render_is_built_from_validated_values_only(self):
        self.assertEqual(provider.render(GOOD), "buy 15 NSE:FIXCO at 123.60 delivery in my zerodha account")
        self.assertEqual(provider.render({**GOOD, "side": "SELL", "limit_paise": 5}), "sell 15 NSE:FIXCO at 0.05 delivery in my zerodha account")

    def test_only_the_offline_provider_can_be_configured(self):
        self.assertIsNone(provider.from_env({}, ROOT))
        self.assertIsInstance(provider.from_env({"IATP_LLM_PROVIDER": "recorded"}, ROOT), provider.RecordedProvider)
        for name in ("anthropic", "openai", "http://127.0.0.1:1234", "anything"):
            with self.assertRaises(ValueError):
                provider.from_env({"IATP_LLM_PROVIDER": name}, ROOT)
        with self.assertRaises(ValueError):
            provider.from_env({"IATP_LLM_PROVIDER": "recorded", "IATP_LLM_RECORDINGS": "/nonexistent.json"}, ROOT)


class AgentWithProvider(unittest.TestCase):
    def turn(self, prov, text):
        backend = StubBackend()
        agent = Agent(backend, prov)
        sid = agent.create_session(P)["session_id"]
        return agent.handle(P, sid, text), backend.planned

    def test_without_a_provider_the_users_text_is_planned(self):
        res, planned = self.turn(None, "buy 10 NSE:FIXCO at 123.45 delivery in my zerodha account")
        self.assertEqual(planned, ["buy 10 NSE:FIXCO at 123.45 delivery in my zerodha account"])
        self.assertEqual((res["model"]["outcome"], res["model"]["calls"], res["budget"]["llm_calls"]), ("not_configured", 0, 0))

    def test_unavailable_provider_falls_back_to_the_deterministic_planner(self):
        for prov in (Raising(), provider.RecordedProvider(RECORDINGS)):
            text = "buy 10 NSE:FIXCO at 123.45 delivery in my zerodha account"   # recorded as unavailable
            res, planned = self.turn(prov, text)
            self.assertEqual(planned, [text])
            self.assertEqual(res["model"]["outcome"], "unavailable")
            self.assertIn("deterministic planner handled", " ".join(res["notes"]))

    def test_recorded_bad_answers_are_rejected_and_never_reach_the_planner(self):
        prov = provider.RecordedProvider(RECORDINGS)
        doc = json.loads(RECORDINGS.read_text())
        bad = [r for r in doc["records"] if r["id"] in ("not_json", "extra_authority_field", "float_quantity", "changed_quantity", "changed_account",
                                                         "flipped_side", "computed_price")]
        self.assertEqual(len(bad), 7)
        for r in bad:
            res, planned = self.turn(prov, r["text"])
            self.assertEqual(planned, [r["text"]], r["id"])            # the user's own words, not the model's
            self.assertEqual(res["model"]["outcome"], "rejected", r["id"])
            self.assertIsNone(res["draft"], r["id"])

    def test_a_grounded_answer_is_rendered_and_planned_deterministically(self):
        prov = provider.RecordedProvider(RECORDINGS)
        text = "I'd like to pick up 15 of FIXCO on the NSE through zerodha, buying, and I won't pay above 123.60"
        res, planned = self.turn(prov, text)
        self.assertEqual(planned, ["buy 15 NSE:FIXCO at 123.60 delivery in my zerodha account"])
        self.assertEqual((res["model"]["outcome"], res["model"]["provider"], res["budget"]["llm_calls"]), ("used", "recorded", 1))
        res, planned = self.turn(prov, "what a lovely trading day it is")
        self.assertEqual((res["model"]["outcome"], planned), ("no_order_suggested", ["what a lovely trading day it is"]))

    def test_guards_run_on_the_users_text_before_any_provider(self):
        class Boom(provider.ModelProvider):
            def suggest(self, text):
                raise AssertionError("the provider must not be asked about a refused message")
        res, planned = self.turn(Boom(), "buy 10 NSE:FIXCO at 123.45 with real money in my zerodha account")
        self.assertEqual((res["status"], planned), ("REFUSED", []))


if __name__ == "__main__":
    unittest.main()

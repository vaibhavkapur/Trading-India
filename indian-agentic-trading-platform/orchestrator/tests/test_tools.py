import unittest

from orchestrator_service import svcauth, tools
from orchestrator_service.agent import LIVE, Agent


class Registry(unittest.TestCase):
    def test_registry_is_read_only_and_closed(self):
        self.assertEqual(tools.WRITE_TOOLS, ())
        for name in tools.REGISTRY:
            self.assertNotRegex(name, r"order|approve|submit|cancel|execute|shell|sql|http|transfer|withdraw")
        with self.assertRaises(tools.ToolError) as cm:
            tools.validate("place_order", {})
        self.assertEqual(cm.exception.code, "UNKNOWN_TOOL")

    def test_arguments_are_validated(self):
        self.assertEqual(tools.validate("get_quotes", {"listing_id": "fixture:NSE:CASH:EQ:FIXCO"}), {"listing_id": "fixture:NSE:CASH:EQ:FIXCO"})
        hostile = "FIXCO; echo pwned"
        for bad in ({"listing_id": hostile}, {"listing_id": "fixture:NSE:CASH:EQ:FIXCO", "url": "http://x"}, {}, {"listing_id": 7}):
            with self.assertRaises(tools.ToolError):
                tools.validate("get_quotes", bad)
        with self.assertRaises(tools.ToolError):
            tools.validate("get_portfolio", {"account_ref": "../../etc/passwd"})

    def test_live_backend_is_loopback_only(self):
        with self.assertRaises(ValueError):
            tools.LiveBackend("https://api.kite.trade", b"x" * 32)

    def test_live_mode_requests_are_recognised(self):
        for text in ("as a live order", "real money trade", "the production exchange", "my real broker account", "an actual order"):
            self.assertTrue(LIVE.search(text), text)
        for text in ("delivery order", "deliver the brief", "relive", "paper account"):
            self.assertFalse(LIVE.search(text), text)

    def test_sessions_are_private_to_their_user(self):
        agent = Agent(tools.Backend())
        s = agent.create_session({"user_id": "usr_demo", "workspace_id": "ws_demo"})
        with self.assertRaises(tools.ToolError) as cm:
            agent.handle({"user_id": "usr_other", "workspace_id": "ws_other"}, s["session_id"], "hello")
        self.assertEqual(cm.exception.code, "NOT_FOUND")


class Signing(unittest.TestCase):
    def test_round_trip_and_tamper(self):
        secret = b"k" * 32
        p = {"user_id": "usr_demo", "workspace_id": "ws_demo", "roles": ["owner"]}
        uri = "/internal/v1/agent/sessions"
        h = svcauth.sign(secret, "bff", "POST", uri, p, b"{}")
        self.assertEqual(svcauth.verify(secret, "POST", uri, h, b"{}"), ("bff", p))
        tampered = [
            (secret, "POST", "/internal/v1/other", h, b"{}"),
            (secret, "POST", uri, h, b'{"x":1}'),
            (b"z" * 32, "POST", uri, h, b"{}"),
            (secret, "POST", uri, {**h, "X-Iatp-Timestamp": "1"}, b"{}"),
        ]
        for args in tampered:
            with self.assertRaises(PermissionError):
                svcauth.verify(*args)


if __name__ == "__main__":
    unittest.main()

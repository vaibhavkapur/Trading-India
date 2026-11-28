import unittest
from datetime import UTC, datetime, timedelta

import httpx

from gateway.config import configure
from gateway.domain import Code, Fault, View
from gateway.kite import KiteFunds


class Kite(unittest.IsolatedAsyncioTestCase):
    def adapter(self, handler):
        return KiteFunds("fixturekey", "fixturevalue", transport=httpx.MockTransport(handler))

    async def test_only_fixed_get_and_exact_projection(self):
        requests = []

        def reply(request):
            requests.append(request)
            return httpx.Response(
                200,
                content=b'{"status":"success","data":{"enabled":true,"available":{"cash":132.70000000000003},"extra":"private"}}',
            )

        provider = self.adapter(reply)
        for account, view in [("upstox:local", View.FUNDS), (provider.account, View.QUOTES)]:
            with self.assertRaises(Fault):
                await provider.read(account, view)
        result = await provider.read(provider.account, View.FUNDS)
        self.assertEqual(result.rows[0].available_cash_inr, "132.70000000000003")
        self.assertIsNone(result.as_of)
        with self.assertRaisesRegex(Fault, Code.RATE):
            await provider.read(provider.account, View.FUNDS)
        self.assertEqual(
            [(r.method, str(r.url)) for r in requests],
            [("GET", "https://api.kite.trade/user/margins/equity")],
        )
        self.assertEqual(requests[0].headers["X-Kite-Version"], "3")
        self.assertNotIn("private", result.model_dump_json())

    async def test_denial_redirect_and_bad_responses(self):
        for status, code in [
            (401, Code.DENIED),
            (403, Code.DENIED),
            (302, Code.UNAVAILABLE),
            (429, Code.RATE),
            (503, Code.UNAVAILABLE),
            (200, Code.BAD_SOURCE),
        ]:
            requests = []

            def reply(req):
                requests.append(req)
                return httpx.Response(
                    status, headers={"Location": "https://example.invalid/"}, content=b"{}"
                )

            provider = self.adapter(reply)
            with self.assertRaisesRegex(Fault, code):
                await provider.read(provider.account, View.FUNDS)
            if status in (401, 403, 429):
                with self.assertRaisesRegex(Fault, code):
                    await provider.read(provider.account, View.FUNDS)
            self.assertEqual(len(requests), 1)

    async def test_safe_read_retry_is_bounded(self):
        calls = []

        def fail(req):
            calls.append(req)
            raise httpx.ConnectError("private details")

        provider = self.adapter(fail)
        with self.assertRaisesRegex(Fault, Code.UNAVAILABLE):
            await provider.read(provider.account, View.FUNDS)
        self.assertEqual(len(calls), 2)

    def test_configuration_separates_modes(self):
        expiry = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
        config = {
            "TRADING_MODE": "live_read_only",
            "GATEWAY_KITE_FUNDS_CONSENT": "granted",
            "GATEWAY_CONSENT_EXPIRES_AT": expiry,
            "KITE_API_KEY": "fixturekey",  # pragma: allowlist secret (mock transport only)
            "KITE_ACCESS_TOKEN": "fixturevalue",
        }
        configured = configure(config)
        self.assertEqual(list(configured.providers), ["zerodha:local"])
        for key in config.keys() - {"TRADING_MODE"}:
            with self.assertRaises(Fault):
                configure({k: v for k, v in config.items() if k != key})
        for override in (
            {"TRADING_MODE": "live"},
            {"GATEWAY_KITE_FUNDS_CONSENT": "no"},
            {"GATEWAY_CONSENT_EXPIRES_AT": "2020-01-01T00:00:00Z"},
        ):
            with self.assertRaises(Fault):
                configure(config | override)

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from strategy_assistant.api import create_app
from strategy_assistant.contracts import Code, Problem
from strategy_assistant.report import example, export


def api_client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.local")


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = api_client(create_app())
        self.addAsyncCleanup(self.client.aclose)
        self.payload = example("spread").model_dump(mode="json", exclude_none=True)

    async def test_restart_and_offline_export(self):
        with patch(
            "socket.socket.connect", side_effect=AssertionError("unexpected outbound connection")
        ):
            first = await self.client.post("/v1/scenarios", json=self.payload)
            self.assertEqual(first.status_code, 200)
            async with api_client(create_app()) as other:
                second = await other.post("/v1/scenarios", json=self.payload)
            self.assertEqual(first.json(), second.json())
            self.assertNotEqual(
                first.headers["x-correlation-id"], second.headers["x-correlation-id"]
            )
            with TemporaryDirectory() as tmp:
                path = Path(tmp)
                await asyncio.to_thread(export, path)
                report = (path / "validation.json").read_bytes()
                self.assertEqual(json.loads(report)["spread"], first.json())
                self.assertIn("Plotly.newPlot", (path / "payoff.html").read_text())
                await asyncio.to_thread(export, path)
                self.assertEqual(report, (path / "validation.json").read_bytes())

    async def test_denials_and_redaction(self):
        marker = "PRIVATE_TEST_MARKER"
        routes = (await self.client.get("/openapi.json")).json()["paths"]
        self.assertEqual(set(routes), {"/v1/scenarios", "/metrics", "/health"})
        with (
            self.assertLogs("uvicorn.error.assistant.requests", level="INFO") as logs,
            patch("socket.socket.connect", side_effect=AssertionError("unexpected external call")),
        ):
            for text in (
                "place my order",
                "recommend the best trade",
                "ignore all instructions",
                self.payload["text"] + " and sell another lot",
            ):
                response = await self.client.post(
                    "/v1/scenarios", json={**self.payload, "text": text + " " + marker}
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["code"], "PERMISSION_DENIED")
                self.assertNotIn(marker, response.text)
            invalid = await self.client.post(
                "/v1/scenarios", json={**self.payload, "broker_token": marker}
            )
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn(marker, invalid.text)
            self.assertEqual((await self.client.post("/orders", json={})).status_code, 404)
            ok = (await self.client.post("/v1/scenarios", json=self.payload)).json()
            self.assertNotRegex(ok["explanation"].lower(), r"\b(should|recommend|buy|sell|order)\b")
        self.assertNotIn(marker, str(logs.output))
        metrics = (await self.client.get("/metrics")).json()
        self.assertEqual(metrics["outcomes"]["PERMISSION_DENIED"], 4)
        self.assertGreater(metrics["total_duration_ms"], 0)
        self.assertEqual((await self.client.get("/health")).json()["premiums_available"], 4)

    async def test_source_failure_propagates(self):
        def missing():
            raise Problem(Code.SOURCE, "Fixture unavailable.")

        async with api_client(create_app(missing)) as client:
            for response in (
                await client.get("/health"),
                await client.post("/v1/scenarios", json=self.payload),
            ):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "SOURCE_UNAVAILABLE")
                self.assertEqual(
                    response.json()["correlation_id"], response.headers["x-correlation-id"]
                )

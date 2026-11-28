import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx

from fo_margin.api import create_app
from fo_margin.service import Engine
from tests.support import copy_fixtures, example, live_inputs


class Replay(TestCase):
    def test_restarts_and_missing_inputs(self):
        with (
            TemporaryDirectory() as tmp,
            patch("socket.socket.connect", side_effect=AssertionError("unexpected network")),
        ):
            copy_fixtures(tmp)
            r = Engine(fixture_dir=tmp).evaluate(example())
            self.assertEqual(r, Engine(fixture_dir=tmp).evaluate(example()))
            path = Path(tmp) / "previews.v1.json"
            data = json.loads(path.read_text())
            for change, code in [
                ({"observed_at": "2026-11-23T04:00:00Z"}, "STALE_INPUT"),
                ({"schema_version": "2.0"}, "INVALID_INPUT"),
                ({"market_snapshot_id": "other"}, "STALE_INPUT"),
            ]:
                path.write_text(json.dumps(dict(data, **change)))
                result = Engine(fixture_dir=tmp).evaluate(example())
                self.assertEqual(result["quotes"][0], r["quotes"][0])
                self.assertEqual(result["quotes"][1]["error_code"], code)
                self.assertEqual(result["status"], "partial")
            path.unlink()
            self.assertEqual(
                Engine(fixture_dir=tmp).evaluate(example())["coverage"],
                {"available": 1, "requested": 2},
            )

    def test_live_service_reads_current_mapping_without_leaking_it(self):
        env, market, req = live_inputs()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "market.json"
            path.write_text(market.model_dump_json())
            engine = Engine(dict(env, MARGIN_MARKET_FILE=str(path)))
            with patch("http.client.HTTPSConnection") as conn, self.assertLogs("fo_margin") as logs:
                response = conn.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = (
                    b'{"status":"success","data":{"initial":{"total":222},"final":{"total":111}}}'
                )
                result = engine.evaluate(req.model_dump())
                self.assertEqual(result["quotes"][0]["required_paise"], 11100)
                self.assertIsNone(result["quotes"][0]["gross_paise"])
                self.assertIsNone(result["quotes"][0]["as_of"])
                self.assertIsNotNone(result["quotes"][0]["ingested_at"])
                self.assertEqual(result["scenarios"], [])
                self.assertNotIn("NIFTYDEMO", " ".join(logs.output))
                self.assertNotIn("demo:demo", json.dumps(result))
                self.assertEqual(engine.evaluate(req.model_dump())["status"], "unavailable")


class Http(IsolatedAsyncioTestCase):
    async def test_http_contract_and_health(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app({})), base_url="http://test"
        ) as client:
            body = example()
            res = await client.post("/v1/estimate", json=body)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), Engine().evaluate(body))
            body["legs"][0]["quantity"] = 1
            err = await client.post("/v1/estimate", json=body)
            self.assertEqual((err.status_code, err.json()["error_code"]), (422, "INVALID_LOT"))
            malformed = await client.post("/v1/estimate", json={"private": "never-echo"})
            self.assertNotIn("never-echo", malformed.text)
            self.assertEqual(malformed.json()["error_code"], "INVALID_INPUT")
            self.assertEqual((await client.post("/orders", json=body)).status_code, 404)
            counts = (await client.get("/health")).json()["counts"]
            self.assertEqual(
                (counts["requests"], counts["ok"], counts["INVALID_LOT"], counts["INVALID_INPUT"]),
                (3, 1, 1, 1),
            )

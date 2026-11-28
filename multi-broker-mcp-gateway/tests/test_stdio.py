import json
import tempfile
import unittest

import jsonschema

from examples.client import ACCOUNTS, session


class Stdio(unittest.IsolatedAsyncioTestCase):
    async def test_protocol_and_restart(self):
        runs = []
        for _ in range(2):
            async with session() as client:
                tools = (await client.list_tools()).tools
                self.assertEqual(
                    {t.name for t in tools},
                    {"get_positions", "get_funds", "get_holdings", "get_quotes"},
                )
                self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
                results = {}
                for tool in tools:
                    answer = await client.call_tool(tool.name, {"accounts": ACCOUNTS})
                    self.assertFalse(answer.isError)
                    payload = answer.structuredContent
                    jsonschema.validate(payload, tool.outputSchema)
                    self.assertEqual(json.loads(answer.content[0].text), payload)
                    results[tool.name] = payload["results"]
                self.assertEqual(results["get_quotes"][1]["error"], "UNSUPPORTED_CAPABILITY")
                self.assertEqual(results["get_holdings"][1]["rows"][0]["average_price_inr"], None)
                self.assertEqual(results["get_positions"][1]["rows"], [])
                self.assertFalse(results["get_positions"][1]["partial"])
                runs.append(results)
        self.assertEqual(*runs)

    async def test_escalation_and_redacted_wire_traces(self):
        with tempfile.TemporaryFile(mode="w+") as logs:
            async with session(logs) as client:
                for name, args, code in [
                    ("move_funds", {"accounts": ACCOUNTS}, "UNSUPPORTED_CAPABILITY"),
                    ("place_order", {}, "UNSUPPORTED_CAPABILITY"),
                    ("get_funds", {"accounts": ["zerodha:private"]}, "PERMISSION_DENIED"),
                    (
                        "get_funds",
                        {"accounts": ACCOUNTS, "token": "sensitive-test-marker"},
                        "INVALID_INPUT",
                    ),
                ]:
                    result = await client.call_tool(name, args)
                    self.assertTrue(result.isError)
                    self.assertEqual(result.content[0].text, code)
                await client.send_ping()
            logs.seek(0)
            raw = logs.read()
            self.assertEqual(len(raw.splitlines()), 4)
            for marker in [
                *ACCOUNTS,
                "zerodha:private",
                "sensitive-test-marker",
                "place_order",
                "move_funds",
            ]:
                self.assertNotIn(marker, raw)
            self.assertEqual(
                len({json.loads(line)["correlation_id"] for line in raw.splitlines()}), 4
            )

"""Run the synthetic example over a real SDK stdio session."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ["zerodha:demo", "upstox:demo"]


@asynccontextmanager
async def session(errlog=sys.stderr):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gateway.server"],
        cwd=ROOT,
        env={"TRADING_MODE": "fixture"},
    )
    async with (
        stdio_client(params, errlog=errlog) as (reader, writer),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        yield client


async def run():
    async with session() as client:
        await client.send_ping()
        output = {
            "mode": "fixture",
            "health": "ready",
            "tools": [t.name for t in (await client.list_tools()).tools],
        }
        for name in ("get_holdings", "get_funds", "get_quotes", "get_positions"):
            result = await client.call_tool(name, {"accounts": ACCOUNTS})
            if result.isError:
                raise RuntimeError(result.content[0].text)
            output[name] = result.structuredContent
        denied = await client.call_tool("get_funds", {"accounts": ["zerodha:ungranted"]})
        if not denied.isError:
            raise RuntimeError("Ungranted account returned a result")
        output["ungranted_account"] = denied.content[0].text
        return output


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run()), indent=2))

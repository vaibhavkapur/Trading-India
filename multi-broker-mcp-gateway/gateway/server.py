"""Private, single-principal stdio entry point."""

import asyncio
import json
import logging

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .config import configure
from .domain import TOOLS, Code, Fault, PortfolioQuery, Response
from .service import trace


def create_server(gateway):
    server = Server("indian-multi-broker", version="0.1.0")

    @server.list_tools()
    async def list_tools():
        return [
            types.Tool(
                name=cap.name,
                description=f"Read normalized {cap.view.value} for explicitly granted accounts.",
                inputSchema=PortfolioQuery.model_json_schema(),
                outputSchema=Response.model_json_schema(mode="serialization"),
                annotations=types.ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True
                ),
            )
            for cap in TOOLS.values()
            if any(gateway.allowed(g.account, cap.view) for g in gateway.grants)
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            result = await gateway.query(name, arguments)
            data = result.model_dump(mode="json")
            return types.CallToolResult(
                structuredContent=data,
                content=[types.TextContent(type="text", text=json.dumps(data))],
            )
        except Fault as exc:
            code = exc.code
        except Exception:
            code = Code.UNAVAILABLE
        return types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text=code.value)]
        )

    return server


async def main():
    # The SDK's generic validation diagnostics can contain arbitrary client input.
    # Emit only the gateway's structured event allowlist on stderr.
    logging.disable(logging.CRITICAL)
    server = create_server(configure())
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Fault as exc:
        trace({"event": "startup_failed", "error": exc.code.value})
        raise SystemExit(2) from None

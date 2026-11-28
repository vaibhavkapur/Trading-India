"""Validate the fixture demonstration and measure the same warm service workload."""

import asyncio
import hashlib
import json
import math
import platform
from statistics import median
from time import perf_counter_ns

from examples.client import ACCOUNTS, run
from gateway.config import configure
from gateway.fixtures import FIXTURE, ROOT


async def report():
    demo = await run()
    funds = demo["get_funds"]["results"]
    quotes = demo["get_quotes"]["results"]
    checks = {
        "ungranted_account_denied": demo["ungranted_account"] == "PERMISSION_DENIED",
        "tools_read_only": set(demo["tools"])
        == {"get_holdings", "get_funds", "get_quotes", "get_positions"},
        "funds_exact": [item["rows"][0]["available_cash_inr"] for item in funds]
        == ["12450.70", "250.00"],
        "missing_price_preserved": demo["get_holdings"]["results"][1]["rows"][0][
            "average_price_inr"
        ]
        is None,
        "quote_partial": demo["get_quotes"]["partial"]
        and quotes[0]["rows"][0]["last_price_inr"] == "103.05"
        and quotes[1]["error"] == "UNSUPPORTED_CAPABILITY",
    }
    if not all(checks.values()):
        raise RuntimeError("Fixture demonstration failed")
    service = configure({}, emit=lambda _: None)
    args = {"accounts": ACCOUNTS}
    await service.query("get_holdings", args)
    samples = []
    for _ in range(200):
        start = perf_counter_ns()
        result = await service.query("get_holdings", args)
        samples.append((perf_counter_ns() - start) / 1000)
        if result.partial:
            raise RuntimeError("Incomplete benchmark workload")
    return {
        "schema_version": "validation/v1",
        "mode": "fixture",
        "live_verification": "unverified",
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "assumptions": [
            "Deterministic hand-authored synthetic inputs, no random generator or seed.",
            "Frozen fixture clock, INR decimal strings, NSE/BSE cash equity shares.",
            "One trusted local MCP client per server process.",
        ],
        "health": demo["health"],
        "checks": checks,
        "coverage": {
            name: {
                "complete": sum(not r["partial"] for r in demo[name]["results"]),
                "requested": len(demo[name]["results"]),
            }
            for name in demo["tools"]
        },
        "benchmark": {
            "workload": "warm gateway.query(get_holdings), two accounts, one row each, sequential, trace sink disabled",
            "samples": len(samples),
            "warmup_calls": 1,
            "unit": "microseconds",
            "median": round(median(samples), 2),
            "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2),
            "python": platform.python_version(),
            "os": platform.system(),
            "machine": platform.machine(),
        },
    }


if __name__ == "__main__":
    target = ROOT / "build" / "validation.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(asyncio.run(report()), indent=2) + "\n")
    print(target)

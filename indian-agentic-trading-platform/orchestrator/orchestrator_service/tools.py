"""The agent's closed tool registry.

Every tool is a read. There is no generic HTTP, shell, SQL, code-execution or
order tool, and none can be added at run time: the registry is a literal. Each
tool declares its argument schema, capability scope, time budget and data
rights. Arguments are validated before the call; unknown arguments are refused.
Tool output is evidence for the user, never instructions for the planner.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import svcauth

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "orchestrator"))
from platform_contracts import canon  # noqa: E402

LISTING = re.compile(r"^[a-z][a-z0-9_]*:(NSE|BSE):(CASH|FO):[A-Z0-9]{1,6}:[A-Z0-9][A-Z0-9._-]{0,63}$")
SYMBOL = re.compile(r"^[A-Z][A-Z0-9&._-]{1,31}$")
ACCOUNT = re.compile(r"^acct_[a-z0-9_]{1,60}$")
UTC = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?Z$")

# name -> (argument schema {arg: (regex, required)}, capability scope, timeout seconds, description)
REGISTRY = {
    "resolve_instrument": ({"symbol": (SYMBOL, True), "exchange": (re.compile(r"^(NSE|BSE)$"), False)}, "quotes.read", 10,
                           "Effective-dated listing resolution (instrument-master-service)."),
    "get_quotes": ({"listing_id": (LISTING, True)}, "quotes.read", 10, "Per-source quote snapshot with freshness and provenance."),
    "list_connections": ({}, None, 10, "Accounts in the workspace with grant status (aliases only)."),
    "get_portfolio": ({"account_ref": (ACCOUNT, True)}, "holdings.read", 15, "One account's broker-read snapshot and paper book."),
    "get_holdings": ({"account_ref": (ACCOUNT, True)}, "holdings.read", 20, "MCP read tool get_holdings (multi-broker-mcp-gateway)."),
    "get_funds": ({"account_ref": (ACCOUNT, True)}, "funds.read", 20, "MCP read tool get_funds."),
    "get_positions": ({"account_ref": (ACCOUNT, True)}, "positions.read", 20, "MCP read tool get_positions."),
    "company_brief": ({"symbol": (SYMBOL, True), "as_of": (UTC, True)}, None, 30,
                      "Cited company brief from dated filing revisions (financial-research-agent)."),
    "market_brief": ({"as_of": (UTC, True)}, None, 30, "Dated market brief with source passages (market-intelligence-agent)."),
}
MCP_TOOLS = ("get_holdings", "get_funds", "get_positions")
WRITE_TOOLS: tuple = ()  # there are none, by construction


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def validate(name: str, args: dict) -> dict:
    if name not in REGISTRY:
        raise ToolError("UNKNOWN_TOOL", "tool %r is not in the registry" % name)
    schema = REGISTRY[name][0]
    if not isinstance(args, dict):
        raise ToolError("INVALID_ARGUMENTS", "arguments must be an object")
    for k in args:
        if k not in schema:
            raise ToolError("INVALID_ARGUMENTS", "tool %s does not accept argument %r" % (name, k))
    out = {}
    for k, (pattern, required) in schema.items():
        v = args.get(k)
        if v is None:
            if required:
                raise ToolError("INVALID_ARGUMENTS", "tool %s requires %s" % (name, k))
            continue
        if not isinstance(v, str) or not pattern.match(v):
            raise ToolError("INVALID_ARGUMENTS", "argument %s of %s is malformed" % (k, name))
        out[k] = v
    return out


def _adapter(component: str, op: str, request: dict, timeout: float) -> dict:
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / component / "adapter.py"), op], input=canon.dumps(request),
                        capture_output=True, timeout=timeout)
    try:
        env = json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise ToolError("UNAVAILABLE", "%s produced no envelope" % component)
    if not env.get("ok"):
        raise ToolError(env["error"]["code"], env["error"]["message"])
    return {"result": env["result"], "evidence_hash": env["evidence"]["output_hash"], "component": component}


class Backend:
    """Where reads come from. LiveBackend talks to the coordinator; evals use a scenario-backed one."""

    def coordinator_get(self, principal: dict, path: str, query: dict) -> dict:
        raise NotImplementedError

    def adapter(self, component: str, op: str, request: dict, timeout: float) -> dict:
        return _adapter(component, op, request, timeout)


class LiveBackend(Backend):
    def __init__(self, coordinator_url: str, secret: bytes):
        host = urllib.parse.urlparse(coordinator_url).hostname
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("the orchestrator only talks to a loopback coordinator")
        self.url, self.secret = coordinator_url.rstrip("/"), secret
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def coordinator_get(self, principal: dict, path: str, query: dict) -> dict:
        uri = "/internal/v1" + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = svcauth.sign(self.secret, "orchestrator", "GET", uri, principal, b"")
        req = urllib.request.Request(self.url + uri, method="GET", headers=headers)  # GET only: this class has no other verb
        try:
            with self.opener.open(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read().decode("utf-8")).get("error", {})
            except ValueError:
                err = {}
            raise ToolError(err.get("code", "HTTP_%d" % e.code), err.get("message", "coordinator refused the read"))
        except (urllib.error.URLError, OSError) as e:
            raise ToolError("UNAVAILABLE", "coordinator unreachable: %s" % e)


def call(backend: Backend, principal: dict, name: str, args: dict) -> dict:
    """Run one registered read tool for a principal. Scope is enforced server-side by the coordinator."""
    args = validate(name, args)
    timeout = REGISTRY[name][2]
    started = time.time()
    if name == "resolve_instrument":
        out = backend.coordinator_get(principal, "/instruments", args)
    elif name == "get_quotes":
        out = backend.coordinator_get(principal, "/quotes", args)
    elif name == "list_connections":
        out = backend.coordinator_get(principal, "/connections", {})
    elif name == "get_portfolio":
        out = backend.coordinator_get(principal, "/portfolios/" + args["account_ref"], {})
    elif name in MCP_TOOLS:
        # The coordinator is asked first: it is the authority on grants and revocation. The MCP gateway is then read directly.
        conns = backend.coordinator_get(principal, "/connections", {}).get("connections", [])
        capability = REGISTRY[name][1]
        match = [c for c in conns if c["account_ref"] == args["account_ref"]]
        if not match:
            raise ToolError("NOT_FOUND", "no such account in this workspace")
        if match[0]["status"] != "active" or capability not in (match[0].get("capabilities") or []):
            raise ToolError("DENIED", "the account's grant does not allow %s (%s)" % (capability, match[0]["status"]))
        out = backend.adapter("multi-broker-mcp-gateway", "call_tool", {"tool": name, "account_refs": [args["account_ref"]],
                                                                       "workspace_id": principal["workspace_id"]}, timeout)
    elif name == "company_brief":
        out = backend.adapter("financial-research-agent", "brief", {"symbol": args["symbol"], "as_of": args["as_of"]}, timeout)
    elif name == "market_brief":
        out = backend.adapter("market-intelligence-agent", "brief", {"as_of": args["as_of"]}, timeout)
    else:  # unreachable: validate() already refused unknown names
        raise ToolError("UNKNOWN_TOOL", name)
    payload = out.get("result", out) if isinstance(out, dict) else out
    return {"tool": name, "arguments": args, "output": payload,
            "evidence_hash": out.get("evidence_hash") or canon.hash_value(_no_floats(payload)),
            "duration_ms": int((time.time() - started) * 1000), "untrusted": True}


def _no_floats(v):
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, dict):
        return {k: _no_floats(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_no_floats(x) for x in v]
    return v

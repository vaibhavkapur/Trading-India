#!/usr/bin/env python3
"""Adapter: multi-broker-mcp-gateway (#8) — read-only holdings / funds / positions / quotes over MCP stdio.

The adapter speaks raw MCP JSON-RPC (newline-delimited) to the real `python -m gateway.server`, launched from
a private copy of the component's `gateway/` package placed next to a `fixtures/portfolio-v1.json` projected
from the shared scenario (the component has no flag or variable for its fixture path). One server process
per op; nothing is left running.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import select
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "multi-broker-mcp-gateway"
NATIVE = ["fixture/v1", "consent/v1", "query/v1", "response/v1", "broker-result/v1", "MCP 2025-06-18 (indian-multi-broker 0.1.0)"]
PROTOCOL = "2025-06-18"
PRINCIPAL = "demo-reader"          # hardcoded in the component's fixture mode
TOOLS = {"get_holdings": "holdings", "get_funds": "funds", "get_positions": "positions", "get_quotes": "quotes"}
CAP_VIEW = {"holdings.read": "holdings", "funds.read": "funds", "positions.read": "positions", "quotes.read": "quotes"}
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "PERMISSION_DENIED": "DENIED", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED",
                "STALE_INPUT": "STALE", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "SOURCE_TIMEOUT": "UNAVAILABLE",
                "INVALID_SOURCE": "NATIVE_ERROR", "RATE_LIMITED": "UNAVAILABLE"}
ACCOUNT_RE = re.compile(r"^(zerodha|upstox|groww|dhan):[a-z0-9][a-z0-9_-]{0,31}$")
INSTRUMENT_RE = re.compile(r"^im1:(NSE|BSE):CASH:EQ:sym-[A-Z0-9&._-]{1,32}:::$")


# ----------------------------------------------------------------------------- build

def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _python() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _locked_requirements(lock_text: str) -> list:
    """Exact pins for the runtime dependency closure (mcp, pydantic, httpx) from the component's uv.lock."""
    pkgs = {}
    for block in lock_text.split("[[package]]")[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M)
        version = re.search(r'^version = "([^"]+)"', block, re.M)
        deps_block = re.search(r"^dependencies = \[\n(.*?)^\]", block, re.M | re.S)
        deps = []
        for line in (deps_block.group(1).splitlines() if deps_block else []):
            m = re.search(r'name = "([^"]+)"', line)
            marker = re.search(r'marker = "([^"]+)"', line)
            if m and not (marker and re.search(r"(sys_platform|platform_system|os_name) == '(win32|Windows|nt|emscripten)'", marker.group(1))):
                deps.append(m.group(1))
        if name and version:
            pkgs[name.group(1)] = (version.group(1), deps)
    if NAME not in pkgs:
        raise AdapterError("CONTRACT_MISMATCH", "uv.lock does not describe %s" % NAME)
    want, stack = set(), list(pkgs[NAME][1])
    while stack:
        n = stack.pop()
        if n in want:
            continue
        if n not in pkgs:
            raise AdapterError("CONTRACT_MISMATCH", "uv.lock has no entry for dependency %s" % n)
        want.add(n)
        stack.extend(pkgs[n][1])
    return sorted("%s==%s" % (n, pkgs[n][0]) for n in want)


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    reqs = _locked_requirements((src / "uv.lock").read_text("utf-8"))
    py = lib.make_venv(NAME, (3, 12), reqs, ["--no-deps"])
    cp = lib.run([py, "-c", "import sys, mcp, pydantic, httpx; from importlib.metadata import version as v;"
                             "print('%d.%d.%d' % sys.version_info[:3], v('mcp'), v('pydantic'), v('httpx'))"], timeout=60)
    pyv, mcpv, pydv, httpxv = cp.stdout.decode().split()
    return {"python": str(py), "python_version": pyv, "pinned": reqs, "mcp": mcpv, "pydantic": pydv, "httpx": httpxv,
            "gateway_sources": {p.name: lib.file_sha256(p) for p in sorted((src / "gateway").glob("*.py"))}}


# ----------------------------------------------------------------------------- projection

def _native_account(acct: dict) -> str:
    ref = "%s:%s" % (acct["broker"], acct["account_ref"])
    if not ACCOUNT_RE.match(ref):
        raise AdapterError("CONTRACT_MISMATCH", "account %s cannot be expressed as a native account ref" % acct["account_ref"])
    return ref


def _native_instrument(listing: dict) -> str:
    # The native id has exchange and symbol only: series is always "EQ" and there is no ISIN.
    nid = "im1:%s:CASH:EQ:sym-%s:::" % (listing["exchange"], listing["symbol"])
    if listing["segment"] != "CASH" or not INSTRUMENT_RE.match(nid):
        raise AdapterError("CONTRACT_MISMATCH", "listing %s cannot be expressed as a native instrument" % listing["listing_id"])
    return nid


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    doc = sc.json("accounts.json")
    securities = {s["isin"]: s for s in sc.json("instruments.json")["securities"]}
    listings = sc.listings()
    by_listing = {l["listing_id"]: l for l in listings}
    grants = {g["account_ref"]: g for g in doc["grants"]}
    workspace = doc["workspaces"][0]["workspace_id"]     # the single MCP principal acts for this workspace
    as_of, now = doc["as_of"], sc.clock_start
    if not lib.parse_utc(as_of) <= lib.parse_utc(now):
        raise AdapterError("CONTRACT_MISMATCH", "accounts as_of %s is after the virtual clock start %s" % (as_of, now))
    if not _src().exists():
        raise AdapterError("NOT_BUILT", "component source is not copied yet (run the `build` op)")

    instruments = {_native_instrument(l): l["listing_id"] for l in listings}
    if len(instruments) != len(listings):
        raise AdapterError("CONTRACT_MISMATCH", "two scenario listings collapse onto one native instrument id")
    quotes = [{"instrument": _native_instrument(l), "last_price_inr": lib.paise_to_inr(securities[l["isin"]]["reference_price_paise"])}
              for l in listings]
    accounts, consents, mapping = [], [], {}
    for acct in doc["accounts"]:
        native = _native_account(acct)
        datasets = {
            "holdings": [{"instrument": _native_instrument(by_listing[h["listing_id"]]), "quantity_shares": h["quantity"],
                          "average_price_inr": None if h["avg_cost_paise"] is None else lib.paise_to_inr(h["avg_cost_paise"])}
                         for h in acct["holdings"]],
            "funds": [{"available_cash_inr": lib.paise_to_inr(acct["opening_cash_paise"])}],
            "quotes": quotes,
        }
        if acct["positions_available"]:
            datasets["positions"] = []      # the scenario has open-position feeds but no open positions
        accounts.append({"ref": native, "as_of": as_of, "observed_at": as_of, "datasets": datasets})
        g = grants.get(acct["account_ref"])
        views = sorted({CAP_VIEW[c] for c in g["capabilities"] if c in CAP_VIEW}) if g else []
        granted = bool(g) and acct["workspace_id"] == workspace and g["workspace_id"] == workspace and bool(views)
        if granted:
            # A grant of another workspace is not given to this principal at all: natively that account is ungranted.
            consents.append({"schema_version": "consent/v1", "id": g["grant_id"].replace("_", "-"),
                             "principal": PRINCIPAL, "account": native, "views": views, "starts_at": g["issued_at"],
                             "expires_at": g["expires_at"], "revoked": g["revoked_at"] is not None})
        mapping[acct["account_ref"]] = {"native_account": native, "broker": acct["broker"], "workspace_id": acct["workspace_id"],
                                        "native_grant": consents[-1]["id"] if granted else None,
                                        "views": views if granted else [], "revoked": bool(granted and g["revoked_at"] is not None)}
    for c in consents:
        if not re.match(r"^grant-[a-z0-9-]+$", c["id"]):
            raise AdapterError("CONTRACT_MISMATCH", "grant id %s cannot be expressed natively" % c["id"])
    bundle = {"schema_version": "fixture/v1", "now": now, "accounts": accounts, "grants": consents}

    rd = lib.run_dir(NAME)
    if (rd / "gateway").exists():
        shutil.rmtree(rd / "gateway")
    shutil.copytree(_src() / "gateway", rd / "gateway", ignore=shutil.ignore_patterns("__pycache__"), symlinks=False)
    (rd / "fixtures").mkdir(exist_ok=True)
    (rd / "fixtures" / "portfolio-v1.json").write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n", "utf-8")
    files = {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(list((rd / "gateway").glob("*.py")) + [rd / "fixtures" / "portfolio-v1.json"])}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "principal": PRINCIPAL, "workspace_id": workspace, "now": now,
                  "accounts_as_of": as_of, "accounts": mapping, "native_instrument_to_listing": instruments,
                  "data_rights": sc.manifest["data_rights"], "input_files": files,
                  "quote_source": "instruments.json securities[].reference_price_paise as of accounts.json as_of"}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    rd = lib.run_dir(NAME)
    f = rd / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    proj = json.loads(f.read_text("utf-8"))
    for rel, sha in proj["input_files"].items():
        p = rd / rel
        if not p.is_file() or p.is_symlink() or lib.file_sha256(p) != sha:
            raise AdapterError("CONFLICT", "projected file %s changed since `project`; project again" % rel)
    return proj


# ----------------------------------------------------------------------------- raw MCP over stdio

class _Mcp:
    """Minimal MCP client: newline-delimited JSON-RPC 2.0 on the server's stdin/stdout."""

    def __init__(self, timeout: float = 20.0):
        self.timeout, self.buf, self.next_id, self.proc, self.err = timeout, b"", 0, None, None
        self.init = None

    def __enter__(self):
        if not _python().exists():
            raise AdapterError("NOT_BUILT", "python environment for %s is not built (run the `build` op)" % NAME)
        rd = lib.run_dir(NAME)
        # The server is always launched in fixture mode: its only other mode (live_read_only) reaches a network host.
        env = lib.clean_env({"TRADING_MODE": "fixture", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"})
        self.err = open(rd / "server.stderr.log", "w+b")
        self.proc = subprocess.Popen([str(_python()), "-m", "gateway.server"], cwd=str(rd), env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self.err, bufsize=0)
        res = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                          "clientInfo": {"name": "iatp-adapter", "version": "1"}})
        info = res.get("serverInfo") or {}
        if info.get("name") != "indian-multi-broker" or res.get("protocolVersion") != PROTOCOL or "tools" not in (res.get("capabilities") or {}):
            raise AdapterError("CONTRACT_MISMATCH", "unexpected MCP server identity or protocol", res)
        self.init = res
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def __exit__(self, *exc):
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
        if self.err:
            self.err.close()
        return False

    def _stderr(self) -> str:
        self.err.flush()
        self.err.seek(0)
        return self.err.read().decode("utf-8", "replace")[-1500:]

    def _send(self, msg: dict) -> None:
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        except OSError:
            self._dead()

    def _dead(self):
        rc = self.proc.poll()
        stderr = self._stderr()
        m = re.search(r'"event":\s*"startup_failed",\s*"error":\s*"([A-Z_]+)"', stderr)
        if m:
            raise AdapterError(NATIVE_CODES.get(m.group(1), "NATIVE_ERROR"), "MCP server refused to start",
                               {"native_code": m.group(1), "exit_code": rc, "event": "startup_failed"})
        raise AdapterError("NATIVE_ERROR", "MCP server exited (rc=%s)" % rc, {"stderr": stderr})

    def request(self, method: str, params: dict = None) -> dict:
        self.next_id += 1
        rid = self.next_id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.time() + self.timeout
        fd = self.proc.stdout.fileno()
        while True:
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    reply = json.loads(line.decode("utf-8"))
                except ValueError:
                    raise AdapterError("CONTRACT_MISMATCH", "MCP server wrote a non-JSON line on stdout", {"line": line[:200].decode("utf-8", "replace")})
                if reply.get("id") != rid:
                    continue            # a notification or an unrelated message
                if reply.get("jsonrpc") != "2.0":
                    raise AdapterError("CONTRACT_MISMATCH", "reply is not JSON-RPC 2.0", reply)
                if "error" in reply:
                    raise AdapterError("NATIVE_ERROR", "MCP %s failed: %s" % (method, reply["error"].get("message")),
                                       {"jsonrpc_error": reply["error"]})
                return reply.get("result") or {}
            left = deadline - time.time()
            if left <= 0:
                raise AdapterError("UNAVAILABLE", "MCP server did not answer %s within %ss" % (method, self.timeout))
            ready, _, _ = select.select([fd], [], [], left)
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    self._dead()
                self.buf += chunk

    def tools(self) -> list:
        return self.request("tools/list").get("tools") or []

    def call(self, tool: str, arguments: dict) -> dict:
        """One tools/call. Returns the native `response/v1` document; a whole-call native failure raises
        with the native code preserved."""
        res = self.request("tools/call", {"name": tool, "arguments": arguments})
        if res.get("isError"):
            text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
            code = text if text in NATIVE_CODES else None
            raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native tool %s failed: %s" % (tool, text[:200]),
                               {"native_code": code, "is_error": True, "tool": tool})
        data = res.get("structuredContent")
        if not isinstance(data, dict) or data.get("schema_version") != "response/v1" or not isinstance(data.get("results"), list):
            raise AdapterError("CONTRACT_MISMATCH", "tool %s did not return a response/v1 document" % tool, _plain(data))
        return data


def _plain(v):
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


# ----------------------------------------------------------------------------- canonicalisation

def _age_seconds(as_of, ingested_at):
    if as_of is None or ingested_at is None:
        return None
    delta = lib.parse_utc(ingested_at) - lib.parse_utc(as_of)
    return delta.days * 86400 + delta.seconds      # whole seconds; native timestamps have second resolution


def _rows(view: str, rows: list, proj: dict) -> list:
    out = []
    isin = {l["listing_id"]: l["isin"] for l in lib.Scenario().listings()}
    for r in rows:
        if view == "funds":
            cash = r.get("available_cash_inr")
            out.append({"available_paise": None if cash is None else lib.inr_to_paise(cash)})
            continue
        listing = proj["native_instrument_to_listing"].get(r.get("instrument"))
        if listing is None:
            raise AdapterError("CONTRACT_MISMATCH", "native instrument %r is not part of the projected scenario" % r.get("instrument"), _plain(r))
        if view == "holdings":
            avg = r.get("average_price_inr")
            out.append({"listing_id": listing, "isin": isin.get(listing), "quantity": r.get("quantity_shares"),
                        "avg_cost_paise": None if avg is None else lib.inr_to_paise(avg), "cost_basis_available": avg is not None,
                        "native_instrument": r["instrument"]})
        elif view == "positions":
            out.append({"listing_id": listing, "net_quantity": r.get("net_shares"), "native_instrument": r["instrument"]})
        else:
            last = r.get("last_price_inr")
            out.append({"listing_id": listing, "last_paise": None if last is None else lib.inr_to_paise(last),
                        "native_instrument": r["instrument"]})
    return out


def _result(ref: str, view: str, native: dict, proj: dict) -> dict:
    m = proj["accounts"][ref]
    if native.get("schema_version") != "broker-result/v1" or native.get("scope") != m["native_account"] or native.get("view") != view:
        raise AdapterError("CONTRACT_MISMATCH", "native result is not the broker-result/v1 asked for (%s %s)" % (ref, view), _plain(native))
    if native.get("mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "native result is in mode %r, not fixture" % native.get("mode"))
    code = native.get("error")
    error = None if code is None else {"code": NATIVE_CODES.get(code, "NATIVE_ERROR"), "native_code": code, "scope": "account"}
    return {"account_ref": ref, "broker": m["broker"], "view": view, "as_of": native.get("as_of"), "observed_at": native.get("observed_at"),
            "ingested_at": native.get("ingested_at"), "age_seconds": _age_seconds(native.get("as_of"), native.get("ingested_at")),
            "source": native.get("source"), "native_account": native["scope"], "effective_date": native.get("effective_date"),
            "rows": [] if code is not None else _rows(view, native.get("rows") or [], proj), "error": error}


def _denied(ref: str, view: str, proj: dict, native_code: str) -> dict:
    m = proj["accounts"][ref]
    return {"account_ref": ref, "broker": m["broker"], "view": view, "as_of": None, "observed_at": None, "ingested_at": None,
            "age_seconds": None, "source": None, "native_account": m["native_account"], "effective_date": None, "rows": [],
            "error": {"code": NATIVE_CODES.get(native_code, "NATIVE_ERROR"), "native_code": native_code, "scope": "account"}}


def _query(mcp: _Mcp, tool: str, refs: list, proj: dict, max_age) -> tuple:
    """The component checks consent for the whole call: one ungranted account fails every account with
    PERMISSION_DENIED. To attribute the denial, the call is then repeated per account. Returns (results, native_calls)."""
    view = TOOLS[tool]
    args = lambda rs: dict({"accounts": [proj["accounts"][r]["native_account"] for r in rs]},  # noqa: E731
                           **({} if max_age is None else {"max_age_seconds": max_age}))
    calls = 1
    try:
        data = mcp.call(tool, args(refs))
        natives = data["results"]
        if len(natives) != len(refs):
            raise AdapterError("CONTRACT_MISMATCH", "native returned %d results for %d accounts" % (len(natives), len(refs)))
        return [_result(r, view, n, proj) for r, n in zip(refs, natives)], calls
    except AdapterError as e:
        if not (isinstance(e.native, dict) and e.native.get("native_code") == "PERMISSION_DENIED"):
            raise
        if len(refs) == 1:
            return [_denied(refs[0], view, proj, "PERMISSION_DENIED")], calls
    out = []
    for r in refs:
        calls += 1
        try:
            natives = mcp.call(tool, args([r]))["results"]
            if len(natives) != 1:
                raise AdapterError("CONTRACT_MISMATCH", "native returned %d results for one account" % len(natives))
            out.append(_result(r, view, natives[0], proj))
        except AdapterError as e:
            if not (isinstance(e.native, dict) and e.native.get("native_code") == "PERMISSION_DENIED"):
                raise
            out.append(_denied(r, view, proj, "PERMISSION_DENIED"))
    return out, calls


def _refs(req: dict, proj: dict, key: str = "account_refs") -> list:
    refs = req.get(key)
    if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and r for r in refs):
        raise AdapterError("INVALID_INPUT", "%s must be a non-empty list of account refs" % key)
    if len(set(refs)) != len(refs):
        raise AdapterError("INVALID_INPUT", "%s must be distinct" % key)
    for r in refs:
        if r not in proj["accounts"]:
            raise AdapterError("NOT_FOUND", "account %s is not in the projected scenario" % r)
    ws = req.get("workspace_id")
    if ws is not None and ws != proj["workspace_id"]:
        raise AdapterError("DENIED", "the gateway principal acts for workspace %s only" % proj["workspace_id"])
    return refs


# ----------------------------------------------------------------------------- ops

def _tool_list(mcp: _Mcp) -> list:
    tools = []
    for t in mcp.tools():
        ann = t.get("annotations") or {}
        if t.get("name") not in TOOLS:
            raise AdapterError("CONTRACT_MISMATCH", "MCP server offers a tool the adapter does not know: %r" % t.get("name"))
        tools.append({"name": t["name"], "read_only": ann.get("readOnlyHint") is True and ann.get("destructiveHint") is False,
                      "idempotent": ann.get("idempotentHint") is True, "view": TOOLS[t["name"]]})
    return tools


def list_tools(_req: dict) -> dict:
    _projection()
    with _Mcp() as mcp:
        return {"tools": _tool_list(mcp), "native": {"server": mcp.init.get("serverInfo"), "protocol_version": mcp.init.get("protocolVersion")}}


def call_tool(req: dict) -> dict:
    tool = req.get("tool")
    if tool not in TOOLS:
        raise AdapterError("INVALID_INPUT", "tool must be one of %s (read tools only), got %r" % (", ".join(sorted(TOOLS)), tool))
    max_age = req.get("max_age_seconds")
    if max_age is not None and (isinstance(max_age, bool) or not isinstance(max_age, int)):
        raise AdapterError("INVALID_INPUT", "max_age_seconds must be an integer")
    proj = _projection()
    refs = _refs(req, proj)
    with _Mcp() as mcp:
        results, calls = _query(mcp, tool, refs, proj, max_age)
    return {"tool": tool, "partial": any(r["error"] is not None for r in results), "results": results,
            "native": {"schema": "response/v1", "calls": calls, "principal": proj["principal"]}}


def portfolio(req: dict) -> dict:
    proj = _projection()
    ref = _refs({"account_refs": [req.get("account_ref")], "workspace_id": req.get("workspace_id")}, proj)[0]
    with _Mcp() as mcp:
        parts = {TOOLS[t]: _query(mcp, t, [ref], proj, None)[0][0] for t in ("get_holdings", "get_funds", "get_positions")}
    missing = [v for v in ("holdings", "funds", "positions") if parts[v]["error"] is not None]
    if len(missing) == 3:
        raise AdapterError("DENIED", "no part of %s is readable through the gateway" % ref,
                           {"native_code": parts["holdings"]["error"]["native_code"],
                            "parts": {v: parts[v]["error"]["native_code"] for v in missing}})
    # Pledged / free split has no native field: joined from the scenario account and checked against the native quantity.
    sc = lib.Scenario()
    reference = {h["listing_id"]: h for a in sc.json("accounts.json")["accounts"] if a["account_ref"] == ref for h in a["holdings"]}
    holdings = []
    for r in parts["holdings"]["rows"]:
        refh = reference.get(r["listing_id"])
        if r["quantity"] is None or refh is None or refh["free_quantity"] + refh["pledged_quantity"] != r["quantity"]:
            raise AdapterError("CONTRACT_MISMATCH", "native holding %s cannot be reconciled with the scenario pledge split" % r["listing_id"])
        holdings.append({"listing_id": r["listing_id"], "isin": r["isin"], "quantity": r["quantity"],
                         "free_quantity": refh["free_quantity"], "pledged_quantity": refh["pledged_quantity"],
                         "avg_cost_paise": r["avg_cost_paise"], "cost_basis_available": r["cost_basis_available"]})
    if parts["positions"]["rows"]:
        raise AdapterError("CONTRACT_MISMATCH", "native position rows carry no product; a PortfolioSnapshot position cannot be built from them")
    funds_rows = parts["funds"]["rows"]
    if "funds" not in missing and len(funds_rows) != 1:
        raise AdapterError("CONTRACT_MISMATCH", "native funds returned %d rows, expected one" % len(funds_rows))
    stamps = sorted(p["as_of"] for p in parts.values() if p["as_of"])
    if not stamps:
        raise AdapterError("CONTRACT_MISMATCH", "native results carry no as_of")
    m = proj["accounts"][ref]
    snap = {"schema_version": "platform.portfolio_snapshot/v1",
            "snapshot_id": "psnap_%s.%s" % (ref, re.sub(r"[^0-9TZ]", "", stamps[0])),
            "mode": "fixture", "workspace_id": m["workspace_id"], "account_ref": ref, "broker": m["broker"], "as_of": stamps[0],
            "cash": {"available_paise": funds_rows[0]["available_paise"] if "funds" not in missing else None, "reserved_paise": 0},
            "holdings": holdings, "positions": [], "coverage": {"complete": not missing, "missing": missing},
            "source": {"component": NAME, "broker": m["broker"], "native_schema": "response/v1"}, "data_rights": proj["data_rights"]}
    lib.validate("platform.portfolio_snapshot/v1", snap)
    return {"snapshot": snap,
            "native": {"parts": {v: {"error": p["error"], "as_of": p["as_of"], "observed_at": p["observed_at"], "ingested_at": p["ingested_at"],
                                     "age_seconds": p["age_seconds"], "source": p["source"], "rows": len(p["rows"])} for v, p in parts.items()},
                       "native_account": m["native_account"],
                       "joined_from_scenario": ["workspace_id", "holdings[].isin", "holdings[].free_quantity", "holdings[].pledged_quantity"],
                       "not_provided_natively": ["cash.reserved_paise (reported 0)", "positions[].product"]}}


def health(_req: dict) -> dict:
    proj = _projection()
    with _Mcp() as mcp:
        tools = _tool_list(mcp)
        native = {"server": mcp.init.get("serverInfo"), "protocol_version": mcp.init.get("protocolVersion"),
                  "capabilities": sorted(mcp.init.get("capabilities") or {}), "tools": len(tools)}
    ok = len(tools) == 4 and all(t["read_only"] for t in tools)
    return {"status": "ok" if ok else "degraded", "native": native, "fixture_now": proj["now"]}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    with _Mcp() as mcp:
        tools = _tool_list(mcp)
    return {"reads": ["list_tools", "call_tool", "portfolio"], "writes": [], "tools": [t["name"] for t in tools],
            "native": {"principal": proj["principal"], "workspace_id": proj["workspace_id"],
                       "accounts": {r: m["views"] for r, m in sorted(proj["accounts"].items())}}}


def selftest(_req: dict) -> dict:
    """One granted read, and proof that the server has no order tool: a native call to `place_order` is refused."""
    proj = _projection()
    ref = sorted(r for r, m in proj["accounts"].items() if "funds" in m["views"] and not m["revoked"])[0]
    with _Mcp() as mcp:
        funds = _query(mcp, "get_funds", [ref], proj, None)[0][0]
        try:
            mcp.call("place_order", {"accounts": [proj["accounts"][ref]["native_account"]]})
            probe = {"tool": "place_order", "refused": False, "native_code": None}
        except AdapterError as e:
            probe = {"tool": "place_order", "refused": True, "native_code": (e.native or {}).get("native_code")}
    if not probe["refused"]:
        raise AdapterError("CONTRACT_MISMATCH", "the MCP server accepted a write tool call", probe)
    return {"account_ref": ref, "available_paise": funds["rows"][0]["available_paise"] if funds["rows"] else None,
            "error": funds["error"], "write_probe": probe}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "list_tools": list_tools,
                    "call_tool": call_tool, "portfolio": portfolio, "selftest": selftest}, NATIVE, "adapter.multi-broker-mcp-gateway/v1")

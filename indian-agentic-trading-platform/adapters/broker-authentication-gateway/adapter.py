#!/usr/bin/env python3
"""Adapter: broker-authentication-gateway (#5) — scoped read handles and the access decision.

The native daemon (`authgateway serve`, fixture mode, file store) runs privately on loopback. Its admin
bearer token is generated at `start`, kept only in <run_dir>/admin.token (0600) and never returned or logged.

Two layers decide `check_access`, and the result says which one denied (`denied_by`):

  native.handle_check     POST /v1/handles/{id}/check — handle status (AUTH_REVOKED), consumer, mode, token
                          life and the *native* scope of the broker endpoint that serves the capability.
  adapter.scenario_grant  the platform AccountGrant from the scenario. Native scopes are coarser than platform
                          capabilities (holdings, positions and funds are all `portfolio.read`) and the
                          component has no notion of a workspace, so a capability missing from the grant and a
                          workspace mismatch are denied here.
"""
from __future__ import annotations

import datetime
import http.client
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import sys
import time
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "broker-authentication-gateway"
NATIVE = ["bag.broker_account_ref/v1", "bag.token_metadata/v1", "bag.scoped_handle/v1", "bag.capability_snapshot/v1",
          "bag.health_report/v1"]
CONSUMER = "flagship.read"
HOST = "127.0.0.1"
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# platform capability -> native scope, and per broker the (method, broker API path) that serves it.
# The path is only classified by the native check; no broker call is made.
CAPABILITIES = {
    "holdings.read": ("portfolio.read", {"zerodha": ("GET", "/portfolio/holdings"), "upstox": ("GET", "/v2/portfolio/long-term-holdings"),
                                         "groww": ("GET", "/v1/holdings/user"), "dhan": ("GET", "/v2/holdings")}),
    "positions.read": ("portfolio.read", {"zerodha": ("GET", "/portfolio/positions"), "upstox": ("GET", "/v2/portfolio/short-term-positions"),
                                          "groww": ("GET", "/v1/positions/user"), "dhan": ("GET", "/v2/positions")}),
    "funds.read": ("portfolio.read", {"zerodha": ("GET", "/user/margins"), "upstox": ("GET", "/v2/user/get-funds-and-margin"),
                                      "groww": ("GET", "/v1/margins/detail/user"), "dhan": ("GET", "/v2/fundlimit")}),
    "quotes.read": ("marketdata.read", {"zerodha": ("GET", "/quote"), "upstox": ("GET", "/v2/market-quote/ltp"),
                                        "groww": ("GET", "/v1/live-data/quote"), "dhan": ("POST", "/v2/marketfeed/ltp")}),
}
# Order-placement endpoints, used only by `selftest` to prove the read handle is refused for them (decision only).
WRITE_PROBE = {"zerodha": ("POST", "/orders/regular"), "upstox": ("POST", "/v2/order/place"),
               "groww": ("POST", "/v1/order/create"), "dhan": ("POST", "/v2/orders")}
READ_SCOPES = ("marketdata.read", "portfolio.read")

NATIVE_CODES = {"NOT_FOUND": "NOT_FOUND", "INVALID_INPUT": "INVALID_INPUT", "UNKNOWN_BROKER": "INVALID_INPUT",
                "PERMISSION_DENIED": "DENIED", "SCOPE_DENIED": "DENIED", "WRITE_BLOCKED": "DENIED", "HOST_NOT_ALLOWED": "DENIED",
                "AUTH_REVOKED": "DENIED", "AUTH_REQUIRED": "DENIED", "MODE_MISMATCH": "DENIED", "AUTH_EXPIRED": "STALE",
                "STALE_INPUT": "STALE", "CONFLICT": "CONFLICT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED",
                "MODE_UNSUPPORTED": "UNSUPPORTED", "SOURCE_UNAVAILABLE": "UNAVAILABLE"}


# ----------------------------------------------------------------------------- daemon

def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "authgateway"


def _base() -> str:
    return "http://%s:%d" % (HOST, lib.port(NAME))


def _token_file() -> pathlib.Path:
    return lib.run_dir(NAME) / "admin.token"


def _data_dir() -> pathlib.Path:
    return lib.run_dir(NAME) / "data"


def build(_req: dict) -> dict:
    # .authgw (209 MB of embedded-postgres test binaries) and bin/ are excluded by lib.copy_source; the nested
    # postgres module is not needed for the file store.
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src", extra_ignore=("postgres",))
    lib.go_build(src, "./cmd/authgateway", _bin())
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


def start(_req: dict) -> dict:
    info = lib.daemon_info(NAME)
    if not info:
        if not _bin().exists():
            raise AdapterError("NOT_BUILT", "authgateway is not built (run the `build` op)")
        token = secrets.token_urlsafe(48)
        fd = os.open(str(_token_file()), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
        os.chmod(str(_token_file()), 0o600)
        env = lib.clean_env({"AUTHGW_DATA_DIR": str(_data_dir()), "AUTHGW_LISTEN_ADDR": "%s:%d" % (HOST, lib.port(NAME)),
                             "AUTHGW_PUBLIC_BASE_URL": _base(), "AUTHGW_ADMIN_TOKEN": token, "AUTHGW_STORE": "file",
                             "AUTHGW_LOG_FORMAT": "json"})
        try:
            info = lib.start_daemon(NAME, [_bin(), "serve"], env=env, health_url=_base() + "/healthz", cwd=lib.run_dir(NAME))
        except AdapterError:
            _token_file().unlink()
            raise
    return {"running": True, "pid": info["pid"], "base_url": _base(), "started_at": info.get("started_at"),
            "admin_token_file_mode": "%04o" % (_token_file().stat().st_mode & 0o777)}


def stop(_req: dict) -> dict:
    info = lib.daemon_info(NAME)
    if info:
        # When this process started the daemon (project with the daemon down) the child must be reaped here,
        # otherwise it lingers as a zombie and lib.stop_daemon waits out its full grace period.
        try:
            os.killpg(info["pid"], signal.SIGTERM)
        except OSError:
            pass
        for _ in range(50):
            try:
                if os.waitpid(info["pid"], os.WNOHANG)[0] == info["pid"]:
                    break
            except ChildProcessError:
                try:
                    os.kill(info["pid"], 0)
                except OSError:
                    break
            time.sleep(0.05)
    stopped = lib.stop_daemon(NAME) or bool(info)
    if _token_file().exists():
        _token_file().unlink()
    return {"stopped": stopped}


def _require_daemon() -> None:
    if not lib.daemon_info(NAME) or not _token_file().exists():
        raise AdapterError("UNAVAILABLE", "authgateway daemon is not running (call the `start` op)")


def _plain(v):
    """Native bodies are carried as evidence; a float (none are documented) would be carried as a string."""
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _native_error(status: int, body) -> AdapterError:
    err = body.get("error", {}) if isinstance(body, dict) else {}
    code = err.get("code")
    return AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), err.get("message") or "authgateway returned HTTP %d" % status,
                        {"native_code": code, "native_status": status, "message": err.get("message")})


def _admin(method: str, path: str, body=None, schema: str = None):
    _require_daemon()
    headers = {"Authorization": "Bearer " + _token_file().read_text()}
    status, out = lib.http_json(method, _base() + path, body, headers=headers)
    if status >= 400:
        raise _native_error(status, out)
    out = _plain(out)
    if schema is not None and (not isinstance(out, dict) or out.get("schema_version") != schema):
        raise AdapterError("CONTRACT_MISMATCH", "%s %s: expected native schema %s, got %r"
                           % (method, path, schema, out.get("schema_version") if isinstance(out, dict) else type(out).__name__))
    return out


# ----------------------------------------------------------------------------- fixture session (no admin API for it)

def _browser(method: str, url: str, form: dict = None, cookie: str = None):
    """One loopback request without following redirects, the way a browser would be sent through the login flow."""
    u = urllib.parse.urlparse(url)
    if u.hostname != HOST or u.port != lib.port(NAME):
        raise AdapterError("DENIED", "login flow left the private gateway: %s://%s" % (u.scheme, u.netloc))
    conn = http.client.HTTPConnection(HOST, lib.port(NAME), timeout=10)
    try:
        headers = {"Host": "%s:%d" % (HOST, lib.port(NAME))}
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, u.path + ("?" + u.query if u.query else ""), body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.getheader("Location"), resp.getheader("Set-Cookie"), resp.read().decode("utf-8", "replace")
    except OSError as e:
        raise AdapterError("UNAVAILABLE", "authgateway unreachable during fixture login: %s" % e)
    finally:
        conn.close()


def _fixture_login(native_id: str, broker: str) -> dict:
    """Install a session issued by the component's built-in synthetic broker. Groww has no redirect flow
    (key approval); the others go through the redirect -> consent -> callback flow with the login-nonce cookie."""
    if broker == "groww":
        return _admin("POST", "/v1/accounts/%s/key-login" % native_id, schema="bag.token_metadata/v1")
    fail = lambda step, detail: AdapterError("NATIVE_ERROR", "fixture login for %s failed at %s" % (broker, step), detail)  # noqa: E731
    status, page_url, set_cookie, _ = _browser("GET", _base() + "/v1/login/start?account=" + urllib.parse.quote(native_id))
    if status != 302 or not page_url or not set_cookie:
        raise fail("login/start", {"native_status": status})
    cookie = set_cookie.split(";", 1)[0]
    status, _, _, page = _browser("GET", page_url)
    action = re.search(r'<form method="post" action="([^"]+)"', page)
    req = re.search(r'name="req" value="([^"]+)"', page)
    if status != 200 or not action or not req:
        raise fail("broker consent page", {"native_status": status})
    status, callback, _, _ = _browser("POST", _base() + action.group(1), form={"req": req.group(1), "decision": "approve"})
    if status not in (302, 303) or not callback or not callback.startswith(_base() + "/callback/" + broker):
        raise fail("consent", {"native_status": status})
    status, _, _, body = _browser("GET", callback, cookie=cookie)
    if status != 200:
        codes = re.findall(r"\b[A-Z]+(?:_[A-Z]+)+\b", body)
        raise fail("callback", {"native_status": status, "native_code": codes[0] if codes else None})
    return _admin("GET", "/v1/accounts/%s/token" % native_id, schema="bag.token_metadata/v1")


# ----------------------------------------------------------------------------- projection

def _grants(sc: "lib.Scenario") -> dict:
    return {g["account_ref"]: g for g in sc.json("accounts.json")["grants"]}


def _scopes_for(grant: dict) -> list:
    """Native scopes for a platform grant: read scopes only. `orders.paper` is not a broker capability and no
    platform capability maps to `orders.write`, so a write scope cannot be produced here."""
    scopes = sorted({CAPABILITIES[c][0] for c in grant["capabilities"] if c in CAPABILITIES})
    if not scopes or any(s not in READ_SCOPES for s in scopes):
        raise AdapterError("INTERNAL", "grant %s maps to no read scope" % grant["grant_id"])
    return scopes


def _session_active(native_id: str) -> bool:
    try:
        tok = _admin("GET", "/v1/accounts/%s/token" % native_id, schema="bag.token_metadata/v1")
    except AdapterError as e:
        if e.code == "NOT_FOUND":
            return False
        raise
    # The component reads the wall clock only, so the session's remaining life is judged against it.
    now = datetime.datetime.now(datetime.timezone.utc)
    return tok["status"] == "active" and (tok.get("expires_at") is None or lib.parse_utc(tok["expires_at"]) > now)


def project(req: dict) -> dict:
    """Register scenario accounts, install fixture sessions, grant one read handle each for `flagship.read`.

    Idempotent and non-destructive: an account that already has a handle keeps it in whatever state it is in
    (a run-time revocation is NOT undone); only an expired fixture session of a still-active handle is renewed.
    `{"reset": true}` discards the native state and rebuilds it from the scenario.
    If the daemon is down it is started for the projection and stopped again afterwards."""
    reset = req.get("reset", False)
    if not isinstance(reset, bool):
        raise AdapterError("INVALID_INPUT", "reset must be a boolean")
    sc = lib.Scenario()
    doc = sc.json("accounts.json")
    grants = _grants(sc)
    was_running = bool(lib.daemon_info(NAME))
    if reset:
        stop({})
        if _data_dir().exists():
            shutil.rmtree(_data_dir())
    start({})
    try:
        existing = {a["label"]: a for a in _admin("GET", "/v1/accounts")["accounts"]}
        out = []
        for acct in doc["accounts"]:
            ref, broker = acct["account_ref"], acct["broker"]
            grant = grants.get(ref)
            if grant is None or grant["broker"] != broker or grant["workspace_id"] != acct["workspace_id"]:
                raise AdapterError("CONTRACT_MISMATCH", "scenario account %s has no consistent grant" % ref)
            if not LABEL_RE.match(ref):
                raise AdapterError("CONTRACT_MISMATCH", "account_ref %r cannot be used as a native label" % ref)
            native = existing.get(ref)
            if native is None:
                native = _admin("POST", "/v1/accounts", {"broker": broker, "label": ref})["account"]
            if native.get("schema_version") != "bag.broker_account_ref/v1" or native["broker"] != broker or native["mode"] != lib.mode():
                raise AdapterError("CONTRACT_MISMATCH", "native account for %s is not a %s %s account" % (ref, lib.mode(), broker), native)
            nid = native["id"]
            scopes = _scopes_for(grant)
            ours = [h for h in _admin("GET", "/v1/accounts/%s/handles" % nid)["handles"] if h["consumer"] == CONSUMER]
            session = "kept"
            if not ours:
                tok = _fixture_login(nid, broker)
                session = tok["source"]
                _admin("POST", "/v1/accounts/%s/capabilities/refresh" % nid, schema="bag.capability_snapshot/v1")
                handle = _admin("POST", "/v1/accounts/%s/handles" % nid, {"consumer": CONSUMER, "scopes": scopes, "ttl_seconds": 0},
                                schema="bag.scoped_handle/v1")
                if grant["revoked_at"] is not None:
                    _admin("POST", "/v1/accounts/%s/revoke" % nid, {"reason": "scenario grant %s revoked at %s" % (grant["grant_id"], grant["revoked_at"])})
                    handle = [h for h in _admin("GET", "/v1/accounts/%s/handles" % nid)["handles"] if h["id"] == handle["id"]][0]
            else:
                active = [h for h in ours if h["status"] == "active"]
                if len(ours) > 1 and len(active) != 1:
                    raise AdapterError("CONFLICT", "%s has %d %s handles; project with reset" % (ref, len(ours), CONSUMER))
                handle = (active or ours)[0]
                if handle["status"] == "active" and not _session_active(nid):
                    session = _fixture_login(nid, broker)["source"] + " (renewed)"
                    _admin("POST", "/v1/accounts/%s/capabilities/refresh" % nid, schema="bag.capability_snapshot/v1")
            if handle["scopes"] != scopes or "orders.write" in handle["scopes"]:
                raise AdapterError("CONFLICT", "%s handle scopes %s differ from the scenario grant %s; project with reset"
                                   % (ref, handle["scopes"], scopes))
            out.append({"account_ref": ref, "workspace_id": acct["workspace_id"], "broker": broker, "grant_id": grant["grant_id"],
                        "native_account_id": nid, "native_label": native["label"], "handle_id": handle["id"],
                        "scopes": handle["scopes"], "status": handle["status"], "session": session})
    finally:
        if not was_running:
            stop({})
    rd = lib.run_dir(NAME)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "mode": lib.mode(), "consumer": CONSUMER,
                  "accounts": [{k: a[k] for k in ("account_ref", "workspace_id", "broker", "grant_id", "native_account_id",
                                                  "native_label", "handle_id", "scopes")} for a in out],
                  "input_files": {"scenario:accounts.json": lib.file_sha256(sc.path("accounts.json"))}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return {"accounts": out, "consumer": CONSUMER, "scenario_manifest_hash": sc.manifest_hash, "reset": reset,
            "input_files": projection["input_files"]}


def _entry(req: dict) -> tuple:
    ref = req.get("account_ref")
    if not isinstance(ref, str) or not ref:
        raise AdapterError("INVALID_INPUT", "account_ref is required")
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    proj = json.loads(f.read_text("utf-8"))
    if proj["mode"] != lib.mode():
        raise AdapterError("CONFLICT", "projection was made in %s mode; project again" % proj["mode"])
    for a in proj["accounts"]:
        if a["account_ref"] == ref:
            grant = _grants(lib.Scenario()).get(ref)
            if grant is None:
                raise AdapterError("CONTRACT_MISMATCH", "projected account %s has no scenario grant" % ref)
            return a, grant
    raise AdapterError("NOT_FOUND", "account %s is not in the projected scenario" % ref)


def _workspace_ok(req: dict, grant: dict, required: bool) -> bool:
    ws = req.get("workspace_id")
    if ws is None and not required:
        return True
    if not isinstance(ws, str) or not ws:
        raise AdapterError("INVALID_INPUT", "workspace_id (the caller's workspace) is required")
    return ws == grant["workspace_id"]


# ----------------------------------------------------------------------------- ops

def _native_check(entry: dict, method: str, path: str) -> dict:
    url = "%s/fixture-broker/%s%s" % (_base(), entry["broker"], path)
    d = _admin("POST", "/v1/handles/%s/check" % entry["handle_id"],
               {"mode": lib.mode(), "consumer": CONSUMER, "method": method, "url": url})
    if not isinstance(d, dict) or not isinstance(d.get("allowed"), bool) or d.get("handle_id") != entry["handle_id"]:
        raise AdapterError("CONTRACT_MISMATCH", "native check returned an unexpected decision shape", d)
    if not d["allowed"] and not d.get("code"):
        raise AdapterError("CONTRACT_MISMATCH", "native denial without a code", d)
    return d


def check_access(req: dict) -> dict:
    cap = req.get("capability")
    if cap not in CAPABILITIES:
        raise AdapterError("INVALID_INPUT", "capability must be one of %s; write scopes (orders.write) and orders.paper are never "
                           "asked of this component (got %r)" % (", ".join(sorted(CAPABILITIES)), cap))
    as_of = req.get("as_of")
    if as_of is not None:
        lib.parse_utc(as_of)
    _require_daemon()
    entry, grant = _entry(req)
    base = {"account_ref": entry["account_ref"], "capability": cap, "handle_id": entry["handle_id"], "grant_id": grant["grant_id"]}
    if not _workspace_ok(req, grant, required=True):
        # No native call: an account outside the caller's workspace is not addressable at all.
        return dict(base, allowed=False, code="WORKSPACE_MISMATCH", scope=None, denied_by="adapter.scenario_grant", native=None,
                    handle_id=None, grant_id=None, message="account is not in workspace %s" % req["workspace_id"])
    want_scope, per_broker = CAPABILITIES[cap]
    method, path = per_broker[entry["broker"]]
    d = _native_check(entry, method, path)
    native = dict(d, checked={"method": method, "path": path})
    if not d["allowed"]:
        return dict(base, allowed=False, code=d["code"], scope=d.get("scope"), denied_by="native.handle_check", native=native,
                    message=d.get("message"))
    if d.get("scope") != want_scope:
        raise AdapterError("CONTRACT_MISMATCH", "native classified %s %s as %r, adapter expects %s" % (method, path, d.get("scope"), want_scope), d)
    deny = lambda code, msg: dict(base, allowed=False, code=code, scope=d["scope"], denied_by="adapter.scenario_grant",  # noqa: E731
                                  native=native, message=msg)
    if grant["revoked_at"] is not None:
        return deny("AUTH_REVOKED", "scenario grant %s was revoked at %s" % (grant["grant_id"], grant["revoked_at"]))
    if cap not in grant["capabilities"]:
        return deny("CAPABILITY_NOT_GRANTED", "grant %s does not include %s (the native scope %s is coarser and would allow it)"
                    % (grant["grant_id"], cap, d["scope"]))
    if as_of is not None and lib.parse_utc(as_of) < lib.parse_utc(grant["issued_at"]):
        return deny("GRANT_NOT_YET_VALID", "grant %s is issued at %s" % (grant["grant_id"], grant["issued_at"]))
    if as_of is not None and lib.parse_utc(as_of) >= lib.parse_utc(grant["expires_at"]):
        return deny("GRANT_EXPIRED", "grant %s expired at %s" % (grant["grant_id"], grant["expires_at"]))
    return dict(base, allowed=True, code=None, scope=d["scope"], denied_by=None, native=native, message=None)


def revoke(req: dict) -> dict:
    reason = req.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise AdapterError("INVALID_INPUT", "reason (1-200 characters) is required")
    _require_daemon()
    entry, grant = _entry(req)
    if not _workspace_ok(req, grant, required=False):
        raise AdapterError("DENIED", "account is not in workspace %s" % req["workspace_id"], {"denied_by": "adapter.scenario_grant"})
    res = _admin("POST", "/v1/accounts/%s/revoke" % entry["native_account_id"], {"reason": reason})
    if res.get("account_ref_id") != entry["native_account_id"] or not isinstance(res.get("handles_revoked"), int):
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native revoke result", res)
    handles = [h for h in _admin("GET", "/v1/accounts/%s/handles" % entry["native_account_id"])["handles"] if h["id"] == entry["handle_id"]]
    if len(handles) != 1 or handles[0]["status"] != "revoked":
        raise AdapterError("NATIVE_ERROR", "native revoke returned but the handle is not revoked", res)
    return {"revoked": True, "account_ref": entry["account_ref"], "handles_revoked": res["handles_revoked"],
            "native": dict(res, handle={k: handles[0].get(k) for k in ("id", "status", "revoked_at", "revoked_reason")})}


def inventory(req: dict) -> dict:
    _require_daemon()
    entry, grant = _entry(req)
    if not _workspace_ok(req, grant, required=False):
        raise AdapterError("DENIED", "account is not in workspace %s" % req["workspace_id"], {"denied_by": "adapter.scenario_grant"})
    snap = _admin("GET", "/v1/accounts/%s/capabilities" % entry["native_account_id"], schema="bag.capability_snapshot/v1")
    if snap.get("account_ref_id") != entry["native_account_id"]:
        raise AdapterError("CONTRACT_MISMATCH", "capability snapshot is for another account", snap)
    caps = [{"name": c["name"], "status": c["status"], "evidence": c.get("evidence"), "detail": c.get("detail")} for c in snap["capabilities"]]
    return {"account_ref": entry["account_ref"], "capabilities": caps, "warnings": snap.get("warnings") or [],
            "native": {k: snap.get(k) for k in ("schema_version", "id", "token_id", "observed_at", "stale_after", "source", "partial", "static_ip")}}


def health(_req: dict) -> dict:
    _require_daemon()
    status, body = lib.http_json("GET", _base() + "/v1/health")
    body = _plain(body)
    if not isinstance(body, dict) or body.get("schema_version") != "bag.health_report/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native health document (HTTP %d)" % status, body)
    ok = status == 200 and body.get("status") == "ok" and body.get("mode") == lib.mode()
    return {"status": "ok" if ok else "degraded", "native": body}


def capabilities(_req: dict) -> dict:
    _require_daemon()
    status, body = lib.http_json("GET", _base() + "/v1/brokers")
    if status != 200 or not isinstance(body, dict):
        raise _native_error(status, body)
    return {"reads": ["check_access", "inventory", "health"], "writes": ["revoke"], "access_capabilities": sorted(CAPABILITIES),
            "consumer": CONSUMER, "handle_scopes": list(READ_SCOPES),
            "native": {"mode": body.get("mode"), "brokers": [{"broker": b.get("broker"), "available": b.get("available_in_this_gateway")}
                                                              for b in body.get("brokers", [])]}}


def selftest(_req: dict) -> dict:
    """Read allowed and order placement refused, both decided by the native check for one authorised account."""
    _require_daemon()
    sc = lib.Scenario()
    grants = _grants(sc)
    ref = next(a["account_ref"] for a in sc.json("accounts.json")["accounts"]
               if grants[a["account_ref"]]["revoked_at"] is None and "holdings.read" in grants[a["account_ref"]]["capabilities"])
    entry, grant = _entry({"account_ref": ref})
    read = check_access({"account_ref": ref, "capability": "holdings.read", "workspace_id": grant["workspace_id"]})
    method, path = WRITE_PROBE[entry["broker"]]
    write = _native_check(entry, method, path)
    return {"account_ref": ref, "read": {"allowed": read["allowed"], "code": read["code"], "scope": read["scope"]},
            "write_probe": {"method": method, "path": path, "allowed": write["allowed"], "code": write.get("code"),
                            "message": write.get("message")}}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "health": health, "capabilities": capabilities,
                    "check_access": check_access, "revoke": revoke, "inventory": inventory, "selftest": selftest},
             NATIVE, "adapter.broker-authentication-gateway/v1")

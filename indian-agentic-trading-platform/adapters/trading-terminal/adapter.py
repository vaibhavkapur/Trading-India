#!/usr/bin/env python3
"""Adapter: trading-terminal (#6) — independent pre-trade preview (charges, margin, risk checks) and reusable UI assets.

The terminal embeds its fixtures at compile time, so `build` writes the scenario into the private source copy's
fixtures/v1 and compiles; `project` verifies that the binary on disk was built from the current scenario.
Only read routes and POST /api/v1/orders/preview are called. The terminal's approve / submit / cancel routes have no op.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import pathlib
import re
import secrets as _secrets
import shutil
import sys
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "trading-terminal"
NATIVE = ["trading-terminal schema_version v1"]
SCHEMA = "v1"
LISTING_RE = re.compile(r"^[a-z][a-z0-9_]*:(NSE|BSE):(CASH|FO):([A-Z0-9]{1,6}):([A-Z0-9][A-Z0-9._-]{0,63})$")
PRODUCT_TO_NATIVE = {"DELIVERY": "CNC", "INTRADAY": "MIS"}
PRODUCT_FROM_NATIVE = {v: k for k, v in PRODUCT_TO_NATIVE.items()}
QUOTE_BROKER_ORDER = ("zerodha", "upstox", "groww", "dhan")
GENERATED = ("accounts.json", "instruments.json", "watchlists.json", "quotes.json", "portfolios.json", "holidays.json")
NATIVE_CODES = {
    "INVALID_INPUT": "INVALID_INPUT", "VALIDATION_FAILED": "INVALID_INPUT", "RISK_CHECK_FAILED": "DENIED", "UNAUTHORIZED": "DENIED",
    "FORBIDDEN_ACCOUNT_ACCESS": "DENIED", "LIVE_WRITE_UNAVAILABLE": "DENIED", "NOT_FOUND": "NOT_FOUND", "STALE_INPUT": "STALE",
    "SESSION_CLOSED": "DENIED", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "RATE_LIMITED": "UNAVAILABLE", "SOURCE_UNAVAILABLE": "UNAVAILABLE",
    "PREVIEW_TERMS_MUTATED": "CONFLICT", "APPROVAL_EXPIRED": "STALE", "APPROVAL_ALREADY_USED": "CONFLICT",
}
ASSETS = (("terminal.css", "web/static/styles.css"), ("contracts.ts", "web/src/contracts.ts"))
FORMATTER_SOURCE = "web/static/terminal.js"


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "trading-terminal"


def _assets_dir() -> pathlib.Path:
    return lib.build_dir(NAME) / "assets"


def _native_id(listing_id: str) -> str:
    m = LISTING_RE.match(listing_id) if isinstance(listing_id, str) else None
    if not m or m.group(2) != "CASH":
        raise AdapterError("INVALID_INPUT", "listing_id %r is not a cash listing id" % (listing_id,))
    return "%s:CASH:%s" % (m.group(1), m.group(4))


# ----------------------------------------------------------------------------- scenario -> native fixtures

def _fixture_docs(sc: "lib.Scenario") -> tuple:
    """The six fixture documents the terminal is compiled with, and the id mapping. Pure function of the scenario."""
    inst, acc, policy, cal = sc.json("instruments.json"), sc.json("accounts.json"), sc.json("policy.json"), sc.json("calendar.json")
    sid, start = sc.manifest["scenario_id"], sc.clock_start
    listings = sc.listings()
    circuits = {c["listing_id"]: c for c in inst.get("circuit_limits", [])}
    mapping, no_circuit = {}, []
    instruments = []
    for l in listings:
        nid = _native_id(l["listing_id"])
        if nid in mapping:
            raise AdapterError("CONTRACT_MISMATCH", "two scenario listings share the native instrument id %s" % nid)
        mapping[nid] = l["listing_id"]
        c = circuits.get(l["listing_id"])
        if c is None:
            no_circuit.append(l["listing_id"])
        instruments.append({
            "instrument_id": nid, "symbol": l["symbol"], "name": l["name"], "exchange": l["exchange"], "segment": l["exchange"] + "_EQ",
            "isin": l["isin"], "lot_size": l["lot_size"], "tick_size_paise": l["tick_paise"],
            "allowed_products": sorted(PRODUCT_TO_NATIVE[p] for p in policy["risk"]["allowed_products"] if p in PRODUCT_TO_NATIVE),
            # Circuit bands are required native integers. A listing without scenario circuit limits gets [0, 0]: every limit price fails circuit_bounds.
            "lower_circuit_paise": c["lower_paise"] if c else 0, "upper_circuit_paise": c["upper_paise"] if c else 0,
            "tokens": {t["broker"]: t["token"] for t in l["broker_tokens"]}})
    first = {}
    for ev in sc.jsonl("quotes.jsonl"):
        if ev["event_type"] == "quote.observed" and ev["occurred_at"] == start:
            first.setdefault((ev["source"]["broker"], ev["payload"]["listing_id"]), ev)
    quotes, quote_events = [], {}
    for l in listings:
        ev = next((first[(b, l["listing_id"])] for b in QUOTE_BROKER_ORDER if (b, l["listing_id"]) in first), None)
        if ev is None:
            continue
        p = ev["payload"]
        quotes.append({"quote_id": ev["event_id"], "instrument_id": _native_id(l["listing_id"]), "exchange": l["exchange"], "symbol": l["symbol"],
                       "as_of": ev["occurred_at"], "ingested_at": ev["received_at"],
                       "provenance": {"source": "scenario:%s:%s" % (sid, ev["source"]["broker"]), "feed_mode": "fixture", "sequence": 0},
                       "last_traded_price_paise": p["last_paise"], "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"],
                       "prev_close_paise": None, "volume": None})
        quote_events[l["listing_id"]] = {"event_id": ev["event_id"], "broker": ev["source"]["broker"]}
    revoked = {g["account_ref"] for g in acc["grants"] if g.get("revoked_at")}
    chosen = [a for a in acc["accounts"] if a["workspace_id"] == "ws_demo" and a["account_ref"] not in revoked]
    accounts, portfolios, watchlists, unknown_cost = [], [], [], {}
    for a in chosen:
        ref = a["account_ref"]
        accounts.append({"account_id": ref, "broker": a["broker"], "display_name": a["alias"], "client_code_masked": a["alias"],
                         "segments": ["NSE_EQ", "BSE_EQ"], "allowed_modes": ["fixture", "paper"], "sandbox_supported": False,
                         "live_write_allowed": False, "capability_as_of": sc.manifest["market_date"]})
        holdings = []
        for h in a["holdings"]:
            nid = _native_id(h["listing_id"])
            if h["avg_cost_paise"] is None:
                unknown_cost.setdefault(ref, []).append(h["listing_id"])
            # quantity carries the free (unpledged) quantity: it is what the terminal's CNC sell check reads.
            # average_price_paise is a required native integer; 0 stands for "unknown" and the adapter reports it as null.
            holdings.append({"instrument_id": nid, "symbol": nid.split(":")[2], "exchange": nid.split(":")[0], "quantity": h["free_quantity"],
                             "t1_quantity": 0, "average_price_paise": h["avg_cost_paise"] if h["avg_cost_paise"] is not None else 0,
                             "account_id": ref})
        portfolios.append({"portfolio_id": "pf-" + ref, "account_id": ref, "broker": a["broker"], "as_of": start, "ingested_at": start,
                           "provenance": {"source": "scenario:%s:accounts" % sid, "feed_mode": "fixture", "sequence": 0}, "currency": "INR",
                           "available_margin_paise": a["opening_cash_paise"], "used_margin_paise": None,
                           "cash_balance_paise": a["opening_cash_paise"], "holdings": holdings, "positions": []})
        watchlists.append({"watchlist_id": "wl-" + ref, "account_id": ref, "name": "Scenario listings", "as_of": start,
                           "instrument_ids": [_native_id(l["listing_id"]) for l in listings]})
    docs = {
        "accounts.json": {"schema_version": SCHEMA, "source": "scenario:" + sid, "accounts": accounts},
        "instruments.json": {"schema_version": SCHEMA, "source": "scenario:" + sid, "max_order_quantity": policy["risk"]["max_order_quantity"],
                             "instruments": instruments},
        "watchlists.json": {"schema_version": SCHEMA, "source": "scenario:" + sid, "watchlists": watchlists},
        "quotes.json": {"schema_version": SCHEMA, "source": "scenario:" + sid, "quotes": quotes},
        "portfolios.json": {"schema_version": SCHEMA, "source": "scenario:" + sid, "portfolios": portfolios},
        "holidays.json": {"schema_version": SCHEMA, "exchange": "NSE_BSE_EQ", "timezone": cal["timezone"], "holidays": cal["synthetic_holidays"]},
    }
    meta = {"scenario_manifest_hash": sc.manifest_hash, "clock_start": start, "instrument_id_to_listing": mapping,
            "accounts": [{"account_ref": a["account_ref"], "native_account_id": a["account_ref"], "broker": a["broker"]} for a in chosen],
            "accounts_not_projected": sorted(a["account_ref"] for a in acc["accounts"] if a not in chosen),
            "quote_events": quote_events, "cost_basis_unknown": unknown_cost, "listings_without_circuit_limits": sorted(no_circuit),
            "max_order_quantity": policy["risk"]["max_order_quantity"]}
    return {k: (json.dumps(v, indent=1, sort_keys=True) + "\n").encode("utf-8") for k, v in docs.items()}, meta


def _formatter_asset(js: str, source_sha: str) -> bytes:
    """The INR formatter exactly as written in terminal.js (JSDoc + function), plus an ES export line added by the adapter."""
    start = js.rfind("/**", 0, js.index("function formatINRPaise("))
    end = js.index("\n}\n", js.index("function formatINRPaise(")) + 3
    excerpt = js[start:end]
    if "function formatINRPaise(paise)" not in excerpt:
        raise AdapterError("CONTRACT_MISMATCH", "formatINRPaise not found in %s" % FORMATTER_SOURCE)
    header = ("// Extracted verbatim from trading-terminal %s (sha256 %s).\n"
              "// Only this header and the final export line were added by the flagship adapter.\n" % (FORMATTER_SOURCE, source_sha))
    return (header + excerpt + "\nexport { formatINRPaise };\n").encode("utf-8")


def build(_req: dict) -> dict:
    sc = lib.Scenario()
    src = lib.copy_source(NAME, _src())
    docs, meta = _fixture_docs(sc)
    fx = src / "fixtures" / "v1"
    present = sorted(p.name for p in fx.glob("*.json"))
    if present != sorted(GENERATED + ("fee_schedule.json",)):
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native fixture set %s" % present)
    for fname, data in docs.items():
        (fx / fname).write_bytes(data)
    lib.go_build(src, "./cmd/terminal", _bin(), flags=["-trimpath"])
    ad = _assets_dir()
    if ad.exists():
        shutil.rmtree(ad)
    ad.mkdir(parents=True)
    assets = []
    for name, rel in ASSETS:
        shutil.copyfile(src / rel, ad / name)
        assets.append({"name": name, "source": rel, "source_sha256": lib.file_sha256(src / rel), "sha256": lib.file_sha256(ad / name)})
    js_sha = lib.file_sha256(src / FORMATTER_SOURCE)
    (ad / "format-inr-paise.js").write_bytes(_formatter_asset((src / FORMATTER_SOURCE).read_text("utf-8"), js_sha))
    assets.append({"name": "format-inr-paise.js", "source": FORMATTER_SOURCE + " (formatINRPaise excerpt)", "source_sha256": js_sha,
                   "sha256": lib.file_sha256(ad / "format-inr-paise.js")})
    manifest = dict(meta, binary_sha256=lib.file_sha256(_bin()),
                    fixture_files={f: hashlib.sha256(d).hexdigest() for f, d in docs.items()},
                    native_fee_schedule_sha256=lib.file_sha256(fx / "fee_schedule.json"), assets=assets)
    (lib.build_dir(NAME) / "build-manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return {"binary": str(_bin()), "sha256": manifest["binary_sha256"], "fixture_files": manifest["fixture_files"],
            "assets": [a["name"] for a in assets]}


def _manifest() -> dict:
    f = lib.build_dir(NAME) / "build-manifest.json"
    if not f.exists() or not _bin().exists():
        raise AdapterError("NOT_BUILT", "trading-terminal is not built (run the `build` op)")
    return json.loads(f.read_text("utf-8"))


def project(_req: dict) -> dict:
    """Fixtures are compiled in, so the projection happened in `build`. Verify the binary matches the current scenario."""
    man = _manifest()
    docs, meta = _fixture_docs(lib.Scenario())
    want = {f: hashlib.sha256(d).hexdigest() for f, d in docs.items()}
    on_disk = {f: lib.file_sha256(_src() / "fixtures" / "v1" / f) for f in docs}
    if want != man["fixture_files"] or want != on_disk or lib.file_sha256(_bin()) != man["binary_sha256"]:
        raise AdapterError("NOT_BUILT", "the compiled-in fixtures do not match the current scenario (run the `build` op again)",
                           {"expected": want, "built": man["fixture_files"], "source_copy": on_disk})
    projection = dict(meta, input_files={"fixtures/v1/" + f: h for f, h in want.items()}, binary_sha256=man["binary_sha256"],
                      native_fee_schedule_sha256=man["native_fee_schedule_sha256"], port=lib.port(NAME))
    (lib.run_dir(NAME) / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- daemon

def _session() -> dict:
    """Generated session token and seal key for this run (never the component's public dev defaults). Kept 0600 in the run dir."""
    f = lib.run_dir(NAME) / "session.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    s = {"auth_token": _secrets.token_hex(24), "hmac_secret": _secrets.token_hex(24)}
    fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(s))
    return s


def start(req: dict) -> dict:
    """Start the terminal with its clock fixed at the scenario clock start (or {fixed_now} for a deliberate other instant)."""
    proj = _projection()
    fixed = req.get("fixed_now") or proj["clock_start"]
    lib.parse_utc(fixed)
    running = lib.daemon_info(NAME)
    if running and running.get("fixed_now") != fixed:
        raise AdapterError("CONFLICT", "terminal is already running with its clock fixed at %s; stop it first" % running.get("fixed_now"))
    s = _session()
    port = lib.port(NAME)
    env = lib.clean_env({"TERMINAL_ADDR": "127.0.0.1:%d" % port, "TERMINAL_AUTH_TOKEN": s["auth_token"], "TERMINAL_HMAC_SECRET": s["hmac_secret"],
                         "TERMINAL_STORE_DRIVER": "memory", "TERMINAL_FIXED_NOW": fixed, "TERMINAL_RATE_LIMIT_PER_MIN": "1000000",
                         "TERMINAL_ALLOWED_ORIGINS": "http://127.0.0.1:%d" % port, "UPSTOX_SANDBOX_ENABLED": "false"})
    info = lib.start_daemon(NAME, [_bin(), "serve"], env=env, health_url="http://127.0.0.1:%d/healthz" % port, cwd=lib.run_dir(NAME),
                            extra={"port": port, "fixed_now": fixed})
    return {"pid": info["pid"], "port": port, "fixed_now": info["fixed_now"], "started_at": info["started_at"]}


def stop(_req: dict) -> dict:
    return {"was_running": lib.stop_daemon(NAME)}


def _call(method: str, path: str, body=None, auth: bool = True) -> tuple:
    info = lib.daemon_info(NAME)
    if not info:
        raise AdapterError("UNAVAILABLE", "trading-terminal is not running (run the `start` op)")
    headers = {"Authorization": "Bearer " + _session()["auth_token"]} if auth else {}
    return lib.http_json(method, "http://127.0.0.1:%d%s" % (info["port"], path), body, headers)


def _ok(status: int, body) -> dict:
    if not isinstance(body, dict) or body.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r on HTTP %d (adapter is written for %s)"
                           % (body.get("schema_version") if isinstance(body, dict) else None, status, SCHEMA))
    if status != 200 or "error" in body:
        err = body.get("error") or {}
        code = err.get("code")
        raise AdapterError(NATIVE_CODES.get(code, "UNAVAILABLE" if status >= 500 else "NATIVE_ERROR"), err.get("message") or "terminal refused the request",
                           {"native_code": code, "native_status": status, "field": err.get("field")})
    return body


def _listing(proj: dict, native_id: str) -> str:
    if native_id not in proj["instrument_id_to_listing"]:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument id %s is not part of the projected scenario" % native_id)
    return proj["instrument_id_to_listing"][native_id]


def _account_path(req: dict, leaf: str) -> str:
    ref = req.get("account_ref")
    if not isinstance(ref, str) or not ref:
        raise AdapterError("INVALID_INPUT", "account_ref is required")
    return "/api/v1/accounts/%s/%s" % (urllib.parse.quote(ref, safe=""), leaf)


def _skew_ms(as_of: str, evaluated_at: str) -> int:
    return (lib.parse_utc(as_of) - lib.parse_utc(evaluated_at)) // _dt.timedelta(milliseconds=1)


# ----------------------------------------------------------------------------- ops

def preview(req: dict) -> dict:
    """The terminal's own pre-trade evaluation of a LIMIT ticket. Creates a preview record only; nothing is approved or submitted."""
    as_of, t = req.get("as_of"), req.get("ticket")
    lib.parse_utc(as_of)
    if not isinstance(t, dict):
        raise AdapterError("INVALID_INPUT", "ticket (object) is required")
    for k in ("account_ref", "listing_id", "side", "quantity", "limit_paise", "product"):
        if k not in t:
            raise AdapterError("INVALID_INPUT", "ticket.%s is required" % k)
    if not isinstance(t["account_ref"], str) or not isinstance(t["side"], str):
        raise AdapterError("INVALID_INPUT", "ticket.account_ref and ticket.side must be strings")
    for k in ("quantity", "limit_paise"):
        if isinstance(t[k], bool) or not isinstance(t[k], int):
            raise AdapterError("INVALID_INPUT", "ticket.%s must be an integer" % k)
    if t["side"] != t["side"].strip().upper():
        raise AdapterError("INVALID_INPUT", "ticket.side must be upper case (BUY or SELL)")
    if t["product"] == "MARGIN":
        raise AdapterError("UNSUPPORTED", "the terminal has no MARGIN product (CNC and MIS only)")
    if t["product"] not in PRODUCT_TO_NATIVE:
        raise AdapterError("INVALID_INPUT", "ticket.product must be DELIVERY or INTRADAY")
    proj = _projection()
    native_ticket = {"account_id": t["account_ref"], "instrument_id": _native_id(t["listing_id"]), "side": t["side"], "order_type": "LIMIT",
                     "product": PRODUCT_TO_NATIVE[t["product"]], "quantity": t["quantity"], "limit_price_paise": t["limit_paise"],
                     "execution_mode": "paper"}
    p = _ok(*_call("POST", "/api/v1/orders/preview", native_ticket))
    echo = p["ticket"]
    for k, v in native_ticket.items():
        if echo.get(k) != v:
            raise AdapterError("CONTRACT_MISMATCH", "terminal previewed a different ticket (%s: sent %r, got %r)" % (k, v, echo.get(k)))
    ch = p.get("charges")
    if ch is not None:
        parts = ("brokerage_paise", "stt_paise", "exchange_txn_paise", "sebi_charges_paise", "stamp_duty_paise", "gst_paise")
        if sum(ch[k] for k in parts) != ch["total_charges_paise"]:
            raise AdapterError("CONTRACT_MISMATCH", "terminal charge lines do not add up to its total", ch)
    return {
        "eligible": p["approval_eligible"], "charges_paise": ch["total_charges_paise"] if ch else None,
        "charges": None if ch is None else {k: ch[k] for k in ("brokerage_paise", "stt_paise", "exchange_txn_paise", "sebi_charges_paise",
                                                                "stamp_duty_paise", "gst_paise")},
        "checks": [{"name": c["name"], "state": "pass" if c["passed"] else "fail", "detail": c["message"], "code": c.get("code") or None}
                   for c in p["risk_checks"]],
        "blocking": [{"code": b.get("code"), "field": b.get("field") or None, "message": b.get("message")} for b in p.get("blocking_errors") or []],
        "warnings": p.get("warnings") or [], "preview_id": p["preview_id"],
        "listing_id": _listing(proj, echo["instrument_id"]), "account_ref": p["account_id"],
        "reference_price_paise": p["reference_price_paise"], "gross_value_paise": p["gross_value_paise"],
        "net_order_value_paise": p["net_order_value_paise"], "margin_required_paise": p["margin_required_paise"],
        "available_margin_paise": p["available_margin_paise"], "post_trade_margin_paise": p["post_trade_margin_paise"],
        "quote_as_of": p["quote_as_of"] or None, "quote_freshness": p["quote_freshness"],
        "evaluated_at": p["created_at"], "as_of_skew_ms": _skew_ms(as_of, p["created_at"]),
        "native": {"ticket_hash": p["ticket_hash"], "ticket_id": echo["ticket_id"], "broker": echo["broker"], "product": echo["product"],
                   "execution_mode": echo["execution_mode"], "fee_schedule_version": ch["fee_schedule_version"] if ch else None,
                   "expires_at": p["expires_at"], "provenance_source": p["provenance"]["source"]},
    }


def quotes(req: dict) -> dict:
    proj = _projection()
    body = _ok(*_call("GET", _account_path(req, "quotes")))
    out = [{"listing_id": _listing(proj, q["instrument_id"]), "quote_id": q["quote_id"], "as_of": q["as_of"] or None,
            "received_at": q["ingested_at"] or None, "bid_paise": q["bid_paise"], "ask_paise": q["ask_paise"],
            "last_paise": q["last_traded_price_paise"], "freshness": q["freshness"], "age_ms": q["age_ms"],
            "stale_reason": q.get("stale_reason") or None, "price_dependent_actions_enabled": q["price_dependent_actions_enabled"],
            "source": q["provenance"]["source"]} for q in body["quotes"]]
    s = body["session"]
    return {"account_ref": body["account_id"], "quotes": out,
            "session": {"state": s["state"], "accepts_orders": s["accepts_orders"], "evaluated_at": s["evaluated_at"], "reason": s["reason"]}}


def portfolio(req: dict) -> dict:
    proj = _projection()
    body = _ok(*_call("GET", _account_path(req, "portfolio")))
    unknown = set(proj["cost_basis_unknown"].get(body["account_id"], []))
    holdings = []
    for h in body["holdings"]:
        lid = _listing(proj, h["instrument_id"])
        known = lid not in unknown
        holdings.append({"listing_id": lid, "free_quantity": h["quantity"], "t1_quantity": h["t1_quantity"],
                         "avg_cost_paise": h["average_price_paise"] if known else None, "cost_basis_available": known,
                         "last_paise": h["last_price_paise"], "market_value_paise": h["market_value_paise"],
                         "unrealized_pnl_paise": h["unrealized_pnl_paise"] if known else None, "quote_freshness": h["quote_freshness"]})
    positions = [{"listing_id": _listing(proj, p["instrument_id"]), "product": PRODUCT_FROM_NATIVE.get(p["product"]), "native_product": p["product"],
                  "net_quantity": p["net_quantity"], "avg_price_paise": p["average_price_paise"], "last_paise": p["last_price_paise"],
                  "unrealized_pnl_paise": p["unrealized_pnl_paise"]} for p in body["positions"]]
    all_known = all(h["cost_basis_available"] for h in holdings)
    return {"account_ref": body["account_id"], "broker": body["broker"], "as_of": body["as_of"],
            "cash": {"available_margin_paise": body["available_margin_paise"], "cash_balance_paise": body["cash_balance_paise"],
                     "used_margin_paise": body["used_margin_paise"]},
            "holdings": holdings, "positions": positions,
            "total_holdings_value_paise": body["total_holdings_value_paise"],
            # the native total would count an unknown cost basis as zero cost, so it is withheld when any basis is unknown
            "total_unrealized_pnl_paise": body["total_unrealized_pnl_paise"] if all_known else None,
            "warnings": (body.get("warnings") or []) + ([] if all_known else ["cost basis unknown for one or more holdings; unrealized P&L left unknown"])}


def blotter(req: dict) -> dict:
    """The terminal's order blotter for the account. It stays empty: this adapter has no approve or submit op."""
    body = _ok(*_call("GET", _account_path(req, "blotter")))
    audit = _ok(*_call("GET", _account_path(req, "audit")))
    return {"account_ref": body["account_id"], "orders": body["orders"] or [], "audit_actions": sorted({e["action"] for e in audit["events"] or []})}


def assets(_req: dict) -> dict:
    man = _manifest()
    files = []
    for a in man["assets"]:
        path = _assets_dir() / a["name"]
        if not path.exists() or lib.file_sha256(path) != a["sha256"]:
            raise AdapterError("NOT_BUILT", "asset %s is missing or was modified after the build (run the `build` op)" % a["name"])
        files.append({"name": a["name"], "path": str(path), "sha256": a["sha256"], "source": a["source"], "source_sha256": a["source_sha256"]})
    return {"files": files}


def health(_req: dict) -> dict:
    status, body = _call("GET", "/healthz", auth=False)
    if not isinstance(body, dict) or body.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected /healthz document (HTTP %d)" % status)
    ok = status == 200 and body.get("status") == "ok" and body.get("live_writes") is False and body.get("trading_mode") in ("fixture", "paper")
    s = body.get("session") or {}
    return {"status": "ok" if ok else "degraded",
            "native": {"status": body.get("status"), "trading_mode": body.get("trading_mode"), "store_driver": body.get("store_driver"),
                       "live_writes": body.get("live_writes"), "checked_at": body.get("checked_at"),
                       "session_state": s.get("state"), "accepts_orders": s.get("accepts_orders"), "fixed_now": lib.daemon_info(NAME).get("fixed_now")}}


def capabilities(_req: dict) -> dict:
    body = _ok(*_call("GET", "/api/v1/accounts"))
    return {"reads": ["preview", "quotes", "portfolio", "blotter", "assets", "health"], "writes": [],
            "products": sorted(PRODUCT_TO_NATIVE), "order_types": ["LIMIT"],
            "native": {"trading_mode": body["trading_mode"],
                       "accounts": [{"account_ref": a["account_id"], "broker": a["broker"], "allowed_modes": a["allowed_modes"],
                                     "live_write_allowed": a["live_write_allowed"]} for a in body["accounts"]]}}


def selftest(_req: dict) -> dict:
    proj = _projection()
    r = preview({"as_of": proj["clock_start"], "ticket": {"account_ref": proj["accounts"][0]["account_ref"], "listing_id": "fixture:NSE:CASH:EQ:FIXCO",
                                                           "side": "BUY", "quantity": 10, "limit_paise": 12345, "product": "DELIVERY"}})
    return {"eligible": r["eligible"], "charges_paise": r["charges_paise"], "checks": len(r["checks"])}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "health": health, "capabilities": capabilities,
                    "preview": preview, "quotes": quotes, "portfolio": portfolio, "blotter": blotter, "assets": assets, "selftest": selftest},
             NATIVE, "adapter.trading-terminal/v1")

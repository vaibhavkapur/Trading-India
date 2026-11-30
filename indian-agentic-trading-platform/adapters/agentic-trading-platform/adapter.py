#!/usr/bin/env python3
"""Adapter: agentic-trading-platform (#9) — deterministic planner (Python) and human-approval gate (Go).

Two independent parts:

* `plan` runs the component's rule-based planner and orchestrator as a library in a driver subprocess
  (planner_driver.py, isolated Python 3.12 venv, in-memory ports, no gate, no network, no LLM).
* `gate_propose` / `gate_approve` talk to private `policy-gate` daemons, one per paper-execution account
  (a gate process serves exactly one account and one owner). The native `/v1/executions` route — the only
  path that writes an order to the gate's built-in paper venue — is never called and has no op.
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
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "agentic-trading-platform"
NATIVE = ["atp-india schema_version 1.0", "atp-india.terms.v1", "atp-india.approval.v1", "atp-india.audit.v1", "rule-based-v1"]
SCHEMA = "1.0"
AGENT_ID = "atp-agent"
PORT_STEP = 20  # second gate listens on the registered port + 20
PLANNER_PINS = ("pydantic", "pydantic-core", "annotated-types", "typing-extensions", "typing-inspection")
LISTING_RE = re.compile(r"^[a-z][a-z0-9_]*:(NSE|BSE):(CASH|FO):([A-Z0-9]{1,6}):([A-Z0-9][A-Z0-9._-]{0,63})$")
PRODUCT_TO_NATIVE = {"DELIVERY": "CNC", "INTRADAY": "MIS"}
PRODUCT_FROM_NATIVE = {v: k for k, v in PRODUCT_TO_NATIVE.items()}
GATE_CODES = {
    "INVALID_REQUEST": "INVALID_INPUT", "INVALID_FIELD": "INVALID_INPUT", "PAYLOAD_TOO_LARGE": "INVALID_INPUT",
    "EVENT_TYPE_NOT_ALLOWED": "INVALID_INPUT", "INVALID_FIXTURE_CHANGE": "INVALID_INPUT",
    "SCHEMA_VERSION_UNSUPPORTED": "CONTRACT_MISMATCH", "EVIDENCE_DIGEST_MISMATCH": "CONTRACT_MISMATCH",
    "NOTIONAL_MISMATCH": "CONTRACT_MISMATCH", "MODE_NOT_IMPLEMENTED": "UNSUPPORTED", "NOT_FOUND": "NOT_FOUND",
    "UNAUTHENTICATED": "DENIED", "SCOPE_DENIED": "DENIED", "AGENT_MISMATCH": "DENIED", "ACCOUNT_MISMATCH": "DENIED",
    "APPROVER_MISMATCH": "DENIED", "POLICY_NOT_PASSED": "DENIED", "POLICY_DENIED": "DENIED",
    "TERMS_HASH_MISMATCH": "CONFLICT", "PROPOSAL_EXISTS": "CONFLICT", "PROPOSAL_SUPERSEDED": "CONFLICT",
    "PROPOSAL_ALREADY_SUBMITTED": "CONFLICT", "ALREADY_DECIDED": "CONFLICT", "PROPOSAL_EXPIRED": "STALE",
    "AUDIT_UNAVAILABLE": "UNAVAILABLE", "AUDIT_CHAIN_BROKEN": "UNAVAILABLE", "STATE_PERSIST_FAILED": "UNAVAILABLE",
    "SOURCE_UNAVAILABLE": "UNAVAILABLE",
}


# ----------------------------------------------------------------------------- paths

def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _gate_bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "policy-gate"


def _venv_python() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _rd() -> pathlib.Path:
    return lib.run_dir(NAME)


def _daemon_name(account_ref: str) -> str:
    return "%s/gate-%s" % (NAME, account_ref)


def _projection() -> dict:
    f = _rd() / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _secrets_file() -> dict:
    """Per-run gate credentials (never the component's public dev placeholders). Kept 0600 in the run dir."""
    f = _rd() / "secrets.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    s = {k: _secrets.token_hex(24) for k in ("agent_token", "approver_token", "admin_token", "approval_secret")}
    fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(s))
    return s


# ----------------------------------------------------------------------------- build

def _lock_pins(lock_text: str) -> list:
    """Exact versions of the planner's library dependency closure, read from the component's uv.lock."""
    versions = dict(re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"', lock_text))
    missing = [p for p in PLANNER_PINS if p not in versions]
    if missing:
        raise AdapterError("CONTRACT_MISMATCH", "uv.lock does not pin %s" % ", ".join(missing))
    return ["%s==%s" % (p, versions[p]) for p in PLANNER_PINS]


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src(), extra_ignore=("web",))
    lib.go_build(src / "gate", "./cmd/policy-gate", _gate_bin(), flags=["-trimpath"])
    pins = _lock_pins((src / "uv.lock").read_text("utf-8"))
    py = lib.make_venv(NAME, (3, 12), pins, pip_args=["--no-deps"])
    return {"gate_binary": str(_gate_bin()), "gate_sha256": lib.file_sha256(_gate_bin()), "planner_python": str(py),
            "planner_requirements": pins,
            "note": "fastapi/httpx/uvicorn from the lock are not installed: the planner is used as a library, its HTTP API is never started"}


# ----------------------------------------------------------------------------- project

def _native_key(listing: dict) -> str:
    return "%s:%s" % (listing["exchange"], listing["symbol"])


def _gate_accounts(sc: "lib.Scenario") -> list:
    acc = sc.json("accounts.json")
    owners = {g["account_ref"]: g["owner_id"] for g in acc["grants"]}
    return [dict(a, owner_id=owners[a["account_ref"]]) for a in acc["accounts"]
            if a["paper_execution"] and a["workspace_id"] == "ws_demo"]


def _policy_disagreements(native: dict, flagship: dict) -> list:
    lim, fr, comp, risk, rate = native["limits"], native["freshness"], native["compliance"], flagship["risk"], flagship["rate_limits"]
    d = lambda check, nat, flg, effect: {"native_check": check, "native": nat, "flagship": flg, "effect": effect}  # noqa: E731
    return [
        d("MAX_ORDER_QUANTITY", str(lim["max_order_quantity"]), str(risk["max_order_quantity"]), "gate is looser: quantities the flagship rejects pass the gate"),
        d("MAX_ORDER_NOTIONAL", str(lim["max_order_notional_paise"]), str(risk["max_order_notional_paise"]), "gate is looser"),
        d("MAX_DAILY_NOTIONAL", str(lim["max_daily_notional_paise"]), str(risk["max_daily_turnover_paise"]),
          "gate is looser, and it only counts orders executed on its own venue (always 0 here because /v1/executions is never called)"),
        d("MAX_POSITION_NOTIONAL", str(lim["max_position_notional_paise"]),
          "max_single_name_concentration_bps=%d, max_account_gross_exposure_paise=%d" % (risk["max_single_name_concentration_bps"], risk["max_account_gross_exposure_paise"]),
          "different model: absolute per-ISIN notional (holdings at LTP + order) instead of concentration and gross exposure"),
        d("LIMIT_NEAR_MARKET", "%d bps from the gate's LTP" % lim["max_limit_deviation_bps"], "limit_price_band_bps=%d" % risk["limit_price_band_bps"],
          "gate is STRICTER: a limit between the two bands passes the flagship and is denied by the gate"),
        d("REFERENCE_PRICE_DRIFT", "%d bps" % lim["max_reference_drift_bps"], "none", "no flagship equivalent; vacuous here because gate prices are static"),
        d("PROPOSAL_TTL_WITHIN_LIMIT", "%d s" % fr["max_proposal_ttl_seconds"], "proposal_ttl_seconds=%d" % risk["proposal_ttl_seconds"], "gate is looser"),
        d("approval expiry", "min(now + %d s, proposal expiry)" % fr["approval_ttl_seconds"], "none", "gate-defined approval lifetime"),
        d("QUOTE_FRESH", "%d ms" % fr["max_quote_age_ms"], "max_quote_age_ms=%d" % risk["max_quote_age_ms"],
          "same threshold but vacuous: the gate re-stamps its fixture quotes at (clock - quote_age_ms) on every read"),
        d("ORDER_RATE_PER_SECOND / ORDER_RATE_PER_MINUTE", "fewer than %d /s, %d /min" % (comp["max_orders_per_second"], comp["max_orders_per_minute"]),
          "%d /s, %d /min" % (rate["orders_per_second_per_account"], rate["orders_per_minute_per_account"]),
          "gate is stricter on paper but counts only orders executed on its own venue, so the check never trips through this adapter"),
        d("PRODUCT_PERMITTED", ",".join(native["allowed_products"]), ",".join(risk["allowed_products"]), "gate also permits MIS (intraday); the adapter only ever sends CNC"),
        d("CHARGES_WITHIN_LIMIT", "%d bps of notional, synthetic-equity-cm schedule" % lim["max_charges_bps"], "fee_ceiling_buffer_bps=%d over the per-broker schedule" % risk["fee_ceiling_buffer_bps"],
          "different fee model: one synthetic schedule for all brokers, no DP charges, every component rounded half-up to a paisa"),
        d("MARKET_SESSION_OPEN", "%s-%s %s, holidays %s" % (native["session"]["open"], native["session"]["close"], native["session"]["timezone"], native["session"]["holidays"]),
          "calendar.json", "gate uses its own session window and holiday list, not the scenario calendar"),
        d("NO_DUPLICATE_PROPOSAL", "window %d s" % native["duplicate_window_seconds"], "none",
          "native only: an identical live proposal (same owner, instrument, side, product, quantity, price) inside the window is denied"),
        d("(none)", "none", "max_open_orders_per_account=%d" % risk["max_open_orders_per_account"], "flagship only: the gate has no open-order cap"),
        d("SUFFICIENT_HOLDINGS", "allow_short_sell=%s, holdings by ISIN across exchanges" % str(native["allow_short_sell"]).lower(), "short_selling=%s" % str(risk["short_selling"]).lower(),
          "same intent; the gate pools NSE and BSE holdings of one ISIN and sees the projected free (unpledged) quantity"),
    ]


def project(_req: dict) -> dict:
    """Write one GATE_FIXTURES_DIR per paper-execution account, plus the id mapping."""
    sc = lib.Scenario()
    inst = sc.json("instruments.json")
    rd = _rd()
    tradable = {s["symbol"]: bool(s["execution_catalog"]) for s in inst["securities"]}
    ref_price = {s["symbol"]: s["reference_price_paise"] for s in inst["securities"]}
    circuits = {c["listing_id"]: c for c in inst.get("circuit_limits", [])}
    listings = sc.listings()
    mapping = {_native_key(l): l["listing_id"] for l in listings}
    if len(mapping) != len(listings):
        raise AdapterError("CONTRACT_MISMATCH", "two scenario listings share one native EXCHANGE:SYMBOL key")
    instruments = [{"instrument_key": _native_key(l), "exchange": l["exchange"], "segment": "CM", "symbol": l["symbol"], "series": l["series"],
                    "isin": l["isin"], "name": l["name"], "lot_size": l["lot_size"], "tick_size_paise": l["tick_paise"],
                    "tradable": tradable.get(l["symbol"], False)} for l in listings]
    start = sc.clock_start
    first = {}
    for ev in sc.jsonl("quotes.jsonl"):
        if ev["event_type"] == "quote.observed" and ev["occurred_at"] == start:
            first.setdefault((ev["source"]["broker"], ev["payload"]["listing_id"]), ev)
    accounts, files, quote_events, no_quote = [], {}, {}, []
    base_port = lib.port(NAME)
    for i, acct in enumerate(_gate_accounts(sc)):
        ref = acct["account_ref"]
        d = rd / "fixtures" / ref
        d.mkdir(parents=True, exist_ok=True)
        quotes = []
        for l in listings:
            ev, c = first.get((acct["broker"], l["listing_id"])), circuits.get(l["listing_id"])
            p = ev["payload"] if ev else None
            if not p or not c or p["bid_paise"] is None or p["ask_paise"] is None or p["last_paise"] is None:
                if l["listing_id"] not in no_quote:
                    no_quote.append(l["listing_id"])
                continue
            quotes.append({"instrument_key": _native_key(l), "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"], "ltp_paise": p["last_paise"],
                           "prev_close_paise": ref_price[l["symbol"]], "lower_circuit_paise": c["lower_paise"], "upper_circuit_paise": c["upper_paise"]})
            quote_events.setdefault(ref, {})[l["listing_id"]] = ev["event_id"]
        held, unknown_cost = {}, []
        for h in acct["holdings"]:
            row = held.setdefault(h["isin"], {"isin": h["isin"], "quantity": 0, "cost": 0, "known": True})
            row["quantity"] += h["free_quantity"]
            if h["avg_cost_paise"] is None:
                row["known"] = False
            else:
                row["cost"] += h["free_quantity"] * h["avg_cost_paise"]
        holdings = []
        for isin in sorted(held):
            row = held[isin]
            known = row["known"] and row["quantity"] > 0
            if not known:
                unknown_cost.append(isin)
            # avg_price_paise is a required native integer; 0 stands for "unknown" and is never read back by the adapter.
            holdings.append({"isin": isin, "quantity": row["quantity"], "avg_price_paise": (row["cost"] // row["quantity"]) if known else 0})
        docs = {
            "instruments.json": {"schema_version": SCHEMA, "synthetic": True, "instruments": instruments},
            "quotes.json": {"schema_version": SCHEMA, "synthetic": True, "source": "scenario:%s:%s" % (sc.manifest["scenario_id"], acct["broker"]),
                            "quote_age_ms": 0, "receive_lag_ms": 0, "quotes": quotes},
            "portfolio.json": {"schema_version": SCHEMA, "synthetic": True, "source": "scenario:%s:accounts" % sc.manifest["scenario_id"],
                               "account_id": ref, "principal_id": acct["owner_id"], "cash_paise": acct["opening_cash_paise"], "holdings": holdings},
        }
        for fname, doc in docs.items():
            (d / fname).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
            files[str((d / fname).relative_to(rd))] = lib.file_sha256(d / fname)
        accounts.append({"account_ref": ref, "native_account_id": ref, "owner_principal_id": acct["owner_id"], "broker": acct["broker"],
                         "port": base_port + i * PORT_STEP, "fixtures_dir": str(d.relative_to(rd)), "cost_basis_unknown_isins": unknown_cost})
    native_policy = json.loads((_src() / "config" / "policy.v1.json").read_text("utf-8")) if (_src() / "config" / "policy.v1.json").exists() else None
    if native_policy is None:
        raise AdapterError("NOT_BUILT", "component source copy missing (run the `build` op)")
    projection = {
        "scenario_manifest_hash": sc.manifest_hash, "clock_start": start, "accounts": accounts,
        "instrument_key_to_listing": mapping, "quote_event_ids": quote_events, "listings_without_native_quote": sorted(no_quote),
        "input_files": files,
        "native_policy": {"file": "config/policy.v1.json", "sha256": lib.file_sha256(_src() / "config" / "policy.v1.json"),
                          "policy_id": native_policy["policy_id"], "version": native_policy["version"]},
        "native_fees": {"file": "config/fees.synthetic.v1.json", "sha256": lib.file_sha256(_src() / "config" / "fees.synthetic.v1.json")},
        "policy_disagreements": _policy_disagreements(native_policy, sc.json("policy.json")),
    }
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


# ----------------------------------------------------------------------------- gate daemons

def _account(proj: dict, account_ref) -> dict:
    for a in proj["accounts"]:
        if a["account_ref"] == account_ref:
            return a
    raise AdapterError("NOT_FOUND", "no approval gate serves account %r (gates exist for: %s)"
                       % (account_ref, ", ".join(a["account_ref"] for a in proj["accounts"])))


def start(req: dict) -> dict:
    """Start one frozen-clock gate per paper-execution account. {reset: true} wipes the gates' private state first."""
    proj = _projection()
    sec = _secrets_file()
    if not _gate_bin().exists():
        raise AdapterError("NOT_BUILT", "policy-gate is not built (run the `build` op)")
    out = []
    for a in proj["accounts"]:
        name = _daemon_name(a["account_ref"])
        data_dir = lib.run_dir(name) / "data"
        if req.get("reset"):
            if lib.daemon_info(name):
                raise AdapterError("CONFLICT", "stop the gates before start {reset: true}")
            if data_dir.exists():
                shutil.rmtree(data_dir)
        env = lib.clean_env({
            "GATE_ADDR": "127.0.0.1:%d" % a["port"], "GATE_DATA_DIR": str(data_dir), "GATE_FIXTURES_DIR": str(_rd() / a["fixtures_dir"]),
            "GATE_POLICY_FILE": str(_src() / "config" / "policy.v1.json"), "GATE_FEES_FILE": str(_src() / "config" / "fees.synthetic.v1.json"),
            "GATE_AGENT_ID": AGENT_ID, "GATE_AGENT_TOKEN": sec["agent_token"], "GATE_APPROVER_TOKEN": sec["approver_token"],
            "GATE_ADMIN_TOKEN": sec["admin_token"], "GATE_APPROVAL_SECRET": sec["approval_secret"],
            "FIXTURE_NOW": proj["clock_start"], "FIXTURE_CLOCK": "frozen"})
        env["TRADING_MODE"] = "fixture"  # the gate implements fixture mode only; it has no other mode to enable
        info = lib.start_daemon(name, [_gate_bin()], env=env, health_url="http://127.0.0.1:%d/healthz" % a["port"], cwd=_rd(),
                                extra={"port": a["port"], "account_ref": a["account_ref"]})
        out.append({"account_ref": a["account_ref"], "port": a["port"], "pid": info["pid"], "started_at": info["started_at"]})
    return {"gates": out, "fixture_clock": "frozen", "fixture_now": proj["clock_start"]}


def stop(_req: dict) -> dict:
    proj = _projection()
    return {"stopped": [{"account_ref": a["account_ref"], "was_running": lib.stop_daemon(_daemon_name(a["account_ref"]))} for a in proj["accounts"]]}


def _call(acct: dict, method: str, path: str, role: str = "", body=None) -> tuple:
    if not lib.daemon_info(_daemon_name(acct["account_ref"])):
        raise AdapterError("UNAVAILABLE", "the gate for %s is not running (run the `start` op)" % acct["account_ref"])
    headers = {"Authorization": "Bearer " + _secrets_file()[role + "_token"]} if role else {}
    raw = None if body is None else json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return lib.http_json(method, "http://127.0.0.1:%d%s" % (acct["port"], path), raw, headers)


def _native_error(status: int, body, default: str = "NATIVE_ERROR") -> AdapterError:
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return AdapterError(default, "gate answered HTTP %d without an error envelope" % status, {"native_status": status, "body": str(body)[:500]})
    code = err.get("code")
    mapped = GATE_CODES.get(code, "UNAVAILABLE" if status >= 500 else default)
    if code == "TERMS_HASH_MISMATCH" and status == 422:
        mapped = "CONTRACT_MISMATCH"  # the adapter built a proposal whose hash the gate does not reproduce
    return AdapterError(mapped, err.get("message") or "gate refused the request",
                        {"native_code": code, "native_status": status, "details": err.get("details")})


def _ok(status: int, body, schema_at=None):
    if status != 200:
        raise _native_error(status, body)
    probe = body if schema_at is None else schema_at(body)
    if not isinstance(probe, dict) or probe.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for %s)"
                           % (probe.get("schema_version") if isinstance(probe, dict) else None, SCHEMA))
    return body


def _ms(ts: str) -> int:
    return (lib.parse_utc(ts) - _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)) // _dt.timedelta(milliseconds=1)


def _gate_time(acct: dict) -> dict:
    t = _ok(*_call(acct, "GET", "/v1/time"))
    if t["account_id"] != acct["native_account_id"] or t["principal_id"] != acct["owner_principal_id"]:
        raise AdapterError("CONTRACT_MISMATCH", "gate on port %d serves %s/%s, not the projected account" % (acct["port"], t["account_id"], t["principal_id"]))
    return t


def _advance_to(acct: dict, as_of: str) -> dict:
    """The frozen gate clock only moves forward, in whole seconds, through the admin route."""
    t = _gate_time(acct)
    behind = _ms(as_of) - _ms(t["now"])
    # as_of behind the gate clock is not an adapter error: the proposal is sent as it is and the gate judges it
    # (an expiry that has already passed on the gate clock is denied natively with PROPOSAL_NOT_EXPIRED).
    if behind >= 1000:
        status, body = _call(acct, "POST", "/fixture/v1/clock/advance", "admin", {"seconds": behind // 1000})
        if status != 200:
            raise _native_error(status, body)
        t = _gate_time(acct)
    return t


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _terms_canonical(p: dict) -> str:
    i = p["instrument"]
    return "\n".join([
        "atp-india.terms.v1", "proposal_id=" + p["proposal_id"], "intent_id=" + p["intent_id"], "account_id=" + p["account_id"],
        "principal_id=" + p["principal_id"], "agent_id=" + p["agent_id"], "mode=" + p["mode"], "instrument_key=" + i["instrument_key"],
        "exchange=" + i["exchange"], "segment=" + i["segment"], "symbol=" + i["symbol"], "isin=" + (i["isin"] or "none"),
        "lot_size=%d" % i["lot_size"], "tick_size_paise=%d" % i["tick_size_paise"], "side=" + p["side"], "product=" + p["product"],
        "order_type=" + p["order_type"], "validity=" + p["validity"], "quantity=%d" % p["quantity"],
        "limit_price_paise=%d" % p["limit_price_paise"], "notional_paise=%d" % p["notional_paise"],
        "reference_ltp_paise=%d" % p["reference_quote"]["ltp_paise"], "reference_quote_ts_ms=%d" % _ms(p["reference_quote"]["exchange_ts"]),
        "evidence_digest=" + p["evidence_digest"], "supersedes=" + (p["supersedes"] or "none"), "expires_at_ms=%d" % _ms(p["expires_at"])])


def _propose_result(view: dict, acct: dict, gate_now: str, canonical_hash: str, replay: bool) -> dict:
    p, dec = view["proposal"], view.get("decision") or {}
    ev = p.get("evidence") or {}
    if ev.get("canonical_terms_hash") != canonical_hash:
        raise AdapterError("CONTRACT_MISMATCH", "the gate's stored evidence does not carry the flagship canonical_terms_hash", {"stored": ev.get("canonical_terms_hash")})
    charges = dec.get("charges")
    return {
        "native_proposal_id": p["proposal_id"], "native_terms_hash": p["terms_hash"], "native_status": view["status"],
        "decision": dec.get("result"), "violations": dec.get("violations", []),
        "checks": [{"code": c["code"], "category": c["category"], "passed": c["passed"], "detail": c["detail"],
                    "observed": c.get("observed"), "limit": c.get("limit")} for c in dec.get("checks", [])],
        "expires_at": p["expires_at"], "charges_paise": charges["total_paise"] if charges else None,
        "canonical_terms_hash": canonical_hash,
        "binding": {"field": "evidence.canonical_terms_hash", "evidence_digest": p["evidence_digest"], "covered_by_native_terms_hash": True},
        "idempotent_replay": replay,
        "native": {"account_id": p["account_id"], "principal_id": p["principal_id"], "instrument_key": p["instrument"]["instrument_key"],
                   "gate_now": gate_now, "created_at": p["created_at"], "registered_at": view.get("registered_at"), "decision_id": dec.get("decision_id"),
                   "policy_id": dec.get("policy_id"), "policy_version": dec.get("policy_version"), "policy_hash": dec.get("policy_hash"),
                   "fee_schedule_hash": dec.get("fee_schedule_hash"), "quote_age_ms": dec.get("quote_age_ms"),
                   "charges": charges, "port": acct["port"]},
    }


def gate_propose(req: dict) -> dict:
    """Register the exact economic terms with the account's gate. A policy DENY is a result (native_status POLICY_DENIED), not an error."""
    as_of, terms, chash = req.get("as_of"), req.get("terms"), req.get("canonical_terms_hash")
    lib.parse_utc(as_of)
    if not isinstance(terms, dict) or not isinstance(chash, str):
        raise AdapterError("INVALID_INPUT", "terms (object) and canonical_terms_hash are required")
    for k in ("account_ref", "listing_id", "side", "quantity", "order_type", "limit_paise", "product", "tif", "expires_at"):
        if k not in terms:
            raise AdapterError("INVALID_INPUT", "terms.%s is required" % k)
    if canon.hash_value(terms) != chash:
        raise AdapterError("INVALID_INPUT", "canonical_terms_hash is not the platform.canon/v1 hash of terms", {"expected": canon.hash_value(terms)})
    if terms["order_type"] != "LIMIT" or terms["tif"] != "DAY" or terms["product"] != "DELIVERY":
        raise AdapterError("INVALID_INPUT", "OrderProposal terms are LIMIT / DAY / DELIVERY only")
    if terms["side"] not in ("BUY", "SELL") or isinstance(terms["quantity"], bool) or not isinstance(terms["quantity"], int) \
            or isinstance(terms["limit_paise"], bool) or not isinstance(terms["limit_paise"], int):
        raise AdapterError("INVALID_INPUT", "terms.side must be BUY or SELL; quantity and limit_paise must be integers")
    lib.parse_utc(terms["expires_at"])
    m = LISTING_RE.match(terms["listing_id"]) if isinstance(terms["listing_id"], str) else None
    if not m:
        raise AdapterError("INVALID_INPUT", "terms.listing_id is not a listing id")
    proj = _projection()
    acct = _account(proj, terms["account_ref"])
    proposal_id = "flg-" + chash.split(":", 1)[1]

    status, existing = _call(acct, "GET", "/v1/proposals/" + proposal_id, "agent")
    if status == 200:  # the same canonical terms were registered before: return that registration
        _ok(status, existing, lambda b: b["proposal"])
        return _propose_result(existing, acct, _gate_time(acct)["now"], chash, True)
    if status != 404:
        raise _native_error(status, existing)

    now = _advance_to(acct, as_of)
    key = next((k for k, lid in proj["instrument_key_to_listing"].items() if lid == terms["listing_id"]), None)
    instrument, quote = None, None
    if key is not None:
        rows = _ok(*_call(acct, "GET", "/sandbox/v1/instruments?" + urllib.parse.urlencode({"query": key}), "agent"))["data"]
        hit = [r for r in rows if r.get("match_type") == "EXACT_KEY"]
        if len(hit) != 1:
            raise AdapterError("CONTRACT_MISMATCH", "projected instrument %s is not in the gate's master" % key)
        instrument = {k: hit[0][k] for k in ("instrument_key", "exchange", "segment", "symbol", "series", "isin", "name", "lot_size", "tick_size_paise")}
        qs, qb = _call(acct, "GET", "/sandbox/v1/quotes/" + key, "agent")
        if qs == 200:
            quote = _ok(qs, qb)["data"]
        elif qs != 404:
            raise _native_error(qs, qb)
    synthesized = []
    if instrument is None:
        # Not in the projected scenario: describe it from the listing id alone so that the gate itself records the denial.
        instrument = {"instrument_key": "%s:%s" % (m.group(1), m.group(4)), "exchange": m.group(1), "segment": "CM", "symbol": m.group(4),
                      "series": m.group(3), "isin": None, "name": m.group(4), "lot_size": 1, "tick_size_paise": 1}
        synthesized.append("instrument")
    if quote is None:
        # The wire contract needs a positive reference quote; with none on file the limit price stands in and the gate fails QUOTE_AVAILABLE.
        quote = {"bid_paise": terms["limit_paise"], "ask_paise": terms["limit_paise"], "ltp_paise": terms["limit_paise"],
                 "exchange_ts": now["now"], "received_at": now["now"], "source": "adapter:no-native-quote"}
        synthesized.append("reference_quote")
    evidence = {"schema": "flagship.gate_evidence/v1", "canonicalization": "platform.canon/v1", "canonical_terms_hash": chash, "terms": terms,
                "as_of": as_of, "flagship_proposal_id": req.get("proposal_id"), "adapter_synthesized": synthesized}
    evidence_json = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    suffix = chash.split(":", 1)[1][:32]
    p = {"schema_version": SCHEMA, "proposal_id": proposal_id, "intent_id": "int-" + suffix, "correlation_id": "cor-" + suffix,
         "account_id": now["account_id"], "principal_id": now["principal_id"], "agent_id": AGENT_ID, "mode": "fixture",
         "instrument": instrument, "side": terms["side"], "product": PRODUCT_TO_NATIVE[terms["product"]], "order_type": "LIMIT", "validity": "DAY",
         "quantity": terms["quantity"], "limit_price_paise": terms["limit_paise"], "price_basis": "USER_LIMIT",
         "notional_paise": terms["quantity"] * terms["limit_paise"],
         "reference_quote": {k: quote[k] for k in ("bid_paise", "ask_paise", "ltp_paise", "exchange_ts", "received_at", "source")},
         "evidence": evidence, "evidence_digest": _digest(evidence_json), "supersedes": None,
         "created_at": as_of, "expires_at": terms["expires_at"]}
    p["terms_hash"] = _digest(_terms_canonical(p))
    status, view = _call(acct, "POST", "/v1/proposals", "agent", p)
    _ok(status, view, lambda b: b["proposal"])
    if view["proposal"]["terms_hash"] != p["terms_hash"]:
        raise AdapterError("CONTRACT_MISMATCH", "the gate stored a different terms hash from the one registered")
    return _propose_result(view, acct, now["now"], chash, False)


def _find_gate(proj: dict, proposal_id: str, account_ref=None) -> tuple:
    if not isinstance(proposal_id, str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$", proposal_id):
        raise AdapterError("INVALID_INPUT", "native_proposal_id is missing or malformed")
    accounts = [_account(proj, account_ref)] if account_ref else proj["accounts"]
    for a in accounts:
        status, body = _call(a, "GET", "/v1/proposals/" + proposal_id, "agent")
        if status == 200:
            return a, _ok(status, body, lambda b: b["proposal"])
        if status != 404:
            raise _native_error(status, body)
    raise AdapterError("NOT_FOUND", "no gate holds proposal %s" % proposal_id, {"native_code": "NOT_FOUND", "native_status": 404})


def gate_approve(req: dict) -> dict:
    """Record the owner's decision. The one-time redemption token is hashed and dropped; /v1/executions is never called."""
    decision = {"approve": "APPROVE", "reject": "REJECT"}.get(req.get("decision"))
    if decision is None:
        raise AdapterError("INVALID_INPUT", "decision must be approve or reject")
    if not isinstance(req.get("native_terms_hash"), str) or not isinstance(req.get("approver_id"), str) or not req["approver_id"]:
        raise AdapterError("INVALID_INPUT", "native_terms_hash and approver_id are required")
    proj = _projection()
    acct, _view = _find_gate(proj, req.get("native_proposal_id"), req.get("account_ref"))
    if req.get("as_of") is not None:
        _advance_to(acct, req["as_of"])
    # The gate knows one human: the account owner, identified by the approver credential. Anyone else is presented
    # with the only non-owner credential the adapter holds (the agent's), and the gate itself refuses.
    role = "approver" if req["approver_id"] == acct["owner_principal_id"] else "agent"
    status, body = _call(acct, "POST", "/v1/approvals", role,
                         {"proposal_id": req["native_proposal_id"], "terms_hash": req["native_terms_hash"], "decision": decision})
    if status != 200:
        raise _native_error(status, body)
    a = _ok(status, body, lambda b: b["approval"])["approval"]
    if a["approver_id"] != req["approver_id"] or a["proposal_id"] != req["native_proposal_id"] or a["terms_hash"] != req["native_terms_hash"]:
        raise AdapterError("CONTRACT_MISMATCH", "the gate's approval record does not match the request")
    token = body.get("approval_token")
    stored = body["proposal"]["proposal"]
    return {
        "approval_id": a["approval_id"], "decision": req["decision"], "expires_at": a["expires_at"],
        "single_use_token_sha256": ("sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()) if token else None,
        "canonical_terms_hash": (stored.get("evidence") or {}).get("canonical_terms_hash"),
        "native": {"decision": a["decision"], "status": a["status"], "approver_id": a["approver_id"], "account_id": a["account_id"],
                   "proposal_id": a["proposal_id"], "terms_hash": a["terms_hash"], "issued_at": a["issued_at"],
                   "consumed_at": a["consumed_at"], "execution_id": a["execution_id"], "proposal_status": body["proposal"]["status"]},
    }


def gate_proposal(req: dict) -> dict:
    proj = _projection()
    acct, view = _find_gate(proj, req.get("native_proposal_id"), req.get("account_ref"))
    p, a = view["proposal"], view.get("approval")
    return {"account_ref": acct["account_ref"], "native_proposal_id": p["proposal_id"], "native_terms_hash": p["terms_hash"],
            "native_status": view["status"], "expires_at": p["expires_at"],
            "canonical_terms_hash": (p.get("evidence") or {}).get("canonical_terms_hash"), "terms": (p.get("evidence") or {}).get("terms"),
            "approval": None if a is None else {"approval_id": a["approval_id"], "decision": a["decision"], "status": a["status"],
                                                "approver_id": a["approver_id"], "expires_at": a["expires_at"]},
            "execution_id": (view.get("execution") or {}).get("execution_id"),
            "audit_event_types": [e["type"] for e in _ok_events(acct, p["proposal_id"])]}


def _ok_events(acct: dict, proposal_id: str) -> list:
    status, body = _call(acct, "GET", "/v1/audit/events?" + urllib.parse.urlencode({"proposal_id": proposal_id}), "approver")
    if status != 200:
        raise _native_error(status, body)
    return body["events"]


def gate_orders(req: dict) -> dict:
    """The gate venue's order list. It stays empty: nothing in this adapter can place an order there."""
    proj = _projection()
    acct = _account(proj, req.get("account_ref"))
    body = _ok(*_call(acct, "GET", "/sandbox/v1/orders", "approver"))
    health = _health_one(acct)
    return {"account_ref": acct["account_ref"], "orders": body["data"], "executions": health["executions"], "as_of": body["as_of"]}


def gate_audit_verify(req: dict) -> dict:
    proj = _projection()
    accounts = [_account(proj, req["account_ref"])] if req.get("account_ref") else proj["accounts"]
    out = []
    for a in accounts:
        status, body = _call(a, "GET", "/v1/audit/verify", "approver")
        if status != 200:
            raise _native_error(status, body)
        out.append({"account_ref": a["account_ref"], "ok": body["ok"], "events": body["events"], "first_bad_seq": body["first_bad_seq"],
                    "head_hash": body["head_hash"]})
    return {"ok": all(g["ok"] for g in out), "gates": out}


def _health_one(acct: dict) -> dict:
    status, body = _call(acct, "GET", "/healthz")
    if not isinstance(body, dict) or "status" not in body:
        raise AdapterError("NATIVE_ERROR", "gate /healthz answered HTTP %d without a health document" % status)
    return body


def health(_req: dict) -> dict:
    proj = _projection()
    gates = []
    for a in proj["accounts"]:
        h = _health_one(a)
        gates.append({"account_ref": a["account_ref"], "port": a["port"], "status": h["status"], "now": h["now"], "clock_kind": h["clock_kind"],
                      "mode": h["mode"], "kill_switch": h["kill_switch"], "policy_id": h["policy_id"], "policy_version": h["policy_version"],
                      "audit_ok": h["audit"]["ok"], "proposals": h["proposals"], "approvals": h["approvals"], "executions": h["executions"]})
    ok = all(g["status"] == "ok" and g["clock_kind"] == "fixture-frozen" and g["mode"] == "fixture" and not g["kill_switch"] for g in gates)
    return {"status": "ok" if ok else "degraded", "native": {"gates": gates, "planner": "rule-based-v1 (library, no daemon)"}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    acct = proj["accounts"][0]
    pol = _call(acct, "GET", "/v1/policy", "agent")
    if pol[0] != 200:
        raise _native_error(*pol)
    b = pol[1]["policy"]
    return {"reads": ["plan", "gate_proposal", "gate_orders", "gate_audit_verify", "health"],
            "writes": ["gate_propose", "gate_approve"],
            "gate_accounts": [{"account_ref": a["account_ref"], "port": a["port"], "owner_principal_id": a["owner_principal_id"]} for a in proj["accounts"]],
            "policy_disagreements": proj["policy_disagreements"],
            "native": {"policy_id": b["policy_id"], "policy_version": b["version"], "policy_hash": pol[1]["policy_hash"],
                       "fee_schedule_hash": pol[1]["fee_schedule_hash"], "limits": b["limits"], "freshness": b["freshness"],
                       "allowed_products": b["allowed_products"], "allowed_order_types": b["allowed_order_types"],
                       "duplicate_window_seconds": b["duplicate_window_seconds"],
                       "max_orders_per_second": b["compliance"]["max_orders_per_second"], "max_orders_per_minute": b["compliance"]["max_orders_per_minute"]}}


# ----------------------------------------------------------------------------- planner

def plan(req: dict) -> dict:
    """Text -> typed intent, clarification or refusal from the component's rule-based planner. Never registers anything."""
    text, as_of, sel = req.get("text"), req.get("as_of"), req.get("selections") or {}
    lib.parse_utc(as_of)
    if not isinstance(text, str):
        raise AdapterError("INVALID_INPUT", "text must be a string")
    if not isinstance(sel, dict) or set(sel) - {"listing_id", "product", "account_ref"}:
        raise AdapterError("INVALID_INPUT", "selections may carry listing_id, product and account_ref only")
    proj = _projection()
    key_of = {lid: k for k, lid in proj["instrument_key_to_listing"].items()}
    native_sel = {}
    if sel.get("listing_id") is not None:
        if sel["listing_id"] not in key_of:
            raise AdapterError("NOT_FOUND", "selections.listing_id %r is not in the scenario" % (sel["listing_id"],))
        native_sel["instrument_key"] = key_of[sel["listing_id"]]
    if sel.get("product") is not None:
        if sel["product"] not in PRODUCT_TO_NATIVE:
            raise AdapterError("INVALID_INPUT", "selections.product must be DELIVERY or INTRADAY")
        native_sel["product"] = PRODUCT_TO_NATIVE[sel["product"]]
    sc = lib.Scenario()
    account_ref = sel.get("account_ref")
    workspace = req.get("workspace_id")
    if account_ref is not None:
        known = {a["account_ref"]: a for a in sc.json("accounts.json")["accounts"]}
        if account_ref not in known:
            raise AdapterError("NOT_FOUND", "selections.account_ref %r is not in the scenario" % (account_ref,))
        workspace = workspace or known[account_ref]["workspace_id"]
    workspace = workspace or sc.manifest["workspaces"][0]
    fixture_acct = next((a for a in proj["accounts"] if a["account_ref"] == account_ref), proj["accounts"][0])
    py = _venv_python()
    if not py.exists():
        raise AdapterError("NOT_BUILT", "planner environment is not built (run the `build` op)")
    seed = canon.hash_value({"text": text, "selections": sel, "as_of": as_of, "workspace_id": workspace}).split(":", 1)[1][:24]
    driver_req = {"src": str(_src() / "src"), "fixtures": str(_rd() / fixture_acct["fixtures_dir"]), "text": text,
                  "selections": native_sel, "now": as_of, "id_seed": seed}
    cp = lib.run([py, "-I", str(pathlib.Path(__file__).resolve().parent / "planner_driver.py")], stdin=json.dumps(driver_req).encode("utf-8"),
                 env=lib.clean_env({"PYTHONDONTWRITEBYTECODE": "1"}), timeout=60)
    try:
        d = json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "planner driver printed no JSON", {"stdout": cp.stdout.decode("utf-8", "replace")[-500:]})
    if d.get("planner") != "rule-based-v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native planner %r (adapter is written for rule-based-v1)" % d.get("planner"))
    planner = {"name": d["planner"], "version": d["component_version"]}
    native = {"stage": d["stage"], "reading": d.get("reading"), "tool_calls": d.get("tool_calls"), "audit_event_types": d.get("events"),
              "findings": d.get("clarification_findings"), "planner_fixture_account": fixture_acct["account_ref"]}

    def listing(key):
        if key not in proj["instrument_key_to_listing"]:
            raise AdapterError("CONTRACT_MISMATCH", "native instrument key %s is not part of the projected scenario" % key)
        return proj["instrument_key_to_listing"][key]

    def intent(draft: dict, resolved_key, quantity, missing: list) -> dict:
        requested = native_sel.get("instrument_key") or draft.get("symbol_query")
        lid = listing(resolved_key) if resolved_key else sel.get("listing_id")
        if lid is None and requested and requested.upper() in proj["instrument_key_to_listing"]:
            lid = proj["instrument_key_to_listing"][requested.upper()]  # the text itself names an exact EXCHANGE:SYMBOL key
        product = draft.get("product") or native_sel.get("product")
        doc = {"schema_version": "platform.trade_intent/v1", "intent_id": "int_" + seed, "mode": lib.mode(), "workspace_id": workspace,
               "origin": "agent_planner", "side": draft["action"] if draft["action"] in ("BUY", "SELL") else None,
               "requested_instrument": requested, "listing_id": lid, "account_ref": account_ref, "quantity": quantity,
               "order_type": "LIMIT", "product": PRODUCT_FROM_NATIVE.get(product), "limit_paise": draft.get("limit_price_paise"),
               "unresolved_fields": [], "planner": planner, "created_at": as_of}
        unresolved = [k for k in ("side", "listing_id", "account_ref", "quantity", "product", "limit_paise") if doc[k] is None]
        doc["unresolved_fields"] = unresolved + [m for m in missing if m not in unresolved]
        return lib.validate("platform.trade_intent/v1", doc)

    if d["stage"] == "INVALID_REQUEST":
        native["invalid_fields"] = d["invalid_fields"]
        return {"status": "REFUSED", "intent": None, "clarification": None,
                "refusal": {"code": "INVALID_REQUEST", "message": "the request does not fit the native IntentRequest contract: %s" % ", ".join(d["invalid_fields"])},
                "native": native}
    if d["stage"] == "READY_TO_REGISTER":
        p = d["proposal"]
        draft = p["draft"]
        user_priced = p["price_basis"] == "USER_LIMIT"
        # A quantity sized from a rupee amount at the clock-start touch price is not a term the user stated: leave it open.
        quantity = p["quantity"] if (draft.get("quantity") is not None or user_priced) else None
        native.update({"status": "PROPOSED (sealed, not registered)", "draft": draft, "price_basis": p["price_basis"], "sizing": p["sizing"],
                       "instrument_key": p["instrument"]["instrument_key"], "native_order_type": p["order_type"], "native_validity": p["validity"],
                       "touch_limit_price_paise": None if user_priced else p["limit_price_paise"],
                       "native_terms_hash_unregistered": p["terms_hash"]})
        return {"status": "PROPOSED", "intent": intent(draft, p["instrument"]["instrument_key"], quantity, []), "clarification": None,
                "refusal": None, "native": native}
    if d["stage"] != "OUTCOME" or not isinstance(d.get("outcome"), dict) or d["outcome"].get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "planner driver returned an unexpected stage or schema_version")
    o = d["outcome"]
    draft = (o.get("intent") or {}).get("draft")
    native.update({"status": o["status"], "summary": o["summary"], "draft": draft, "warnings": o.get("warnings")})
    if o["status"] == "NEEDS_CLARIFICATION":
        c = o["clarification"]
        options = []
        for opt in c["options"]:
            if c["field"] == "instrument":
                options.append({"value": listing(opt["value"]), "label": opt["label"], "native_value": opt["value"]})
            elif c["field"] == "product":
                options.append({"value": PRODUCT_FROM_NATIVE[opt["value"]], "label": opt["label"], "native_value": opt["value"]})
            else:
                options.append({"value": opt["value"], "label": opt["label"], "native_value": opt["value"]})
        field = {"instrument": "listing_id", "price": "limit_paise"}.get(c["field"], c["field"])
        doc = intent(draft, None, draft.get("quantity"), [field]) if draft and draft["action"] in ("BUY", "SELL") else None
        return {"status": "NEEDS_CLARIFICATION", "intent": doc,
                "clarification": {"field": c["field"], "code": c["code"], "question": c["question"], "options": options},
                "refusal": None, "native": native}
    if o["status"] in ("REFUSED", "NO_ACTION"):
        return {"status": o["status"], "intent": None, "clarification": None, "refusal": o.get("refusal"), "native": native}
    raise AdapterError("CONTRACT_MISMATCH", "unexpected native planner status %r" % o["status"])


def selftest(_req: dict) -> dict:
    r = plan({"text": "buy 10 NSE:FIXCO delivery at 123.45", "as_of": lib.Scenario().clock_start})
    i = r["intent"] or {}
    return {"status": r["status"], "listing_id": i.get("listing_id"), "quantity": i.get("quantity"), "limit_paise": i.get("limit_paise")}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "health": health, "capabilities": capabilities,
                    "plan": plan, "gate_propose": gate_propose, "gate_approve": gate_approve, "gate_proposal": gate_proposal,
                    "gate_orders": gate_orders, "gate_audit_verify": gate_audit_verify, "selftest": selftest},
             NATIVE, "adapter.agentic-trading-platform/v1")

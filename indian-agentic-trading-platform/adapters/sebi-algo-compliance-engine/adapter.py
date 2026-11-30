#!/usr/bin/env python3
"""Adapter: sebi-algo-compliance-engine (#28) — pre-trade compliance decision, kill switch, audit chain.

The native server evaluates against the wall clock, so scenario time is translated with lib.ClockMap
(as_of -> now). Auth and instrument evidence are sent inline, built from the request's AccountGrant/v1
and the scenario listing. Every evaluate is sent with dispatch:false; the sandbox dispatcher is never
reached and COMPLIANCE_SANDBOX_NETWORK_ENABLED is never set.
"""
from __future__ import annotations

import datetime
import json
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "sebi-algo-compliance-engine"
NATIVE = ["sace.order_context/v1", "sace.compliance_decision/v1", "sace.kill_switch_state/v1", "sace.policy_version/v1",
          "sace.rate_window/v1", "bag.token_metadata/v1", "ims.instrument/v1"]
# sha256 of the component's canonical policy pol-sebi-retail-algo-2025-v1 as the engine reports it. An ALLOW under
# any other digest means the private policy copy is not the one this adapter was written for.
PINNED_POLICY_DIGEST = "3fed40ea18db4c3ba579b48f7c58c2ac3d2cdd5ebd23e08ac527c71baa44622c"
PRODUCTS = {"DELIVERY": "CNC", "INTRADAY": "MIS", "MARGIN": "NRML"}
ALGO_TAG = "IATP-FLAGSHIP-FIXTURE"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
# The server's policy staleness guard compares published_at with the wall clock (default 720h). Scenario time is
# virtual (the policy is 7 days old at the scenario clock), so the guard is widened rather than left to expire the
# fixture policy on a calendar date.
POLICY_MAX_STALENESS = "87600h"


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "compliance-engine"


def _base() -> str:
    return "http://127.0.0.1:%d" % lib.port(NAME)


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src", extra_ignore=(".local-state",))
    lib.go_build(src, "./cmd/compliance-engine", _bin())
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


# ----------------------------------------------------------------------------- projection

def _pinned_policy_id() -> str:
    return lib.Scenario().json("policy.json")["compliance"]["policy_id"]


def project(_req: dict) -> dict:
    """Private fixtures dir: the component's source register, auth and instrument fixtures, and ONLY the pinned policy."""
    sc = lib.Scenario()
    src = lib.build_dir(NAME) / "src" / "fixtures"
    if not src.is_dir():
        raise AdapterError("NOT_BUILT", "component source copy missing (run the `build` op)")
    pinned = _pinned_policy_id()
    rd = lib.run_dir(NAME)
    fx = rd / "fixtures"
    for sub in ("sources", "policies", "auth", "instruments"):
        (fx / sub).mkdir(parents=True, exist_ok=True)
    for stale in (fx / "policies").glob("*.json"):
        stale.unlink()
    chosen, skipped = None, []
    for p in sorted((src / "policies").glob("*.json")):
        doc = json.loads(p.read_text("utf-8"))
        if doc.get("schema_version") != "sace.policy_version/v1":
            raise AdapterError("CONTRACT_MISMATCH", "%s is %r, expected sace.policy_version/v1" % (p.name, doc.get("schema_version")))
        if doc.get("id") == pinned:
            chosen = (p, doc)
        else:
            skipped.append({"file": p.name, "id": doc.get("id"), "effective_from": doc.get("effective_from")})
    if chosen is None:
        raise AdapterError("NOT_FOUND", "pinned policy %s is not shipped by the component" % pinned)
    shutil.copyfile(chosen[0], fx / "policies" / chosen[0].name)
    for rel in ("sources/register.json", "auth/sessions.json", "instruments/instruments.json"):
        shutil.copyfile(src / rel, fx / rel)
    rules = chosen[1]["rules"]
    static_ips = {}
    for s in json.loads((fx / "auth" / "sessions.json").read_text("utf-8")):
        if s.get("registered_static_ip") and s["broker"] not in static_ips:
            static_ips[s["broker"]] = s["registered_static_ip"]
    scenario_rate = sc.json("policy.json")["rate_limits"]
    projection = {
        "scenario_manifest_hash": sc.manifest_hash,
        "pinned_policy": {"id": pinned, "version": chosen[1]["version"], "file": chosen[0].name, "digest": "sha256:" + PINNED_POLICY_DIGEST,
                          "effective_from": chosen[1]["effective_from"], "effective_until": chosen[1].get("effective_until")},
        "policies_not_copied": skipped,
        "native_limits": {
            "rate_windows": [{k: w.get(k) for k in ("window_name", "window_duration_ms", "per_account_limit_ops", "cross_broker_entity_limit_ops",
                                                    "require_algo_reg_above_ops", "shared_actions")} for w in rules["rate_windows"]],
            "max_input_staleness_seconds": rules["max_input_staleness_seconds"],
            "max_single_order_notional_paise": rules["max_single_order_notional_paise"],
            "allowed_order_types": rules["allowed_order_types"]},
        "scenario_rate_limits_not_expressed": {k: scenario_rate[k] for k in ("orders_per_second_per_account", "orders_per_minute_per_account")},
        "fixture_static_ip_by_broker": static_ips,
        "id_mapping": {"instrument_id": "listing_id (identity)", "account_ref_id": "account_ref (identity)",
                       "investor_entity_id": "<grant.workspace_id>.<grant.owner_id>", "order id": "order_ref (identity)"},
        "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(fx.rglob("*.json"))},
    }
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- daemon

def start(_req: dict) -> dict:
    proj = _projection()
    rd = lib.run_dir(NAME)
    (rd / "state").mkdir(exist_ok=True)
    # clean_env passes no COMPLIANCE_* variable through; only the staleness window is set. In particular
    # COMPLIANCE_SANDBOX_NETWORK_ENABLED and the Upstox sandbox token are never present in the child environment.
    env = lib.clean_env({"COMPLIANCE_POLICY_MAX_STALENESS": POLICY_MAX_STALENESS})
    info = lib.start_daemon(NAME, [_bin(), "serve", "-fixtures", rd / "fixtures", "-state", rd / "state", "-addr", "127.0.0.1:%d" % lib.port(NAME)],
                            env=env, health_url=_base() + "/v1/policies", cwd=rd, extra={"port": lib.port(NAME)})
    status, body = lib.http_json("GET", _base() + "/v1/policies")
    ids = [p.get("id") for p in (body or {}).get("policies", [])] if isinstance(body, dict) else None
    if status != 200 or ids != [proj["pinned_policy"]["id"]]:
        lib.stop_daemon(NAME)
        raise AdapterError("CONTRACT_MISMATCH", "server must load exactly the pinned policy, got %r" % (ids,), body if isinstance(body, dict) else None)
    return {"started": True, "pid": info["pid"], "port": lib.port(NAME), "policies_loaded": ids, "state_dir": str(rd / "state")}


def stop(_req: dict) -> dict:
    return {"stopped": lib.stop_daemon(NAME)}


def _up() -> None:
    if not lib.daemon_info(NAME):
        raise AdapterError("UNAVAILABLE", "compliance engine is not running (call the `start` op)")


# ----------------------------------------------------------------------------- evaluate

def _str(d: dict, key: str, where: str) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not v:
        raise AdapterError("INVALID_INPUT", "%s.%s is required" % (where, key))
    return v


def _wall(ts: str) -> datetime.datetime:
    return lib.parse_utc(ts)


def evaluate(req: dict) -> dict:
    as_of = _str(req, "as_of", "request")
    lib.parse_utc(as_of)
    order, grant = req.get("order"), req.get("grant")
    if not isinstance(order, dict) or not isinstance(grant, dict):
        raise AdapterError("INVALID_INPUT", "order and grant objects are required")
    observed = _str(req, "quote_observed_at", "request")
    lib.parse_utc(observed)
    order_ref, account_ref, broker = _str(order, "order_ref", "order"), _str(order, "account_ref", "order"), _str(order, "broker", "order")
    listing_id, exchange = _str(order, "listing_id", "order"), _str(order, "exchange", "order")
    side, order_type, product = _str(order, "side", "order"), _str(order, "order_type", "order"), _str(order, "product", "order")
    qty, limit = order.get("quantity"), order.get("limit_paise")
    if isinstance(qty, bool) or not isinstance(qty, int):
        raise AdapterError("INVALID_INPUT", "order.quantity must be an integer number of units")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)):
        raise AdapterError("INVALID_INPUT", "order.limit_paise must be integer paise or null")
    if side not in ("BUY", "SELL"):
        raise AdapterError("INVALID_INPUT", "order.side must be BUY or SELL")
    if product not in PRODUCTS:
        raise AdapterError("INVALID_INPUT", "order.product must be one of %s" % ", ".join(sorted(PRODUCTS)))
    if grant.get("schema_version") != "platform.account_grant/v1":
        raise AdapterError("INVALID_INPUT", "grant must be a platform.account_grant/v1 document")
    if grant.get("account_ref") != account_ref:
        raise AdapterError("INVALID_INPUT", "grant %s is for account %s, the order is for %s" % (grant.get("grant_id"), grant.get("account_ref"), account_ref))
    parts = listing_id.split(":")
    if len(parts) != 5 or parts[1] != exchange:
        raise AdapterError("INVALID_INPUT", "order.exchange %s does not match listing %s" % (exchange, listing_id))
    _up()
    proj = _projection()
    clock = lib.ClockMap(as_of)

    # --- auth evidence from the grant (no tokens, no secrets: the grant carries none)
    revoked_at = grant.get("revoked_at")
    status = "revoked" if revoked_at is not None and lib.parse_utc(revoked_at) <= lib.parse_utc(as_of) else "active"
    scopes = sorted({"orders.write" if c == "orders.paper" else c for c in grant.get("capabilities", [])})
    issued = _str(grant, "issued_at", "grant")
    same_day = lib.parse_utc(issued).astimezone(IST).date() == lib.parse_utc(as_of).astimezone(IST).date()
    static_ip = proj["fixture_static_ip_by_broker"].get(broker)
    auth = {"schema_version": "bag.token_metadata/v1", "token_id": "%s.v%s" % (_str(grant, "grant_id", "grant"), grant.get("grant_version")),
            "account_ref_id": account_ref, "broker": grant.get("broker"), "mode": lib.mode(), "status": status, "scopes": scopes,
            "issued_at": clock.to_wall(issued), "expires_at": clock.to_wall(_str(grant, "expires_at", "grant")),
            "daily_login_verified": "true" if same_day else "false"}
    if static_ip:
        auth["registered_static_ip"] = static_ip

    # --- instrument evidence from the scenario listing effective on the as_of market date
    market_date = lib.parse_utc(as_of).astimezone(IST).date().isoformat()
    listing = next((l for l in lib.Scenario().listings(market_date) if l["listing_id"] == listing_id), None)
    native_order = {
        "schema_version": "sace.order_context/v1", "id": order_ref, "correlation_id": "corr-" + order_ref[:120], "mode": lib.mode(),
        "broker": broker, "account_ref_id": account_ref,
        "investor_entity_id": "%s.%s" % (_str(grant, "workspace_id", "grant"), _str(grant, "owner_id", "grant")),
        "action": "place", "exchange": exchange, "segment": "CASH", "instrument_id": listing_id, "symbol": parts[4],
        "order_type": order_type, "product": PRODUCTS[product], "quantity": qty,
        "algo_tag": ALGO_TAG, "algo_category": "api_retail",
        "static_ip_verified": "true" if static_ip else "unknown",
        "auth": auth, "observed_at": clock.to_wall(observed), "ingested_at": clock.to_wall(as_of),
        "policy_id_override": proj["pinned_policy"]["id"]}
    if static_ip:
        native_order["source_ip"] = static_ip
    if order_type == "LIMIT" and limit is not None:
        native_order["price_paise"] = limit       # a MARKET order has no price; its notional stays unknown (never estimated here)
    if listing is not None:
        native_order["instrument"] = {"schema_version": "ims.instrument/v1", "instrument_id": listing_id, "exchange": listing["exchange"],
                                      "segment": "CASH", "symbol": listing["symbol"], "series": listing["series"], "isin": listing["isin"],
                                      "tick_size_paise": listing["tick_paise"], "lot_units": listing["lot_size"], "active": "true",
                                      "effective_date": market_date}

    http_status, dec = lib.http_json("POST", _base() + "/v1/evaluate", {"order": native_order, "dispatch": False}, timeout=15.0)
    if not isinstance(dec, dict) or dec.get("schema_version") != "sace.compliance_decision/v1":
        if isinstance(dec, dict) and dec.get("code"):
            raise AdapterError("INVALID_INPUT" if dec["code"] == "ERR_INVALID_INPUT" else "NATIVE_ERROR", "engine refused the request: %s" % dec.get("error"),
                               {"native_code": dec["code"], "native_status": http_status, "message": dec.get("error")})
        raise AdapterError("CONTRACT_MISMATCH", "native evaluate response is not a sace.compliance_decision/v1 (HTTP %s)" % http_status,
                           {"status": http_status, "body": dec if isinstance(dec, (dict, str)) else None})
    verdict = dec.get("verdict")
    if verdict not in ("ALLOW", "DENY") or dec.get("order_id") != order_ref:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native verdict %r / order_id %r" % (verdict, dec.get("order_id")), dec)
    if "sandbox_dispatch" in dec:
        raise AdapterError("CONTRACT_MISMATCH", "native decision carries a sandbox_dispatch although dispatch:false was sent", dec)
    checks = dec.get("checks") or []
    codes = dec.get("error_codes") or []
    if (verdict == "ALLOW") != (not codes) or (verdict == "ALLOW" and http_status != 200):
        raise AdapterError("CONTRACT_MISMATCH", "native verdict %s is inconsistent with error_codes %s / HTTP %s" % (verdict, codes, http_status), dec)
    digest = dec.get("policy_digest") or None
    if verdict == "ALLOW" and (dec.get("policy_version_id") != proj["pinned_policy"]["id"] or digest != PINNED_POLICY_DIGEST):
        raise AdapterError("CONTRACT_MISMATCH", "ALLOW was issued under policy %s / %s, not the pinned policy" % (dec.get("policy_version_id"), digest), dec)
    reasons = [{"code": c.get("code"), "message": c.get("message"), "rule_id": c.get("rule_id")} for c in checks if not c.get("passed")]
    for code in codes:        # e.g. ERR_AUDIT_INTEGRITY_FAILED is appended without a check row
        if code not in [r["code"] for r in reasons]:
            reasons.append({"code": code, "message": None, "rule_id": None})
    gate = next((c for c in checks if c.get("rule_id") == "rate.shared_gate"), None)
    reserved = verdict == "ALLOW" and gate is not None and gate.get("passed") is True
    windows = [{"window_name": w["window_name"], "scope_type": w["scope_type"], "scope_key_hash": w["scope_key_hash"],
                "window_duration_ms": w["window_duration_ms"], "limit_ops": w["limit_ops"], "used_ops": w["used_ops"],
                "remaining_ops": w["remaining_ops"], "exceeded": w["exceeded"],
                "window_start_wall_utc": w["window_start_utc"], "window_end_wall_utc": w["window_end_utc"]} for w in dec.get("rate_windows") or []]
    evaluated_wall = dec.get("evaluated_at_utc")
    return {"decision": verdict, "reasons": reasons,
            "policy_version_id": dec.get("policy_version_id") or None, "policy_digest": ("sha256:" + digest) if digest else None,
            "rate": {"reserved": reserved, "evaluated": gate is not None, "windows": windows,
                     "note": "a passing evaluate consumes one operation in every window for the account and the entity; there is no dry run and no release"},
            "dispatch": False, "evaluated_at_wall_utc": evaluated_wall,
            "audit": {"record_id": dec.get("audit_record_id"), "hash": dec.get("audit_hash")},
            "native": {"decision_id": dec.get("decision_id"), "http_status": http_status, "error_codes": codes,
                       "checks": [{"rule_id": c.get("rule_id"), "passed": c.get("passed"), "code": c.get("code"), "message": c.get("message")} for c in checks],
                       "order_context": {k: v for k, v in native_order.items() if k not in ("auth", "instrument")},
                       "auth_evidence": {k: auth[k] for k in ("status", "scopes", "daily_login_verified", "expires_at", "broker")},
                       "instrument_evidence": native_order.get("instrument")},
            "_evidence": clock.evidence()}


# ----------------------------------------------------------------------------- kill switch, audit, health

def _healthz() -> tuple:
    status, body = lib.http_json("GET", _base() + "/healthz")
    if not isinstance(body, dict) or "kill_switch" not in body or body["kill_switch"].get("schema_version") != "sace.kill_switch_state/v1":
        raise AdapterError("CONTRACT_MISMATCH", "native healthz has no sace.kill_switch_state/v1 (HTTP %s)" % status, body if isinstance(body, dict) else None)
    return status, body


def kill_switch(req: dict) -> dict:
    active, reason, actor = req.get("active"), req.get("reason"), req.get("actor")
    if not isinstance(active, bool) or not isinstance(reason, str) or not reason or not isinstance(actor, str) or not actor:
        raise AdapterError("INVALID_INPUT", "kill_switch needs active (bool), reason and actor")
    _up()
    status, st = lib.http_json("POST", _base() + "/v1/kill-switch", {"global_active": active, "reason": reason, "actor": actor,
                                                                    "correlation_id": "corr-ks-flagship"})
    if status != 200 or not isinstance(st, dict) or st.get("schema_version") != "sace.kill_switch_state/v1":
        raise AdapterError("NATIVE_ERROR" if isinstance(st, dict) and st.get("code") else "CONTRACT_MISMATCH", "kill switch change failed (HTTP %s)" % status,
                           st if isinstance(st, dict) else None)
    if st.get("global_active") is not active:
        raise AdapterError("CONTRACT_MISMATCH", "native kill switch state does not match the request", st)
    return {"active": st["global_active"], "changed_at": st["updated_at_utc"], "changed_at_clock": "wall", "scope": "global", "native": st}


def kill_switch_status(_req: dict) -> dict:
    _up()
    _status, body = _healthz()
    st = body["kill_switch"]
    return {"active": st["global_active"], "changed_at": st.get("updated_at_utc"), "changed_at_clock": "wall", "scope": "global", "native": st}


def audit_verify(_req: dict) -> dict:
    _up()
    status, rep = lib.http_json("GET", _base() + "/v1/audit/verify")
    if not isinstance(rep, dict) or "valid" not in rep:
        raise AdapterError("CONTRACT_MISMATCH", "native audit verification has an unexpected shape (HTTP %s)" % status)
    rep.pop("verified_at_utc", None)      # wall clock
    return {"valid": rep["valid"], "records_checked": rep["records_checked"], "last_sequence": rep["last_sequence"],
            "last_hash": rep["last_hash"], "native": rep}


def health(_req: dict) -> dict:
    _up()
    http_status, body = _healthz()
    proj = _projection()
    ok = http_status == 200 and body.get("status") == "healthy" and body.get("policies_loaded") == 1 and body["audit_integrity"]["valid"] is True
    for k in ("checked_at_utc", "checked_at_ist"):
        body.pop(k, None)
    body["audit_integrity"].pop("verified_at_utc", None)
    return {"status": "ok" if ok else "degraded", "pinned_policy": proj["pinned_policy"], "native": body}


def capabilities(_req: dict) -> dict:
    _up()
    proj = _projection()
    status, body = lib.http_json("GET", _base() + "/v1/policies")
    if status != 200 or not isinstance(body, dict):
        raise AdapterError("NATIVE_ERROR", "native policy listing failed (HTTP %s)" % status)
    return {"reads": ["kill_switch_status", "audit_verify", "health"],
            "writes": ["evaluate (appends an audit record; a passing evaluate reserves rate quota)", "kill_switch (persisted global halt + audit record)"],
            "dispatch": False, "native_limits": proj["native_limits"], "pinned_policy": proj["pinned_policy"],
            "native": {"policies": [{"id": p.get("id"), "version": p.get("version")} for p in body.get("policies", [])]}}


def selftest(_req: dict) -> dict:
    _up()
    http_status, body = _healthz()
    rep = audit_verify({})
    return {"policies_loaded": body.get("policies_loaded"), "kill_switch_active": body["kill_switch"]["global_active"], "audit_valid": rep["valid"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "health": health, "capabilities": capabilities,
                    "evaluate": evaluate, "kill_switch": kill_switch, "kill_switch_status": kill_switch_status, "audit_verify": audit_verify,
                    "selftest": selftest}, NATIVE, "adapter.sebi-algo-compliance-engine/v1")

#!/usr/bin/env python3
"""Adapter: smart-order-router (#2) — explainable broker/venue selection for one order. Decision only.

The native router loads accounts, health, quotes and fees once at start-up and has no per-request
market input, so every `route` call writes the four `sor.*.v1` files from the request into a per-call
directory, runs a private short-lived `sor serve` on an ephemeral loopback port, posts one
`/v1/route` with `evaluation_time_utc = as_of`, and stops the process. `/v1/execute` (the native
paper executor) is never called and no op reaches it.
"""
from __future__ import annotations

import fcntl
import json
import pathlib
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "smart-order-router"
NATIVE = ["sor.v1", "sor.accounts.v1", "sor.health.v1", "sor.quotes.v1", "sor.fees.v1"]
ROUTE_PATH = "/v1/route"          # the only native POST path this adapter knows
HEALTH_BASIS = "component fixture (fixtures/health.json); not measured"
# Native rejection codes that mean "the request itself is malformed".
REJECT_CODES = {"ERR_INVALID_INPUT": "INVALID_INPUT", "ERR_UNSUPPORTED_MODE": "DENIED", "ERR_DEADLINE_EXCEEDED": "UNAVAILABLE"}


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "sor"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src", extra_ignore=("journal.jsonl",))
    lib.go_build(src, "./cmd/sor", _bin())
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


# ----------------------------------------------------------------------------- projection

def _component(sched: dict, name: str) -> dict:
    for c in sched["components"]:
        if c["name"] == name:
            return c
    return {}


def _fee_schedule(s: dict, revision: str, differences: list) -> dict:
    """policy.json schedule -> sor.fees.v1 schedule. Everything the flat native format cannot say is recorded."""
    sid = s["schedule_id"]

    def ppm(name: str, divisor: int, what: str) -> int:
        c = _component(s, name)
        rate = c.get("rate_ppm", 0)
        if rate % divisor:
            raise AdapterError("UNSUPPORTED", "%s: %s rate %d ppm is not expressible in the native %s" % (sid, name, rate, what))
        return rate // divisor

    def sides(name: str) -> list:
        return _component(s, name).get("sides", [])

    brokerage = _component(s, "brokerage")
    stt, stamp, dp, gst = _component(s, "stt"), _component(s, "stamp_duty"), _component(s, "dp_charges"), _component(s, "gst")
    if stt.get("rounding") != "half_up_paise":
        differences.append("%s: stt is rounded %s in the policy; the router rounds every component half-up to the paise" % (sid, stt.get("rounding")))
    if "dp_charges" in gst.get("base", []):
        differences.append("%s: policy GST base includes dp_charges; the router's GST base is brokerage + exchange_txn + sebi only" % sid)
    if sides("stamp_duty") != ["BUY"] or sides("dp_charges") != ["SELL"]:
        raise AdapterError("UNSUPPORTED", "%s: the router only models stamp duty on BUY and DP charges on SELL" % sid)
    return {
        "schedule_id": sid, "version": revision, "broker": s["broker"], "venue": s["exchange"], "segment": "EQ_CASH", "product": "CNC",
        "effective_from": s["effective_from"], "effective_to": s["effective_to"] or "",
        "brokerage_flat_paise": 0, "brokerage_bps": ppm("brokerage", 100, "bps"), "brokerage_cap_paise": brokerage.get("cap_paise", 0),
        "stt_bps_buy": ppm("stt", 100, "bps") if "BUY" in sides("stt") else 0,
        "stt_bps_sell": ppm("stt", 100, "bps") if "SELL" in sides("stt") else 0,
        "exchange_txn_per_100k": _component(s, "exchange_txn").get("rate_ppm", 0) * 10,      # native unit: parts per 10,000,000
        "sebi_per_crore_paise": _component(s, "sebi_fee").get("rate_ppm", 0) * 1000,         # native unit: paise per 10^9 paise
        "stamp_duty_bps_buy": ppm("stamp_duty", 10, "1/100000 scale"), "stamp_duty_bps_buy_scale_10": True,
        "gst_bps": ppm("gst", 100, "bps"), "dp_charge_sell_paise": dp.get("flat_paise", 0),
        "source": "flagship scenario policy.json fees %s" % revision, "observed_at_utc": s["effective_from"] + "T00:00:00Z",
    }


def project(_req: dict) -> dict:
    """Write the request-independent native inputs (fees from policy.json, health from the component fixture)."""
    sc = lib.Scenario()
    policy = sc.json("policy.json")
    rd = lib.run_dir(NAME)
    base = rd / "base"
    base.mkdir(exist_ok=True)
    differences: list = []
    revision = policy["fees"]["revision"]
    schedules = [_fee_schedule(s, revision, differences) for s in policy["fees"]["schedules"]
                 if s["segment"] == "CASH" and s["product"] == "DELIVERY"]
    stamp = sc.clock_start
    (base / "fees.json").write_text(json.dumps({"schema_version": "sor.fees.v1", "generated_at_utc": stamp, "synthetic": True,
                                                "schedules": schedules}, indent=1, sort_keys=True) + "\n")
    health_src = lib.build_dir(NAME) / "src" / "fixtures" / "health.json"
    if not health_src.exists():
        raise AdapterError("NOT_BUILT", "component source copy missing (run the `build` op)")
    health = json.loads(health_src.read_text("utf-8"))
    if health.get("schema_version") != "sor.health.v1":
        raise AdapterError("CONTRACT_MISMATCH", "component health fixture is %r, expected sor.health.v1" % health.get("schema_version"))
    (base / "health.json").write_text(json.dumps(health, indent=1, sort_keys=True) + "\n")
    accounts = {a["account_ref"]: a["broker"] for a in sc.json("accounts.json")["accounts"]}
    projection = {
        "scenario_manifest_hash": sc.manifest_hash,
        "account_ref_to_native": {ref: {"account_alias": ref, "account_id": ref, "broker": broker} for ref, broker in sorted(accounts.items())},
        "listing_to_native": {l["listing_id"]: {"venue": l["exchange"], "symbol": l["symbol"], "segment": "EQ_CASH"}
                              for l in sc.listings() if l["segment"] == "CASH"},
        "fee_schedule_ids": sorted(s["schedule_id"] for s in schedules),
        "fee_differences": differences,
        "health_basis": HEALTH_BASIS,
        "request_defaults": {"max_quote_age_ms": policy["risk"]["max_quote_age_ms"], "min_health_score_bps": 0,
                             "account_rate_limit_per_second": policy["rate_limits"]["orders_per_second_per_account"]},
        "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(base.glob("*.json"))},
    }
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- private short-lived server

def _free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class _Server:
    """One private `sor serve` over one fixtures directory; always stopped on exit."""

    def __init__(self, fixtures: pathlib.Path, journal: pathlib.Path):
        self.fixtures, self.journal = fixtures, journal
        self.proc = None
        self.base = ""

    def __enter__(self) -> "_Server":
        if not _bin().exists():
            raise AdapterError("NOT_BUILT", "sor binary missing (run the `build` op)")
        last = ""
        for _attempt in range(3):   # the ephemeral port can be taken between probing and binding
            port = _free_port()
            env = lib.clean_env({"SOR_FIXTURES_DIR": str(self.fixtures), "SOR_JOURNAL_PATH": str(self.journal),
                                 "SOR_BIND_ADDR": "127.0.0.1:%d" % port})
            log = open(self.fixtures.parent / "serve.log", "ab")
            self.proc = subprocess.Popen([str(_bin()), "serve"], env=env, cwd=str(self.fixtures.parent), stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=log)
            log.close()
            self.base = "http://127.0.0.1:%d" % port
            deadline = time.time() + 5.0
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    last = (self.fixtures.parent / "serve.log").read_text("utf-8", "replace")[-600:]
                    break
                try:
                    status, body = lib.http_json("GET", self.base + "/healthz", timeout=1.0)
                    if status == 200 and isinstance(body, dict):
                        if body.get("schema_version") != "sor.v1":
                            raise AdapterError("CONTRACT_MISMATCH", "native healthz schema_version %r, expected sor.v1" % body.get("schema_version"), body)
                        self.health = body
                        return self
                except AdapterError as e:
                    if e.code == "CONTRACT_MISMATCH":
                        self.__exit__(None, None, None)
                        raise
                time.sleep(0.004)
            self.__exit__(None, None, None)
        raise AdapterError("NATIVE_ERROR", "sor serve did not start", {"log": last})

    def __exit__(self, *_exc) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


# ----------------------------------------------------------------------------- route

def _need(d: dict, key: str, typ, where: str):
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, typ):
        raise AdapterError("INVALID_INPUT", "%s.%s is required (%s)" % (where, key, getattr(typ, "__name__", "value")))
    return v


def _lcm(a: int, b: int) -> int:
    import math
    return a * b // math.gcd(a, b)


def route(req: dict) -> dict:
    as_of = _need(req, "as_of", str, "request")
    lib.parse_utc(as_of)
    order = _need(req, "order", dict, "request")
    refs = _need(order, "account_refs", list, "order")
    side, qty, limit = _need(order, "side", str, "order"), _need(order, "quantity", int, "order"), _need(order, "limit_paise", int, "order")
    security = _need(order, "security", dict, "order")
    symbol, isin = _need(security, "symbol", str, "order.security"), _need(security, "isin", str, "order.security")
    snapshots, funds = _need(req, "snapshots", list, "request"), _need(req, "funds", list, "request")
    if not refs or len(set(refs)) != len(refs) or not all(isinstance(r, str) and r for r in refs):
        raise AdapterError("INVALID_INPUT", "order.account_refs must be a non-empty list of distinct account refs")
    if side not in ("BUY", "SELL") or qty <= 0 or limit <= 0:
        raise AdapterError("INVALID_INPUT", "order.side must be BUY or SELL and quantity / limit_paise positive integers")

    proj = _projection()
    sc = lib.Scenario()
    policy = sc.json("policy.json")
    listings = {l["listing_id"]: l for l in sc.listings()}

    # venues: one per supplied snapshot; the listing must be this security
    venues: dict = {}
    quotes: list = []
    for snap in snapshots:
        if not isinstance(snap, dict) or snap.get("schema_version") != "platform.market_snapshot/v1":
            raise AdapterError("INVALID_INPUT", "snapshots must be platform.market_snapshot/v1 documents")
        lid = snap.get("listing_id")
        listing = listings.get(lid)
        if listing is None or lid not in proj["listing_to_native"]:
            raise AdapterError("CONTRACT_MISMATCH", "snapshot listing %r is not part of the projected scenario" % (lid,))
        if listing["isin"] != isin or listing["symbol"] != symbol:
            raise AdapterError("INVALID_INPUT", "snapshot listing %s is not the ordered security %s/%s" % (lid, symbol, isin))
        if listing["exchange"] in venues:
            raise AdapterError("INVALID_INPUT", "more than one snapshot for exchange %s" % listing["exchange"])
        venues[listing["exchange"]] = listing
        for q in _need(snap, "quotes", list, "snapshot"):
            broker = (q.get("source") or {}).get("broker")
            if not broker:
                continue    # a consolidated/unknown source cannot be joined to a broker account by the router
            quotes.append({"quote_id": "q-%s-%s-%s" % (broker, listing["exchange"].lower(), symbol.lower()), "broker": broker,
                           "venue": listing["exchange"], "symbol": symbol, "segment": "EQ_CASH",
                           "bid_price_paise": q.get("bid_paise"), "ask_price_paise": q.get("ask_paise"), "last_price_paise": q.get("last_paise"),
                           "bid_qty": q.get("bid_qty"), "ask_qty": q.get("ask_qty"),
                           "exchange_time_utc": q.get("source_time") or "", "ingested_at_utc": q.get("received_at") or "",
                           "effective_date": as_of[:10], "source": "platform.market_snapshot/v1 %s" % snap.get("snapshot_id")})
    if not venues:
        raise AdapterError("INVALID_INPUT", "at least one market snapshot is required")

    # accounts: broker and available funds from the request; a missing funds row stays unknown (null)
    fund_by_ref = {}
    for f in funds:
        if not isinstance(f, dict) or not isinstance(f.get("account_ref"), str):
            raise AdapterError("INVALID_INPUT", "funds rows must be {account_ref, broker, available_paise}")
        fund_by_ref[f["account_ref"]] = f
    accounts = []
    rate = policy["rate_limits"]["orders_per_second_per_account"]
    for ref in refs:
        known = proj["account_ref_to_native"].get(ref)
        if known is None:
            raise AdapterError("CONTRACT_MISMATCH", "account_ref %r is not part of the projected scenario" % ref)
        f = fund_by_ref.get(ref)
        if f is not None and f.get("broker") != known["broker"]:
            raise AdapterError("INVALID_INPUT", "funds row for %s names broker %r, the scenario account is %s" % (ref, f.get("broker"), known["broker"]))
        avail = f.get("available_paise") if f is not None else None
        if avail is not None and (isinstance(avail, bool) or not isinstance(avail, int)):
            raise AdapterError("INVALID_INPUT", "funds.available_paise must be integer paise or null")
        accounts.append({"account_id": known["account_id"], "account_alias": known["account_alias"], "broker": known["broker"],
                         "status": "ACTIVE", "entitlement_verified": True, "static_ip_configured": True,
                         "supported_modes": ["fixture", "paper"], "supported_segments": ["EQ_CASH"], "supported_venues": ["NSE", "BSE"],
                         "supported_products": ["CNC"], "supported_order_types": ["LIMIT"],
                         "available_margin_paise": avail, "margin_observed_at_utc": as_of, "margin_ingested_at_utc": as_of,
                         "margin_source": "flagship funds snapshot", "effective_date": as_of[:10],
                         "rate_limit": {"window_seconds": 1, "max_orders_per_window": rate, "current_count": 0}})

    # The native request carries ONE lot size and tick for all venues, but the scenario listings differ per
    # exchange (NSE lot 1 / tick 5, BSE lot 5 / tick 10). Venues whose own lot or tick the order violates are
    # excluded by the adapter (reported with origin "adapter"); the rest go to the router with the common multiple.
    excluded: dict = {}
    allowed: list = []
    for ex in sorted(venues):
        l = venues[ex]
        why = []
        if qty % l["lot_size"]:
            why.append({"code": "LOT_SIZE_INVALID", "origin": "adapter",
                        "message": "quantity %d is not a multiple of the %s lot size %d" % (qty, ex, l["lot_size"])})
        if limit % l["tick_paise"]:
            why.append({"code": "PRICE_TICK_INVALID", "origin": "adapter",
                        "message": "limit %d paise is not aligned to the %s tick %d paise" % (limit, ex, l["tick_paise"])})
        if why:
            excluded[ex] = why
        else:
            allowed.append(ex)

    native_request = None
    decision = None
    call_dir = None
    if allowed:
        lot = tick = 1
        for ex in allowed:
            lot, tick = _lcm(lot, venues[ex]["lot_size"]), _lcm(tick, venues[ex]["tick_paise"])
        key = canon.hash_value(req).split(":")[1][:20]
        native_request = {
            "schema_version": "sor.v1", "request_id": "req-" + key, "correlation_id": "corr-" + key, "client_order_id": "preview-" + key,
            "execution_mode": lib.mode(),
            "instrument": {"symbol": symbol, "isin": isin, "segment": "EQ_CASH", "allowed_venues": allowed, "lot_size": lot, "tick_size_paise": tick},
            "side": side, "quantity": qty, "order_type": "LIMIT", "product": "CNC", "limit_price_paise": limit,
            "evaluation_time_utc": as_of, "max_quote_age_ms": policy["risk"]["max_quote_age_ms"], "min_health_score_bps": 0,
            "policy_id": "balanced_v1"}
        rd = lib.run_dir(NAME)
        call_dir = rd / "calls" / key
        fx = call_dir / "fixtures"
        fx.mkdir(parents=True, exist_ok=True)
        with open(call_dir / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)      # identical concurrent requests share a directory
            for name in ("fees.json", "health.json"):
                (fx / name).write_bytes((rd / "base" / name).read_bytes())
            (fx / "accounts.json").write_text(json.dumps({"schema_version": "sor.accounts.v1", "generated_at_utc": as_of, "synthetic": True,
                                                          "accounts": accounts}, indent=1, sort_keys=True) + "\n")
            (fx / "quotes.json").write_text(json.dumps({"schema_version": "sor.quotes.v1", "generated_at_utc": as_of, "synthetic": True,
                                                        "quotes": quotes}, indent=1, sort_keys=True) + "\n")
            (call_dir / "request.json").write_text(json.dumps(native_request, indent=1, sort_keys=True) + "\n")
            with _Server(fx, call_dir / "journal.jsonl") as srv:
                status, decision = lib.http_json("POST", srv.base + ROUTE_PATH, native_request, timeout=5.0)
        if not isinstance(decision, dict) or decision.get("schema_version") != "sor.v1":
            raise AdapterError("CONTRACT_MISMATCH", "native route response is not a sor.v1 decision (HTTP %s)" % status,
                               {"status": status, "body": decision if isinstance(decision, (dict, str)) else None})
        if decision.get("status") == "REJECTED" or status != 200:
            code = decision.get("error_code")
            raise AdapterError(REJECT_CODES.get(code, "NATIVE_ERROR"), "router rejected the request: %s" % "; ".join(decision.get("rationale") or []),
                               {"native_code": code, "native_status": status, "decision": decision})
        if decision.get("status") not in ("ROUTED", "NO_ROUTE"):
            raise AdapterError("CONTRACT_MISMATCH", "unknown native status %r" % decision.get("status"), decision)

    alias_to_ref = {v["account_alias"]: ref for ref, v in proj["account_ref_to_native"].items()}

    def ident(row: dict) -> tuple:
        ref = alias_to_ref.get(row.get("account_alias"))
        if ref is None or ref not in refs or row.get("venue") not in venues:
            raise AdapterError("CONTRACT_MISMATCH", "native candidate %r is not in the id mapping" % ((row.get("broker"), row.get("account_alias"), row.get("venue")),), row)
        return ref, row["venue"]

    health = {b["broker"]: b for b in json.loads((lib.run_dir(NAME) / "base" / "health.json").read_text("utf-8"))["brokers"]}
    ranked: list = []
    seen = set()
    for cand in (decision or {}).get("ranked_candidates") or []:
        ref, ex = ident(cand)
        s = cand["score"]
        fb = s["fee_breakdown"]
        h = health.get(cand["broker"], {})
        ranked.append({"broker": cand["broker"], "exchange": ex, "listing_id": venues[ex]["listing_id"], "account_ref": ref, "eligible": True,
                       "rank": cand["rank"], "reasons": [],
                       "score_evidence": {
                           "total_score": s["total_score"], "cost_score": s["cost_score"], "spread_score": s["spread_score"],
                           "latency_score": s["latency_score"], "margin_score": s["margin_score"], "health_score": s["health_score"],
                           "weights_bps": s["weights"], "reference_price_paise": s["reference_price_paise"],
                           "estimated_fees_paise": s["estimated_fees_paise"], "estimated_all_in_paise": s["estimated_all_in_paise"],
                           "fee_schedule_id": fb["schedule_id"], "fee_schedule_version": fb["schedule_version"],
                           "fee_breakdown_paise": {k[:-6]: v for k, v in fb.items() if k.endswith("_paise")},
                           "fee_model": "router-internal (not the trading-tax-cost-engine)",
                           "spread_bps": s["spread_bps"], "quote_age_ms": s["quote_age_ms"],
                           "required_margin_paise": s["required_margin_paise"], "available_margin_paise": s["available_margin_paise"],
                           "tie_break_key": s["tie_break_key"],
                           "broker_health": {"status": h.get("status"), "success_rate_bps": s["health_success_bps"],
                                             "p95_latency_ms": s["p95_latency_ms"], "basis": HEALTH_BASIS}}})
        seen.add((ref, ex))
    for row in (decision or {}).get("eligibility_decisions") or []:
        ref, ex = ident(row)
        if (ref, ex) in seen:
            if not row.get("eligible"):
                raise AdapterError("CONTRACT_MISMATCH", "native ranked an ineligible candidate", row)
            continue
        if row.get("eligible"):
            raise AdapterError("CONTRACT_MISMATCH", "native eligible candidate missing from ranked_candidates", row)
        codes, msgs = row.get("rejection_codes") or [], row.get("reasons") or []
        ranked.append({"broker": row["broker"], "exchange": ex, "listing_id": venues[ex]["listing_id"], "account_ref": ref, "eligible": False,
                       "rank": None, "score_evidence": None,
                       "reasons": [{"code": c, "origin": "native", "message": m} for c, m in zip(codes, msgs)]})
        seen.add((ref, ex))
    for ex, why in sorted(excluded.items()):
        for ref in refs:
            ranked.append({"broker": proj["account_ref_to_native"][ref]["broker"], "exchange": ex, "listing_id": venues[ex]["listing_id"],
                           "account_ref": ref, "eligible": False, "rank": None, "score_evidence": None, "reasons": why})

    selected = None
    status_out = "NO_ROUTE"
    rationale = list((decision or {}).get("rationale") or [])
    if decision and decision["status"] == "ROUTED":
        sel = decision.get("selected_route") or {}
        ref, ex = ident(sel)
        top = ranked[0]
        if (top["account_ref"], top["exchange"]) != (ref, ex) or top["rank"] != 1:
            raise AdapterError("CONTRACT_MISMATCH", "native selected_route is not ranked first", sel)
        selected = {"broker": sel["broker"], "exchange": ex, "listing_id": venues[ex]["listing_id"], "account_ref": ref}
        status_out = "ROUTED"
    for ex, why in sorted(excluded.items()):
        rationale.append("Adapter excluded %s before routing: %s" % (ex, "; ".join(w["message"] for w in why)))
    if decision is None:
        rationale.insert(0, "No venue accepts this quantity and limit price; the router was not called.")
    result = {"status": status_out, "selected": selected, "ranked": ranked, "rationale": rationale, "as_of": as_of,
              "no_route_code": (decision or {}).get("error_code") if status_out == "NO_ROUTE" and decision else
                               ("ADAPTER_NO_VENUE" if decision is None else None),
              "decision_only": True,
              "native": {"decision": decision, "request": native_request,
                         "call_dir": str(call_dir.relative_to(lib.run_dir(NAME))) if call_dir else None}}
    return result


# ----------------------------------------------------------------------------- required ops

def _base_server_health() -> dict:
    """A real native call: start a private server over the projected base files (no accounts, no quotes)."""
    _projection()
    rd = lib.run_dir(NAME)
    d = rd / "calls" / "_health"
    fx = d / "fixtures"
    fx.mkdir(parents=True, exist_ok=True)
    with open(d / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in ("fees.json", "health.json"):
            (fx / name).write_bytes((rd / "base" / name).read_bytes())
        (fx / "accounts.json").write_text(json.dumps({"schema_version": "sor.accounts.v1", "synthetic": True, "accounts": []}))
        (fx / "quotes.json").write_text(json.dumps({"schema_version": "sor.quotes.v1", "synthetic": True, "quotes": []}))
        with _Server(fx, d / "journal.jsonl") as srv:
            body = dict(srv.health)
    body.pop("timestamp_utc", None)    # wall clock
    return body


def health(_req: dict) -> dict:
    body = _base_server_health()
    ok = body.get("status") == "ok" and body.get("live_execution_enabled") is False and body.get("fees_count") == len(_projection()["fee_schedule_ids"])
    return {"status": "ok" if ok else "degraded", "native": body}


def capabilities(_req: dict) -> dict:
    body = _base_server_health()
    return {"reads": ["route"], "writes": [], "segments": ["CASH"], "products": ["DELIVERY"], "order_types": ["LIMIT"],
            "native_paths_used": ["GET /healthz", "POST " + ROUTE_PATH],
            "side_effects": ["each route appends its decision to a per-call journal under the run dir"],
            "native": {"schema_version": body.get("schema_version"), "live_execution_enabled": body.get("live_execution_enabled")}}


def selftest(_req: dict) -> dict:
    sc = lib.Scenario()
    listing = next(l for l in sc.listings() if l["listing_id"] == "fixture:NSE:CASH:EQ:FIXCO")
    acct = next(a for a in sc.json("accounts.json")["accounts"] if a["account_ref"] == "acct_zerodha_main")
    as_of = sc.clock_start
    snap = {"schema_version": "platform.market_snapshot/v1", "snapshot_id": "snap_selftest", "mode": "fixture", "listing_id": listing["listing_id"],
            "as_of": as_of, "data_rights": "synthetic", "source_checksum": None,
            "quotes": [{"source": {"component": "selftest", "broker": "zerodha", "native_schema": None}, "bid_paise": 12340, "ask_paise": 12345,
                        "bid_qty": 10, "ask_qty": 10, "last_paise": 12345, "source_time": as_of, "received_at": as_of,
                        "exchange_sequence": None, "age_ms": 0, "quality": "fresh"}]}
    r = route({"as_of": as_of, "order": {"account_refs": [acct["account_ref"]], "side": "BUY", "quantity": 1, "limit_paise": 12345,
                                         "security": {"isin": listing["isin"], "symbol": listing["symbol"]}},
               "snapshots": [snap], "funds": [{"account_ref": acct["account_ref"], "broker": acct["broker"], "available_paise": acct["opening_cash_paise"]}]})
    return {"status": r["status"], "selected": r["selected"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "route": route,
                    "selftest": selftest}, NATIVE, "adapter.smart-order-router/v1")

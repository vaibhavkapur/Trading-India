#!/usr/bin/env python3
"""Adapter: multi-broker-trading-gateway (#1) — dispatch and receipt evidence of the paper execution path.

The gateway runs in one of its two offline modes (`fixture` or `paper`: synthetic in-process broker adapter,
no network). Its synthetic adapter acknowledges a dispatch immediately and never fills; execution progress
enters only through POST /v1/fixture/reports, which carries a cumulative quantity and state but no price and
no execution id. This component is therefore receipt evidence only.

The gateway compares report timestamps with the host wall clock, so `report.as_of` (scenario time) is
translated with lib.ClockMap; the per-order anchor is persisted under the run dir.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import pathlib
import re
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "multi-broker-trading-gateway"
NATIVE = ["mbtg event version 1", "mbtg intent version 1", "mbtg report version 1", "mbtg catalog version 1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "CONFLICT": "CONFLICT", "NOT_FOUND": "NOT_FOUND", "RATE_LIMITED": "UNAVAILABLE",
                "SOURCE_UNAVAILABLE": "UNAVAILABLE", "UNKNOWN_OUTCOME": "NATIVE_ERROR"}
STATE = {"UNKNOWN": "UNKNOWN", "ACCEPTED": "SUBMITTED", "PARTIAL": "PARTIALLY_FILLED", "FILLED": "FILLED",
         "CANCELLED": "CANCELLED", "CANCEL_REQUESTED": "CANCEL_PENDING", "REJECTED": "REJECTED"}
REPORT_STATE = {"SUBMITTED": "ACCEPTED", "PARTIALLY_FILLED": "PARTIAL", "FILLED": "FILLED", "CANCELLED": "CANCELLED",
                "REJECTED": "REJECTED", "ACCEPTED": "ACCEPTED", "PARTIAL": "PARTIAL"}
OFFLINE_MODES = ("fixture", "paper")  # cmd/gateway/main.go: these two never construct a remote adapter
NATIVE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
LISTING = re.compile(r"^[a-z][a-z0-9_]*:(NSE|BSE):(CASH|FO):[A-Z0-9]{1,6}:([A-Z0-9][A-Z0-9._-]{0,63})$")
PAGE = 64


# ----------------------------------------------------------------------------- build / project

def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "gateway"


def _state_dir() -> pathlib.Path:
    return lib.run_dir(NAME) / "state"


def _mode() -> str:
    m = lib.mode()
    if m not in OFFLINE_MODES:  # lib.mode() already guarantees this; kept as a second lock on sandbox/live_read_only
        raise AdapterError("DENIED", "the gateway is only ever started in an offline mode, not %r" % m)
    return m


def _env() -> dict:
    # clean_env drops BROKER_ACCESS_CONFIRMED, SANDBOX_CATALOG, GATEWAY_DATABASE_URL and every broker token.
    return lib.clean_env({"TRADING_MODE": _mode(), "GATEWAY_ADDR": "127.0.0.1:%d" % lib.port(NAME), "GATEWAY_STATE_DIR": str(_state_dir())})


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/gateway", _bin())  # vendored modules
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin()),
            "catalog_sha256": lib.file_sha256(src / "fixtures" / "catalog.json")}


def project(_req: dict) -> dict:
    """The offline catalog is compiled in; verify it against the scenario execution catalog and record the id mapping."""
    f = lib.build_dir(NAME) / "src" / "fixtures" / "catalog.json"
    if not f.exists() or not _bin().exists():
        raise AdapterError("NOT_BUILT", "multi-broker-trading-gateway is not built (run the `build` op)")
    cat = json.loads(f.read_text("utf-8"))
    if cat.get("version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native catalog version %r (adapter is written for 1)" % cat.get("version"))
    sc = lib.Scenario()
    day = sc.manifest["market_date"]
    if not (cat["effective_from"] <= day <= cat["effective_until"]):
        raise AdapterError("CONTRACT_MISMATCH", "scenario market date %s is outside the compiled-in catalog window" % day, cat)
    native = {i["id"]: i for i in cat["instruments"]}
    executable = {s["isin"] for s in sc.json("instruments.json")["securities"] if s.get("execution_catalog")}
    mapping = {}
    for l in sc.listings(day):
        if l["isin"] not in executable:
            continue
        nid = "%s:%s:%s" % (l["exchange"], l["segment"], l["symbol"])
        n = native.get(nid)
        if n is None or (n["lot_units"], n["tick_paise"]) != (l["lot_size"], l["tick_paise"]):
            raise AdapterError("CONTRACT_MISMATCH", "scenario listing %s does not match compiled-in gateway instrument %s" % (l["listing_id"], nid),
                               {"native": n, "scenario": {"lot_size": l["lot_size"], "tick_paise": l["tick_paise"]}})
        mapping[l["listing_id"]] = {"native_instrument": nid, "lot_units": n["lot_units"], "tick_paise": n["tick_paise"],
                                    "brokers": sorted(n["tokens"])}
    if sorted(m["native_instrument"] for m in mapping.values()) != sorted(native):
        raise AdapterError("CONTRACT_MISMATCH", "compiled-in gateway catalog and scenario execution catalog differ", sorted(native))
    projection = {"scenario_manifest_hash": sc.manifest_hash, "listing_to_native": mapping, "native_account": cat["account"],
                  "max_quantity": cat["max_quantity"], "effective_date": day, "state_dir": "state",
                  "input_files": {"fixtures/catalog.json (compiled in)": lib.file_sha256(f)}}
    (lib.run_dir(NAME) / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- daemon

def start(_req: dict) -> dict:
    if not _bin().exists():
        raise AdapterError("NOT_BUILT", "multi-broker-trading-gateway is not built (run the `build` op)")
    _projection()
    info = lib.start_daemon(NAME, [_bin(), "serve"], env=_env(), cwd=lib.run_dir(NAME),
                            health_url="http://127.0.0.1:%d/health" % lib.port(NAME), extra={"port": lib.port(NAME), "mode": _mode()})
    if info.get("mode") != _mode():
        raise AdapterError("CONFLICT", "gateway daemon is running in mode %r but the platform mode is %r; stop it first" % (info.get("mode"), _mode()))
    return {"running": True, "pid": info["pid"], "port": lib.port(NAME), "mode": info["mode"],
            "journal": str(_state_dir() / _mode() / "journal.jsonl")}


def stop(_req: dict) -> dict:
    return {"stopped": lib.stop_daemon(NAME)}


def reset(_req: dict) -> dict:
    """Stop the daemon and delete its journal and the clock anchors (fixture state only). The daemon is left stopped."""
    stopped = lib.stop_daemon(NAME)
    removed = []
    if _state_dir().exists():
        shutil.rmtree(_state_dir())
        removed.append("state")
    for name in ("clock_anchors.json",):
        p = lib.run_dir(NAME) / name
        if p.exists():
            p.unlink()
            removed.append(name)
    return {"stopped": stopped, "removed": removed}


def _http(method: str, path: str, body=None) -> tuple:
    info = lib.daemon_info(NAME)
    if info is None:
        raise AdapterError("UNAVAILABLE", "multi-broker-trading-gateway daemon is not running (use the `start` op)")
    if info.get("mode") != _mode():
        raise AdapterError("CONFLICT", "gateway daemon runs in mode %r, platform mode is %r" % (info.get("mode"), _mode()))
    return lib.http_json(method, "http://127.0.0.1:%d%s" % (lib.port(NAME), path), body,
                         headers={"X-Gateway-Version": "1"} if method == "POST" else None)


def _native(method: str, path: str, body=None):
    status, out = _http(method, path, body)
    if status != 200:
        code = out.get("error") if isinstance(out, dict) else None
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "gateway %s %s -> %s %s" % (method, path, status, code),
                           {"native_code": code, "native_status": status, "event": out.get("event") if isinstance(out, dict) else None})
    return out


def _check_event(e) -> dict:
    if not isinstance(e, dict) or e.get("version") != 1 or not isinstance(e.get("order"), dict):
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native event version %r (adapter is written for 1)"
                           % (e.get("version") if isinstance(e, dict) else e), e)
    if e["order"].get("state") not in STATE:
        raise AdapterError("CONTRACT_MISMATCH", "unknown native order state %r" % e["order"].get("state"), e)
    if e.get("mode") != _mode():
        raise AdapterError("CONTRACT_MISMATCH", "native event mode %r differs from the platform mode %r" % (e.get("mode"), _mode()), e)
    return e


def _listing_of(native_instrument: str) -> str:
    for lid, m in _projection()["listing_to_native"].items():
        if m["native_instrument"] == native_instrument:
            return lid
    raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected scenario" % native_instrument)


def _normal(e: dict) -> dict:
    """One native Event as a flat receipt row. Timestamps are the gateway's host wall clock, not scenario time."""
    o, c = e["order"], e["command"]
    intent = c["intent"]
    return {"cursor": e["cursor"], "source": e["source"], "action": c["action"], "client_id": c["client_id"],
            "order_client_id": o["intent"]["client_id"], "order_id": o["order_id"], "broker_order_id": o.get("broker_order_id") or None,
            "state": STATE[o["state"]], "native_state": o["state"], "filled_quantity": o.get("filled_quantity"),
            "listing_id": _listing_of(intent["instrument"]), "broker": intent["broker"], "side": intent["side"],
            "quantity": intent["quantity"], "limit_paise": intent["price_paise"], "error": e.get("error") or None,
            "wall_observed_at": o.get("observed_at") if o.get("broker_order_id") else None, "wall_ingested_at": e["ingested_at"],
            "native": e}


def _id(req: dict, name: str) -> str:
    v = req.get(name)
    if not isinstance(v, str) or not NATIVE_ID.match(v):
        raise AdapterError("INVALID_INPUT", "%s must match the gateway identifier pattern ^[A-Za-z0-9_-]{1,40}$, got %r" % (name, v))
    return v


def _int(req: dict, name: str, minimum: int = 0) -> int:
    v = req.get(name)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise AdapterError("INVALID_INPUT", "%s must be an integer >= %d, got %r" % (name, minimum, v))
    return v


# ----------------------------------------------------------------------------- clock translation

@contextlib.contextmanager
def _anchors():
    f = lib.run_dir(NAME) / "clock_anchors.json"
    with open(lib.run_dir(NAME) / "clock_anchors.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(f.read_text("utf-8")) if f.exists() else {}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
            tmp.replace(f)


def _clock(order_id: str, as_of: str) -> lib.ClockMap:
    """Per-order mapping, anchored when the order's first report arrives: that report's as_of maps to 'now' on the wall
    clock (always later than the synthetic ack), later reports keep their exact distance from it."""
    lib.parse_utc(as_of)
    with _anchors() as data:
        a = data.get(order_id)
        if a is None:
            now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=1)
            a = data[order_id] = {"scenario_anchor": as_of, "wall_anchor": lib.format_utc(now, millis=True)}
    return lib.ClockMap(a["scenario_anchor"], lib.parse_utc(a["wall_anchor"]))


# ----------------------------------------------------------------------------- ops

def dispatch(req: dict) -> dict:
    proj = _projection()
    client = _id(req, "client_id")
    listing = req.get("listing_id")
    m = LISTING.match(listing) if isinstance(listing, str) else None
    if not m:
        raise AdapterError("INVALID_INPUT", "listing_id must be a platform listing id, got %r" % (listing,))
    mapped = proj["listing_to_native"].get(listing)
    # A listing outside the mapping is offered under its derived catalog id so that the rejection is the gateway's own.
    instrument = mapped["native_instrument"] if mapped else "%s:%s:%s" % (m.group(1), m.group(2), m.group(3))
    if req.get("side") not in ("BUY", "SELL") or not isinstance(req.get("broker"), str):
        raise AdapterError("INVALID_INPUT", "side must be BUY or SELL and broker a string")
    account = req.get("account", proj["native_account"])
    if not isinstance(account, str):
        raise AdapterError("INVALID_INPUT", "account must be a string")
    intent = {"version": 1, "client_id": client, "account": account, "broker": req["broker"], "instrument": instrument,
              "side": req["side"], "quantity": _int(req, "quantity"), "price_paise": _int(req, "limit_paise"), "product": "DELIVERY"}
    e = _check_event(_native("POST", "/v1/orders", intent))
    if mapped is None:
        raise AdapterError("CONTRACT_MISMATCH", "gateway accepted instrument %s which is not in the projected mapping" % instrument, e)
    row = _normal(e)
    return {"order_id": row["order_id"], "broker_order_id": row["broker_order_id"], "state": row["state"],
            "native_state": row["native_state"], "cursor": row["cursor"], "native": e}


def report(req: dict) -> dict:
    order_id = _id(req, "order_id")
    broker_order_id = _id(req, "broker_order_id")
    state = REPORT_STATE.get(req.get("state"))
    if state is None:
        raise AdapterError("INVALID_INPUT", "state must be one of %s, got %r" % (sorted(REPORT_STATE), req.get("state")))
    filled = _int(req, "filled_quantity")
    before = _check_event(_native("GET", "/v1/orders/%s" % order_id))
    clock = _clock(order_id, req.get("as_of"))
    body = {"version": 1, "order_id": order_id, "broker_order_id": broker_order_id, "state": state, "filled_quantity": filled,
            "observed_at": clock.to_wall(req["as_of"])}
    after = _check_event(_native("POST", "/v1/fixture/reports", body))
    accepted = after["cursor"] > before["cursor"]
    row = _normal(after)
    return {"accepted": accepted, "cursor": after["cursor"], "state": row["state"], "native_state": row["native_state"],
            "filled_quantity": row["filled_quantity"],
            "ignored_reason": None if accepted else "gateway returned HTTP 200 without a new event: the report was stale, duplicate, regressive or the order is terminal",
            "native": {"event": after, "sent_observed_at": body["observed_at"], "previous_cursor": before["cursor"]},
            "_evidence": clock.evidence()}


def cancel(req: dict) -> dict:
    order_id = _id(req, "order_id")
    e = _check_event(_native("POST", "/v1/orders/%s/cancel" % order_id, {"version": 1, "client_id": _id(req, "client_id")}))
    row = _normal(e)
    return {"order_id": row["order_id"], "state": row["state"], "native_state": row["native_state"],
            "filled_quantity": row["filled_quantity"], "cursor": row["cursor"], "native": e}


def events(req: dict) -> dict:
    after = _int(req, "after") if "after" in req else 0
    limit = _int(req, "limit", 1) if "limit" in req else 512
    out, cursor = [], after
    while len(out) < limit:
        page = _native("GET", "/v1/events?after=%d" % cursor)
        if not isinstance(page, list):
            raise AdapterError("CONTRACT_MISMATCH", "gateway /v1/events did not return a list", page)
        for e in page[:limit - len(out)]:
            _check_event(e)
            if e["cursor"] != cursor + 1:
                raise AdapterError("CONTRACT_MISMATCH", "gateway cursor is not dense: expected %d, got %d" % (cursor + 1, e["cursor"]), e)
            out.append(_normal(e))
            cursor = e["cursor"]
        if len(page) < PAGE:
            break
    head = _native("GET", "/health").get("event_cursor")
    return {"events": out, "next": cursor, "end": cursor == head}


def get_order(req: dict) -> dict:
    return {"order": _normal(_check_event(_native("GET", "/v1/orders/%s" % _id(req, "order_id"))))}


def health(_req: dict) -> dict:
    body = _native("GET", "/health")
    if body.get("version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native health version %r" % body.get("version"), body)
    ok = (body.get("journal_healthy") is True and body.get("mode") == _mode() and body.get("catalog_current") is True
          and body.get("provider_requests") == 0 and body.get("unknown") == 0)
    native = {k: v for k, v in body.items() if k not in ("total_request_us",)}
    return {"status": "ok" if ok else "degraded", "native": native}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    caps = _native("GET", "/v1/capabilities")
    for c in caps:
        if c.get("version") != 1 or c.get("place_modify_cancel") != "simulated" or c.get("mode") not in OFFLINE_MODES:
            raise AdapterError("CONTRACT_MISMATCH", "gateway reports a non-simulated order capability", c)
    return {"reads": ["events", "get_order"], "writes": ["dispatch", "report", "cancel"], "listings": sorted(proj["listing_to_native"]),
            "brokers": sorted(c["broker"] for c in caps), "native_account": proj["native_account"], "max_quantity": proj["max_quantity"],
            "native": caps}


def selftest(_req: dict) -> dict:
    h = health({})
    caps = capabilities({})
    return {"health": h["status"], "mode": h["native"]["mode"], "provider_requests": h["native"]["provider_requests"],
            "instrument_count": h["native"]["instrument_count"], "simulated_brokers": caps["brokers"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "reset": reset, "health": health,
                    "capabilities": capabilities, "selftest": selftest, "dispatch": dispatch, "report": report, "cancel": cancel,
                    "events": events, "get_order": get_order}, NATIVE, "adapter.trading-gateway/v1")

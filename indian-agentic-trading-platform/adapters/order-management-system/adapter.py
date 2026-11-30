#!/usr/bin/env python3
"""Adapter: order-management-system (#4) — order lifecycle authority of the paper execution path.

The OMS is driven over its loopback HTTP API (`oms serve`) with a private SQLite database under the run dir.
Only three native writes are used: POST /api/v1/commands (place, cancel) and POST /api/v1/evidence.

Honesty notes (see adapter.json known_gaps):
- `oms serve` always runs an in-process worker that fabricates the broker acknowledgement itself (~350 ms
  after a command). It cannot be disabled. Events caused by it carry
  broker_evidence.kind = "oms.internal_fixture_worker_ack"; evidence relayed by the coordinator carries
  "coordinator.execution_evidence".
- Coordinator evidence sequence n is sent as native sequence n * SEQ_STRIDE so that the worker's own
  acknowledgements (which take broker_sequence + 1) never collide with it.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "order-management-system"
NATIVE = ["oms schema_version 1", "oms command version 1", "oms evidence version 1", "oms catalog version 1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "CONFLICT": "CONFLICT", "NOT_FOUND": "NOT_FOUND",
                "SOURCE_UNAVAILABLE": "UNAVAILABLE", "QUEUE_FULL": "UNAVAILABLE"}
STATE = {"PENDING": "QUEUED", "OPEN": "SUBMITTED", "PARTIAL": "PARTIALLY_FILLED", "COMPLETE": "FILLED",
         "CANCELED": "CANCELLED", "REJECTED": "REJECTED", "UNKNOWN": "UNKNOWN"}
EVIDENCE_STATE = {"SUBMITTED": "OPEN", "PARTIALLY_FILLED": "PARTIAL", "FILLED": "COMPLETE", "CANCELLED": "CANCELED",
                  "REJECTED": "REJECTED", "UNKNOWN": "UNKNOWN", "OPEN": "OPEN", "PARTIAL": "PARTIAL",
                  "COMPLETE": "COMPLETE", "CANCELED": "CANCELED"}
NATIVE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CANON_ID = re.compile(r"^[a-z][a-z0-9]*_[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
LISTING = re.compile(r"^[a-z][a-z0-9_]*:(NSE|BSE):(CASH|FO):[A-Z0-9]{1,6}:([A-Z0-9][A-Z0-9._-]{0,63})$")
WORKER_ACK = re.compile(r"^ack-[0-9a-f]{32}$")
SEQ_STRIDE = 16
NATIVE_BROKERS = ["upstox", "zerodha"]  # hard-coded in the OMS (domain.go newOrder)
WORKER_KIND = "oms.internal_fixture_worker_ack"
EXTERNAL_KIND = "coordinator.execution_evidence"


# ----------------------------------------------------------------------------- build / project

def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "oms"


def _db() -> pathlib.Path:
    return lib.run_dir(NAME) / "oms.sqlite"


def _env() -> dict:
    # The OMS knows exactly one mode ("fixture", fully offline); any other value makes it exit PERMISSION_DENIED.
    return lib.clean_env({"TRADING_MODE": "fixture", "OMS_DB": str(_db()), "OMS_LISTEN": "127.0.0.1:%d" % lib.port(NAME)})


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/oms", _bin())  # vendored modules, CGO (sqlite3)
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin()),
            "catalog_sha256": lib.file_sha256(src / "fixtures" / "catalog.json")}


def _native_catalog() -> tuple:
    f = lib.build_dir(NAME) / "src" / "fixtures" / "catalog.json"
    if not f.exists() or not _bin().exists():
        raise AdapterError("NOT_BUILT", "order-management-system is not built (run the `build` op)")
    cat = json.loads(f.read_text("utf-8"))
    if cat.get("version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native catalog version %r (adapter is written for 1)" % cat.get("version"))
    return cat, lib.file_sha256(f)


def project(_req: dict) -> dict:
    """The OMS catalog is compiled in; verify that it agrees with the scenario's execution catalog and record the id mapping."""
    sc = lib.Scenario()
    cat, cat_sha = _native_catalog()
    native = {i["id"]: i for i in cat["instruments"]}
    executable = {s["isin"] for s in sc.json("instruments.json")["securities"] if s.get("execution_catalog")}
    day = sc.manifest["market_date"]
    if not (cat["effective_from"] <= day <= cat["effective_until"]):
        raise AdapterError("CONTRACT_MISMATCH", "scenario market date %s is outside the compiled-in catalog window" % day, cat)
    mapping = {}
    for l in sc.listings(day):
        if l["isin"] not in executable:
            continue
        nid = "%s:%s:%s" % (l["exchange"], l["segment"], l["symbol"])
        n = native.get(nid)
        if n is None:
            raise AdapterError("CONTRACT_MISMATCH", "scenario execution listing %s has no compiled-in OMS instrument %s" % (l["listing_id"], nid))
        if (n["lot_units"], n["tick_paise"]) != (l["lot_size"], l["tick_paise"]):
            raise AdapterError("CONTRACT_MISMATCH", "lot/tick of %s differ between scenario and compiled-in OMS catalog" % nid,
                               {"native": n, "scenario": {"lot_size": l["lot_size"], "tick_paise": l["tick_paise"]}})
        mapping[l["listing_id"]] = {"native_instrument": nid, "lot_units": n["lot_units"], "tick_paise": n["tick_paise"]}
    unmapped = sorted(set(native) - {m["native_instrument"] for m in mapping.values()})
    if unmapped or not mapping:
        raise AdapterError("CONTRACT_MISMATCH", "compiled-in OMS instruments without a scenario listing: %s" % unmapped)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "listing_to_native": mapping, "native_brokers": NATIVE_BROKERS,
                  "max_quantity": cat["max_quantity"], "effective_date": day, "sequence_stride": SEQ_STRIDE,
                  "input_files": {"fixtures/catalog.json (compiled in)": cat_sha}, "database": "oms.sqlite"}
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
        raise AdapterError("NOT_BUILT", "order-management-system is not built (run the `build` op)")
    _projection()
    info = lib.start_daemon(NAME, [_bin(), "serve"], env=_env(), cwd=lib.run_dir(NAME),
                            health_url="http://127.0.0.1:%d/api/v1/health" % lib.port(NAME), extra={"port": lib.port(NAME)})
    return {"running": True, "pid": info["pid"], "port": lib.port(NAME), "database": str(_db())}


def stop(_req: dict) -> dict:
    return {"stopped": lib.stop_daemon(NAME)}


def reset(_req: dict) -> dict:
    """Stop the daemon and delete the private database (fixture state only). The daemon is left stopped."""
    stopped = lib.stop_daemon(NAME)
    removed = []
    for p in sorted(lib.run_dir(NAME).glob("oms.sqlite*")):
        p.unlink()
        removed.append(p.name)
    return {"stopped": stopped, "removed": removed}


def _http(method: str, path: str, body=None) -> tuple:
    if lib.daemon_info(NAME) is None:
        raise AdapterError("UNAVAILABLE", "order-management-system daemon is not running (use the `start` op)")
    return lib.http_json(method, "http://127.0.0.1:%d%s" % (lib.port(NAME), path), body)


def _native(method: str, path: str, body=None):
    status, out = _http(method, path, body)
    if status != 200:
        code = out.get("error") if isinstance(out, dict) else str(out).strip()
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "OMS %s %s -> %s %s" % (method, path, status, code),
                           {"native_code": code, "native_status": status,
                            "correlation_id": out.get("correlation_id") if isinstance(out, dict) else None})
    return out


def _check_order(o) -> dict:
    if not isinstance(o, dict) or o.get("schema_version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native order schema_version %r (adapter is written for 1)"
                           % (o.get("schema_version") if isinstance(o, dict) else o), o)
    if o.get("status") not in STATE:
        raise AdapterError("CONTRACT_MISMATCH", "unknown native order status %r" % o.get("status"), o)
    return o


def _order(order_id: str) -> dict:
    for o in _native("GET", "/api/v1/orders"):
        if o.get("order_id") == order_id:
            return _check_order(o)
    raise AdapterError("NOT_FOUND", "order %s is not known to the OMS" % order_id, {"native_code": "NOT_FOUND"})


def _journal(order_id: str) -> list:
    entries = _native("GET", "/api/v1/orders/%s/events" % order_id)
    for e in entries:
        if e.get("schema_version") != 1:
            raise AdapterError("CONTRACT_MISMATCH", "unexpected native journal schema_version %r" % e.get("schema_version"), e)
    return entries


def _ack_id(request_id: str) -> str:
    return "ack-" + hashlib.sha256(request_id.encode()).hexdigest()[:32]


def _listing_of(native_instrument: str) -> str:
    for lid, m in _projection()["listing_to_native"].items():
        if m["native_instrument"] == native_instrument:
            return lid
    raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected scenario" % native_instrument)


def _snapshot(order_id: str) -> tuple:
    """A consistent (order view, journal) pair; the internal worker can append between the two reads."""
    for _ in range(5):
        journal = _journal(order_id)
        order = _order(order_id)
        if journal and journal[-1]["sequence"] == order["version"]:
            return order, journal
        time.sleep(0.02)
    raise AdapterError("UNAVAILABLE", "OMS view and journal of %s did not converge" % order_id)


def _event(order: dict, journal: list) -> dict:
    last = journal[-1]
    worker_acks = {_ack_id(e["command"]["request_id"]) for e in journal if e.get("command")}
    evidence, occurred = None, last["ingested_at"]
    be = last.get("broker_event")
    if be:
        internal = be["event_id"] in worker_acks
        evidence = {"kind": WORKER_KIND if internal else EXTERNAL_KIND, "id": be["event_id"], "hash": canon.hash_value(be)}
        if not internal:
            occurred = be["observed_at"]  # the worker's own observed_at is a fabricated fixture constant, so it is not used
    cumulative = order["cumulative_qty"] if order.get("cumulative_qty") is not None else order["confirmed_qty"]
    doc = {"schema_version": "platform.order_event/v1", "order_id": order["order_id"], "mode": order["mode"],
           "state": STATE[order["status"]], "previous_state": STATE[journal[-2]["status"]] if len(journal) > 1 else None,
           "version": order["version"], "expected_version": order["version"] - 1,
           "cumulative_quantity": cumulative, "remaining_quantity": order["quantity"] - cumulative,
           "native_state": order["status"], "broker_evidence": evidence,
           "reason": order.get("reconciliation_reason") or last.get("issue") or None, "occurred_at": occurred}
    return lib.validate("platform.order_event/v1", doc)


def _ids(req: dict, *names: str) -> None:
    for n in names:
        v = req.get(n)
        if not isinstance(v, str) or not NATIVE_ID.match(v):
            raise AdapterError("INVALID_INPUT", "%s must match the OMS identifier pattern ^[A-Za-z0-9_-]{1,64}$, got %r" % (n, v))
    if "order_id" in names and not CANON_ID.match(req["order_id"]):
        raise AdapterError("INVALID_INPUT", "order_id %r is not a platform id (<prefix>_<id>)" % req["order_id"])


def _int(req: dict, name: str, minimum: int = 0) -> int:
    v = req.get(name)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise AdapterError("INVALID_INPUT", "%s must be an integer >= %d, got %r" % (name, minimum, v))
    return v


def _await_worker(order: dict, request_id: str, wait_ms: int) -> dict:
    """Poll until the OMS's own worker has acknowledged `request_id` (it does so on a 350 ms tick) or wait_ms passes."""
    deadline = time.time() + wait_ms / 1000.0
    while (order.get("pending") or {}).get("request_id") == request_id and time.time() < deadline:
        time.sleep(0.04)
        order = _order(order["order_id"])
    return order


def _command_result(order: dict, request_id: str, wait_ms: int) -> dict:
    order = _await_worker(_check_order(order), request_id, wait_ms)
    order, journal = _snapshot(order["order_id"])
    event = _event(order, journal)
    return {"order": order, "event": event, "listing_id": _listing_of(order["instrument"]),
            "native": {"pending_request_id": (order.get("pending") or {}).get("request_id"),
                       "acknowledged_by": WORKER_KIND if (event["broker_evidence"] or {}).get("kind") == WORKER_KIND else None}}


# ----------------------------------------------------------------------------- ops

def place(req: dict) -> dict:
    _ids(req, "order_id", "request_id")
    listing = req.get("listing_id")
    m = LISTING.match(listing) if isinstance(listing, str) else None
    if not m:
        raise AdapterError("INVALID_INPUT", "listing_id must be a platform listing id, got %r" % (listing,))
    mapped = _projection()["listing_to_native"].get(listing)
    # A listing outside the mapping is still offered to the OMS under its derived catalog id so that the rejection is native.
    instrument = mapped["native_instrument"] if mapped else "%s:%s:%s" % (m.group(1), m.group(2), m.group(3))
    if req.get("side") not in ("BUY", "SELL") or not isinstance(req.get("broker"), str):
        raise AdapterError("INVALID_INPUT", "side must be BUY or SELL and broker a string")
    command = {"version": 1, "request_id": req["request_id"], "order_id": req["order_id"], "expected_version": 0, "action": "place",
               "order": {"instrument": instrument, "broker": req["broker"], "product": "DELIVERY", "side": req["side"],
                         "quantity": _int(req, "quantity"), "price_paise": _int(req, "limit_paise")}}
    order = _native("POST", "/api/v1/commands", command)
    if mapped is None:
        raise AdapterError("CONTRACT_MISMATCH", "OMS accepted instrument %s which is not in the projected mapping" % instrument, order)
    return _command_result(order, req["request_id"], _int(req, "wait_ms") if "wait_ms" in req else 1500)


def cancel(req: dict) -> dict:
    _ids(req, "order_id", "request_id")
    command = {"version": 1, "request_id": req["request_id"], "order_id": req["order_id"],
               "expected_version": _int(req, "expected_version", 1), "action": "cancel"}
    order = _native("POST", "/api/v1/commands", command)
    return _command_result(order, req["request_id"], _int(req, "wait_ms") if "wait_ms" in req else 1500)


def evidence(req: dict) -> dict:
    _ids(req, "order_id", "event_id")
    if WORKER_ACK.match(req["event_id"]):
        raise AdapterError("INVALID_INPUT", "event_id %r is reserved for the OMS's internal worker acknowledgements" % req["event_id"])
    status = EVIDENCE_STATE.get(req.get("state"))
    if status is None:
        raise AdapterError("INVALID_INPUT", "state must be one of %s, got %r" % (sorted(EVIDENCE_STATE), req.get("state")))
    lib.parse_utc(req.get("observed_at"))
    sequence = _int(req, "sequence", 1)
    body = {"version": 1, "event_id": req["event_id"], "order_id": req["order_id"], "source": "fixture_gateway",
            "sequence": sequence * SEQ_STRIDE, "status": status, "observed_at": req["observed_at"],
            "cumulative_qty": None if status == "UNKNOWN" else _int(req, "cumulative_quantity")}
    fill = req.get("fill")
    if fill is not None:
        if not isinstance(fill, dict) or not isinstance(fill.get("fill_id"), str):
            raise AdapterError("INVALID_INPUT", "fill must be {fill_id, quantity, price_paise}")
        body["fill"] = {"fill_id": fill["fill_id"], "quantity": _int(fill, "quantity"), "price_paise": _int(fill, "price_paise")}
    before = _order(req["order_id"])
    after = _check_order(_native("POST", "/api/v1/evidence", body))
    order, journal = _snapshot(req["order_id"])
    return {"event": _event(order, journal), "reconciliation_reason": order.get("reconciliation_reason") or None,
            "native": {"order": order, "native_sequence": body["sequence"], "native_status": status,
                       "duplicate": after["version"] == before["version"]}}


def get_order(req: dict) -> dict:
    _ids(req, "order_id")
    order, journal = _snapshot(req["order_id"])
    return {"event": _event(order, journal), "listing_id": _listing_of(order["instrument"]),
            "native": {"order": order, "journal": journal}}


def outbox(_req: dict) -> dict:
    return {"jobs": _native("GET", "/api/v1/outbox")}


def verify(_req: dict) -> dict:
    """Stock `oms verify`: replays the journal and compares it with the stored views. Works on the database file, daemon up or down."""
    if not _db().exists():
        raise AdapterError("UNAVAILABLE", "no OMS database yet (start the daemon first)")
    cp = lib.run([_bin(), "verify"], env=_env(), cwd=lib.run_dir(NAME), timeout=30, check=False)
    if cp.returncode != 0:
        return {"ok": False, "native": {"rc": cp.returncode, "stderr": cp.stderr.decode("utf-8", "replace").strip()[-300:]}}
    out = json.loads(cp.stdout.decode("utf-8"))
    return {"ok": out.get("ok") is True, "native": out}


def health(_req: dict) -> dict:
    body = _native("GET", "/api/v1/health")
    if body.get("version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native health version %r" % body.get("version"), body)
    ok = body.get("status") == "ok" and body.get("mode") == "fixture" and body.get("effective_date") == _projection()["effective_date"]
    return {"status": "ok" if ok else "degraded", "native": body}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["get_order", "outbox", "verify"], "writes": ["place", "cancel", "evidence"],
            "listings": sorted(proj["listing_to_native"]), "brokers": proj["native_brokers"], "product": "DELIVERY",
            "order_type": "LIMIT", "max_quantity": proj["max_quantity"],
            "native": {"internal_worker": "always on; acknowledges place as OPEN and cancel as CANCELED on its own authority",
                       "health": _native("GET", "/api/v1/health")}}


def selftest(_req: dict) -> dict:
    h = health({})
    v = verify({})
    return {"health": h["status"], "verify_ok": v["ok"], "orders": v["native"].get("orders"),
            "instrument_coverage": h["native"].get("instrument_coverage")}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "reset": reset, "health": health,
                    "capabilities": capabilities, "selftest": selftest, "place": place, "cancel": cancel, "evidence": evidence,
                    "get_order": get_order, "outbox": outbox, "verify": verify}, NATIVE, "adapter.order-management/v1")

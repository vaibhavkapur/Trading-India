#!/usr/bin/env python3
"""Adapter: paper-trading-platform (#19) — the only matcher and the only ledger of the paper execution path.

Stock `papertrader serve` boots an embedded demo scenario and keeps everything in memory, so:

* `build` writes a scenario header projected from the shared scenario (instruments, funded accounts, the
  component's own default fill model, no events) over fixtures/v1/scenario.json in the PRIVATE source copy
  and rebuilds. No Go code is changed.
* The component is not idempotent (a re-posted quote fills again, a repeated client_order_id is refused) and
  has no restart recovery. The adapter journals every native command under the run dir (write-ahead intent,
  then outcome), answers a repeated `client_order_id` / `quote_id` / cancel from the journal, and `start`
  rebuilds the in-memory engine by replaying the journal, checking every native response against the
  recorded one.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import pathlib
import re
import sys
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "paper-trading-platform"
NATIVE = ["ptp.scenario/v1", "ptp.instrument/v1", "ptp.fill_model/v1", "ptp.paper_account/v1", "ptp.sim_order/v1",
          "ptp.sim_fill/v1", "ptp.quote/v1", "ptp.ledger_entry/v1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "INVALID_LOT_SIZE": "INVALID_INPUT", "INVALID_TICK_SIZE": "INVALID_INPUT",
                "INSUFFICIENT_BUYING_POWER": "DENIED", "INSUFFICIENT_POSITION": "DENIED", "MARKET_CLOSED": "DENIED",
                "PERMISSION_DENIED": "DENIED", "FORBIDDEN_LIVE_CREDENTIAL": "DENIED", "STALE_MARKET_DATA": "STALE",
                "MISSING_CAPABILITY": "UNSUPPORTED", "UNAVAILABLE_SOURCE": "UNAVAILABLE", "ORDER_NOT_FOUND": "NOT_FOUND",
                "ACCOUNT_NOT_FOUND": "NOT_FOUND", "INSTRUMENT_NOT_FOUND": "NOT_FOUND", "INVALID_ORDER_STATE": "CONFLICT",
                "DUPLICATE_ID": "CONFLICT", "LEDGER_INVARIANT_VIOLATION": "NATIVE_ERROR"}
ORDER_STATUSES = ("ACCEPTED", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED")
SCENARIO_FILE = pathlib.Path("fixtures") / "v1" / "scenario.json"
EPOCH_ID = re.compile(r"^(pe[0-9a-f]{8})-((?:ORD|FILL)-[0-9]{6})$")


# ----------------------------------------------------------------------------- build / project

def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "papertrader"


def _native_instrument(listing: dict) -> str:
    return "%s:%s:%s" % (listing["exchange"], listing["segment"], listing["symbol"])


def _header(fill_model: dict) -> dict:
    """The native scenario header for the shared scenario. The native account format is {id, name, initial_cash_paise}:
    it has no opening positions and no notion of pledged / unavailable shares, so holdings are NOT projected."""
    sc = lib.Scenario()
    executable = {s["isin"] for s in sc.json("instruments.json")["securities"] if s.get("execution_catalog")}
    day = sc.manifest["market_date"]
    instruments = [{"schema_version": "ptp.instrument/v1", "id": _native_instrument(l), "exchange": l["exchange"], "segment": l["segment"],
                    "symbol": l["symbol"], "isin": l["isin"], "series": l["series"], "tick_size_paise": l["tick_paise"],
                    "lot_size": l["lot_size"], "effective_date": day, "source": "iatp:" + sc.manifest["scenario_id"]}
                   for l in sc.listings(day) if l["isin"] in executable]
    accounts = [{"id": a["account_ref"], "name": a["account_ref"], "initial_cash_paise": a["opening_cash_paise"]}
                for a in sc.json("accounts.json")["accounts"] if a.get("paper_execution")]
    return {"schema_version": "ptp.scenario/v1", "name": "iatp-" + sc.manifest["scenario_id"], "seed": sc.manifest["seed"],
            "mode": lib.mode(), "max_stale_ms": sc.json("policy.json")["risk"]["max_quote_age_ms"], "fill_model": fill_model,
            "instruments": instruments, "accounts": accounts, "events": []}


def build(_req: dict) -> dict:
    with _lock():  # a running engine belongs to the old binary; its state lives in the journal and is replayed by `start`
        stopped = lib.stop_daemon(NAME)
        if _ready_file().exists():
            _ready_file().unlink()
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    stock = json.loads((src / SCENARIO_FILE).read_text("utf-8"))
    if stock.get("schema_version") != "ptp.scenario/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native scenario schema %r" % stock.get("schema_version"))
    header = _header(stock["fill_model"])  # the component's own default fill model, unchanged
    (src / SCENARIO_FILE).write_text(json.dumps(header, indent=1, sort_keys=True) + "\n")
    lib.go_build(src, "./cmd/papertrader", _bin())
    info = {"binary_sha256": lib.file_sha256(_bin()), "header_sha256": lib.file_sha256(src / SCENARIO_FILE), "mode": lib.mode(),
            "scenario_manifest_hash": lib.Scenario().manifest_hash, "stock_scenario_name": stock.get("name")}
    (lib.build_dir(NAME) / "build.json").write_text(json.dumps(info, indent=1, sort_keys=True) + "\n")
    return {"binary": str(_bin()), "stopped_daemon": stopped, **info}


def _built() -> tuple:
    """(build info, embedded header) after checking that the binary was built from the header for this scenario and mode."""
    bd = lib.build_dir(NAME)
    if not (_bin().exists() and (bd / "build.json").exists() and (bd / "src" / SCENARIO_FILE).exists()):
        raise AdapterError("NOT_BUILT", "paper-trading-platform is not built (run the `build` op)")
    info = json.loads((bd / "build.json").read_text("utf-8"))
    embedded = json.loads((bd / "src" / SCENARIO_FILE).read_text("utf-8"))
    if info["binary_sha256"] != lib.file_sha256(_bin()) or info["header_sha256"] != lib.file_sha256(bd / "src" / SCENARIO_FILE):
        raise AdapterError("NOT_BUILT", "paper-trading-platform binary or embedded scenario changed since `build`; run `build` again")
    if info["mode"] != lib.mode():
        raise AdapterError("NOT_BUILT", "paper-trading-platform was built for mode %r but the platform mode is %r; run `build` again" % (info["mode"], lib.mode()))
    if canon.hash_value(embedded) != canon.hash_value(_header(embedded["fill_model"])):
        raise AdapterError("NOT_BUILT", "the embedded scenario header no longer matches the shared scenario; run `build` again")
    return info, embedded


def project(_req: dict) -> dict:
    """The scenario header is compiled in by `build`; verify it and record the id mapping."""
    info, header = _built()
    sc = lib.Scenario()
    by_native = {_native_instrument(l): l for l in sc.listings()}
    mapping = {by_native[i["id"]]["listing_id"]: {"native_instrument": i["id"], "lot_size": i["lot_size"], "tick_size_paise": i["tick_size_paise"]}
               for i in header["instruments"]}
    scenario_accounts = {a["account_ref"]: a for a in sc.json("accounts.json")["accounts"]}
    accounts = {a["id"]: {"native_account_id": a["id"], "opening_cash_paise": a["initial_cash_paise"],
                          "broker": scenario_accounts[a["id"]]["broker"]} for a in header["accounts"]}
    not_loaded = [{"account_ref": ref, "listing_id": h["listing_id"], "quantity": h["quantity"], "free_quantity": h["free_quantity"],
                   "pledged_quantity": h["pledged_quantity"]}
                  for ref in sorted(accounts) for h in scenario_accounts[ref]["holdings"]]
    projection = {"scenario_manifest_hash": sc.manifest_hash, "listing_to_native": mapping, "accounts": accounts,
                  "opening_holdings_not_loaded": not_loaded, "fill_model": header["fill_model"], "max_stale_ms": header["max_stale_ms"],
                  "mode": header["mode"], "funding_timestamp": "2026-11-27T03:44:00Z",
                  "input_files": {"fixtures/v1/scenario.json (compiled in)": info["header_sha256"]}, "journal": "journal.jsonl"}
    (lib.run_dir(NAME) / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- journal

@contextlib.contextmanager
def _lock():
    with open(lib.run_dir(NAME) / "journal.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _journal_file() -> pathlib.Path:
    return lib.run_dir(NAME) / "journal.jsonl"


def _load_journal() -> list:
    """Records in command order: {n, kind, key, request, native: {path, body}, outcome | None}."""
    records, f = [], _journal_file()
    if not f.exists():
        return records
    for line in f.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row["phase"] == "intent":
            if row["n"] != len(records) + 1:
                raise AdapterError("INTERNAL", "paper journal is not dense at record %s" % row["n"])
            records.append({"n": row["n"], "kind": row["kind"], "key": row["key"], "request": row["request"], "native": row["native"], "outcome": None})
        else:
            records[row["n"] - 1]["outcome"] = row["outcome"]
    return records


def _append(row: dict) -> None:
    with open(_journal_file(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _epoch() -> str:
    """Namespace of the engine-assigned ids (ORD-000001, FILL-000001 restart from 1 after a `reset`)."""
    f = lib.run_dir(NAME) / "epoch.json"
    if not f.exists():
        f.write_text(json.dumps({"epoch": "pe" + uuid.uuid4().hex[:8]}) + "\n")
    return json.loads(f.read_text("utf-8"))["epoch"]


def _pid(native_id: str) -> str:
    return "%s-%s" % (_epoch(), native_id)


def _native_id(platform_id, kind: str) -> str:
    m = EPOCH_ID.match(platform_id) if isinstance(platform_id, str) else None
    if not m or not m.group(2).startswith(kind):
        raise AdapterError("INVALID_INPUT", "expected a paper %s id like %s-%s-000001, got %r" % (kind, _epoch(), kind, platform_id))
    if m.group(1) != _epoch():
        raise AdapterError("NOT_FOUND", "%s belongs to a previous paper ledger epoch (current epoch %s)" % (platform_id, _epoch()),
                           {"code": "ORDER_NOT_FOUND", "epoch": _epoch()})
    return m.group(2)


# ----------------------------------------------------------------------------- daemon

def _url(path: str) -> str:
    return "http://127.0.0.1:%d%s" % (lib.port(NAME), path)


def _post(path: str, body) -> tuple:
    return lib.http_json("POST", _url(path), body if body is not None else b"")


def _response_hash(status: int, body) -> str:
    return hashlib.sha256(json.dumps([status, body], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _ready_file() -> pathlib.Path:
    return lib.run_dir(NAME) / "ready.json"


def start(_req: dict) -> dict:
    """Start `papertrader serve` and rebuild its in-memory engine by replaying the journal."""
    _built()
    _projection()
    with _lock():
        info = lib.daemon_info(NAME)
        ready = json.loads(_ready_file().read_text("utf-8")) if _ready_file().exists() else {}
        journal = _load_journal()
        if info and ready.get("pid") == info["pid"] and all(r["outcome"] for r in journal):
            return {"running": True, "pid": info["pid"], "port": lib.port(NAME), "replayed": 0, "journal_records": len(journal),
                    "epoch": _epoch(), "already_running": True}
        if info:  # a daemon whose engine does not provably correspond to the journal: discard it
            lib.stop_daemon(NAME)
        if _ready_file().exists():
            _ready_file().unlink()
        info = lib.start_daemon(NAME, [_bin(), "serve", "--addr", "127.0.0.1:%d" % lib.port(NAME)],
                                env=lib.clean_env({"TRADING_MODE": lib.mode()}), cwd=lib.run_dir(NAME),
                                health_url=_url("/api/health"), extra={"port": lib.port(NAME)})
        try:
            status, st = lib.http_json("GET", _url("/api/state"))
            if status != 200 or st.get("orders") or st.get("fills") or st.get("mode") != lib.mode():
                raise AdapterError("CONTRACT_MISMATCH", "freshly started paper engine is not the empty projected scenario",
                                   {"status": status, "mode": st.get("mode") if isinstance(st, dict) else None})
            resolved = 0
            for i, rec in enumerate(journal):
                status, body = _post(rec["native"]["path"], rec["native"]["body"])
                digest = _response_hash(status, body)
                if rec["outcome"] is None:  # the adapter died between intent and outcome: the command is applied now
                    rec["outcome"] = _interpret(rec, status, body, journal[:i])
                    _append({"phase": "outcome", "n": rec["n"], "outcome": rec["outcome"]})
                    resolved += 1
                elif rec["outcome"]["response_sha256"] != digest:
                    raise AdapterError("NATIVE_ERROR", "journal replay diverged at record %d (%s %s): the engine answered differently"
                                       % (rec["n"], rec["kind"], rec["key"]), {"http_status": status, "recorded_status": rec["outcome"]["http_status"]})
        except AdapterError:
            lib.stop_daemon(NAME)
            raise
        _ready_file().write_text(json.dumps({"pid": info["pid"], "journal_records": len(journal)}) + "\n")
        return {"running": True, "pid": info["pid"], "port": lib.port(NAME), "replayed": len(journal), "resolved_pending": resolved,
                "journal_records": len(journal), "epoch": _epoch(), "already_running": False}


def stop(_req: dict) -> dict:
    with _lock():
        stopped = lib.stop_daemon(NAME)
        if _ready_file().exists():
            _ready_file().unlink()
    return {"stopped": stopped}


def reset(_req: dict) -> dict:
    """Stop the daemon and delete the journal: the next `start` is the opening state under a new id epoch."""
    with _lock():
        stopped = lib.stop_daemon(NAME)
        removed = []
        for name in ("journal.jsonl", "ready.json", "epoch.json", "validated_ledger.json"):
            p = lib.run_dir(NAME) / name
            if p.exists():
                p.unlink()
                removed.append(name)
    return {"stopped": stopped, "removed": removed}


def _ready(journal: list) -> None:
    info = lib.daemon_info(NAME)
    if info is None:
        raise AdapterError("UNAVAILABLE", "paper-trading-platform daemon is not running (use the `start` op)")
    ready = json.loads(_ready_file().read_text("utf-8")) if _ready_file().exists() else {}
    if ready.get("pid") != info["pid"]:
        raise AdapterError("UNAVAILABLE", "paper engine was not rebuilt from the journal; run `stop` then `start`")
    pending = [r["n"] for r in journal if r["outcome"] is None]
    if pending:
        raise AdapterError("UNAVAILABLE", "journal record %d has no recorded outcome (an adapter call was interrupted); run `stop` then `start` to replay"
                           % pending[0], {"pending_record": pending[0]})


def _get(path: str):
    status, body = lib.http_json("GET", _url(path))
    if status != 200 or not isinstance(body, dict):
        raise AdapterError("NATIVE_ERROR", "paper GET %s -> %s" % (path, status), body)
    return body


# ----------------------------------------------------------------------------- native -> canonical

def _maps() -> tuple:
    proj = _projection()
    return proj, {m["native_instrument"]: lid for lid, m in proj["listing_to_native"].items()}


def _listing(native_instrument: str, by_native: dict) -> str:
    if native_instrument not in by_native:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected scenario" % native_instrument)
    return by_native[native_instrument]


def _account(native_account: str, proj: dict) -> str:
    if native_account not in proj["accounts"]:
        raise AdapterError("CONTRACT_MISMATCH", "native account %s is not part of the projected scenario" % native_account)
    return native_account


def _order_doc(o: dict, proj: dict, by_native: dict) -> dict:
    if o.get("schema_version") != "ptp.sim_order/v1" or o.get("status") not in ORDER_STATUSES:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native order schema %r / status %r" % (o.get("schema_version"), o.get("status")), o)
    return {"paper_order_id": _pid(o["id"]), "native_order_id": o["id"], "client_order_id": o["client_order_id"],
            "account_ref": _account(o["account_id"], proj), "listing_id": _listing(o["instrument_id"], by_native), "side": o["side"],
            "order_type": o["order_type"], "product": o["product"], "quantity": o["quantity"], "filled_quantity": o["filled_qty"],
            "remaining_quantity": o["remaining_qty"], "limit_paise": o.get("limit_price_paise"),
            "reserved_cash_paise": o["reserved_cash_paise"], "status": o["status"], "reject_code": o.get("reject_code") or None,
            "reject_reason": o.get("reject_reason") or None, "created_at": o["created_at_utc"], "effective_at": o["effective_at_utc"],
            "updated_at": o["updated_at_utc"], "cancelled_at": o.get("cancelled_at_utc"), "fill_model_version": o["fill_model_version"]}


def _fill_doc(f: dict, client_ids: dict, proj: dict, by_native: dict) -> dict:
    if f.get("schema_version") != "ptp.sim_fill/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native fill schema %r" % f.get("schema_version"), f)
    if f["order_id"] not in client_ids:
        raise AdapterError("CONTRACT_MISMATCH", "native fill %s refers to order %s which the adapter never submitted" % (f["id"], f["order_id"]), f)
    c = f["charges"]
    return {"execution_id": _pid(f["id"]), "native_fill_id": f["id"], "client_order_id": client_ids[f["order_id"]],
            "paper_order_id": _pid(f["order_id"]), "listing_id": _listing(f["instrument_id"], by_native),
            "account_ref": _account(f["account_id"], proj), "side": f["side"], "quantity": f["quantity"], "price_paise": f["price_paise"],
            "executed_at": f["executed_at_utc"], "partial": f["partial"], "gross_value_paise": f["gross_value_paise"],
            "charges_paise": c["total_paise"],
            "charges": {"schedule_version": c["schedule_version"], "brokerage_paise": c["brokerage_paise"], "stt_paise": c["stt_paise"],
                        "exchange_txn_paise": c["exchange_txn_paise"], "sebi_fee_paise": c["sebi_fee_paise"],
                        "stamp_duty_paise": c["stamp_duty_paise"], "gst_paise": c["gst_paise"]},
            "net_cash_delta_paise": f["net_cash_delta_paise"], "quote_id": f["quote_id"], "quote_source": f["quote_source"],
            "quote_observed_at": f["quote_observed_at_utc"], "fill_model_version": f["fill_model_version"]}


def _client_ids(journal: list) -> dict:
    """native order id -> client_order_id for every order the adapter submitted (including natively rejected ones)."""
    out = {}
    for r in journal:
        if r["kind"] == "submit" and r["outcome"]:
            oid = r["outcome"].get("native_order_id")
            if oid:
                out[oid] = r["key"]
    return out


def _native_error(status: int, body) -> dict:
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict) or "code" not in err:
        return {"code": "NATIVE_ERROR", "message": "paper platform answered HTTP %s" % status,
                "native": {"code": None, "http_status": status, "body": body if isinstance(body, (dict, str)) else None}}
    return {"code": NATIVE_CODES.get(err["code"], "NATIVE_ERROR"), "message": "%s: %s" % (err["code"], err.get("message")),
            "native": {"code": err["code"], "message": err.get("message"), "details": err.get("details"), "http_status": status}}


def _interpret(rec: dict, status: int, body, earlier: list) -> dict:
    """Turn one native response into the journaled outcome. `final` outcomes answer every repeat of the same key."""
    proj, by_native = _maps()
    out = {"http_status": status, "response_sha256": _response_hash(status, body), "ok": False, "final": False}
    kind = rec["kind"]
    if kind == "submit":
        order = body.get("order") if isinstance(body, dict) else None
        stored = isinstance(order, dict) and bool(order.get("id"))
        if stored:
            out["native_order_id"] = order["id"]
        if status == 201 and stored:
            doc = _order_doc(order, proj, by_native)
            out.update(ok=True, final=True, result={"paper_order_id": doc["paper_order_id"], "status": doc["status"], "order": doc,
                                                    "native": {"order": order}})
        else:
            err = _native_error(status, body)
            if stored:  # the engine recorded a REJECTED order and burned the client_order_id
                err["native"]["order"] = _order_doc(order, proj, by_native)
                err["native"]["paper_order_id"] = _pid(order["id"])
            out.update(final=stored, error=err)
    elif kind == "quote":
        if status == 200 and isinstance(body, dict) and isinstance(body.get("stale"), bool):
            ids = _client_ids(earlier)
            fills = [_fill_doc(f, ids, proj, by_native) for f in (body.get("fills") or [])]
            out.update(ok=True, final=True, result={"fills": fills, "stale": body["stale"],
                                                    "native": {"quote_id": rec["key"], "fill_ids": [f["native_fill_id"] for f in fills]}})
        else:
            out.update(error=_native_error(status, body))
    elif kind == "cancel":
        order = body.get("order") if isinstance(body, dict) else None
        if status == 200 and isinstance(order, dict):
            doc = _order_doc(order, proj, by_native)
            out.update(ok=True, final=True, result={"status": doc["status"], "remaining_quantity": doc["remaining_quantity"],
                                                    "filled_quantity": doc["filled_quantity"],
                                                    "cancelled_quantity": doc["quantity"] - doc["filled_quantity"],
                                                    "paper_order_id": doc["paper_order_id"], "client_order_id": doc["client_order_id"],
                                                    "cancelled_at": doc["cancelled_at"], "requested_as_of": rec["request"].get("as_of"),
                                                    "native": {"order": order}})
        else:
            out.update(error=_native_error(status, body))
    else:
        raise AdapterError("INTERNAL", "unknown journal kind %r" % kind)
    return out


def _emit(rec: dict, replayed: bool) -> dict:
    o = rec["outcome"]
    if not o["ok"]:
        e = o["error"]
        native = dict(e["native"], journal_record=rec["n"], idempotent_replay=replayed)
        raise AdapterError(e["code"], e["message"], native)
    return dict(o["result"], _evidence={"journal_record": rec["n"], "idempotent_replay": replayed})


def _mutate(kind: str, key: str, request: dict, path: str, body, compare: tuple) -> dict:
    """Journaled, idempotent native command. `compare` lists the request fields that must match on a repeat."""
    with _lock():
        journal = _load_journal()
        _ready(journal)
        for rec in journal:
            if rec["kind"] == kind and rec["key"] == key and rec["outcome"]["final"]:
                changed = [k for k in compare if rec["request"].get(k) != request.get(k)]
                if changed:
                    raise AdapterError("CONFLICT", "%s %r was already recorded with different %s" % (kind, key, ", ".join(changed)),
                                       {"journal_record": rec["n"], "recorded_request": rec["request"]})
                return _emit(rec, True)
        rec = {"n": len(journal) + 1, "kind": kind, "key": key, "request": request, "native": {"path": path, "body": body}, "outcome": None}
        _append({"phase": "intent", **{k: rec[k] for k in ("n", "kind", "key", "request", "native")}})
        status, resp = _post(path, body)
        rec["outcome"] = _interpret(rec, status, resp, journal)
        _append({"phase": "outcome", "n": rec["n"], "outcome": rec["outcome"]})
        return _emit(rec, False)


def _str(req: dict, name: str, limit: int = 128) -> str:
    v = req.get(name)
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise AdapterError("INVALID_INPUT", "%s must be a non-empty string of at most %d characters, got %r" % (name, limit, v))
    return v


def _int(req: dict, name: str, minimum: int = 0, nullable: bool = False):
    v = req.get(name)
    if v is None and nullable:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise AdapterError("INVALID_INPUT", "%s must be an integer >= %d%s, got %r" % (name, minimum, " or null" if nullable else "", v))
    return v


def _instrument(req: dict, proj: dict) -> str:
    listing = _str(req, "listing_id")
    if listing not in proj["listing_to_native"]:
        raise AdapterError("UNSUPPORTED", "listing %s is not in the paper execution catalog (%s)" % (listing, ", ".join(sorted(proj["listing_to_native"]))))
    return proj["listing_to_native"][listing]["native_instrument"]


# ----------------------------------------------------------------------------- ops

def submit(req: dict) -> dict:
    proj = _projection()
    key = _str(req, "client_order_id")
    account = _str(req, "account_ref")
    if account not in proj["accounts"]:
        raise AdapterError("NOT_FOUND", "account %s has no paper account (paper accounts: %s)" % (account, ", ".join(sorted(proj["accounts"]))))
    if req.get("side") not in ("BUY", "SELL"):
        raise AdapterError("INVALID_INPUT", "side must be BUY or SELL")
    if req.get("order_type", "LIMIT") != "LIMIT" or req.get("product", "DELIVERY") not in ("DELIVERY", "CNC"):
        raise AdapterError("UNSUPPORTED", "the adapter submits LIMIT delivery (CNC) orders only; MARKET and MIS are disabled native paths")
    lib.parse_utc(req.get("as_of"))
    body = {"client_order_id": key, "account_id": account, "instrument_id": _instrument(req, proj), "side": req["side"],
            "order_type": "LIMIT", "product": "CNC", "quantity": _int(req, "quantity", 1), "limit_price_paise": _int(req, "limit_paise", 1),
            "correlation_id": key, "submitted_at_utc": req["as_of"]}
    return _mutate("submit", key, req, "/api/orders", body, ("account_ref", "listing_id", "side", "quantity", "limit_paise", "as_of"))


def quote(req: dict) -> dict:
    proj = _projection()
    key = _str(req, "quote_id")
    lib.parse_utc(req.get("as_of"))
    observed = req.get("observed_at") or req["as_of"]
    received = req.get("received_at") or req["as_of"]
    lib.parse_utc(observed)
    lib.parse_utc(received)
    q = {"id": key, "source": _str(req, "source"), "instrument_id": _instrument(req, proj),
         "bid_paise": _int(req, "bid_paise", 1, True), "ask_paise": _int(req, "ask_paise", 1, True),
         "last_paise": _int(req, "last_paise", 1, True), "bid_size": _int(req, "bid_qty", 0, True), "ask_size": _int(req, "ask_qty", 0, True),
         "observed_at_utc": observed, "ingested_at_utc": received}
    return _mutate("quote", key, req, "/api/quotes", {"quote": q, "clock_utc": req["as_of"]},
                   ("as_of", "listing_id", "source", "bid_paise", "ask_paise", "bid_qty", "ask_qty", "last_paise", "observed_at", "received_at"))


def cancel(req: dict) -> dict:
    native_id = _native_id(req.get("paper_order_id"), "ORD")
    lib.parse_utc(req.get("as_of"))
    # The native cancel endpoint takes no clock: the engine stamps (its last clock + 100 ms). as_of is journaled, not applied.
    return _mutate("cancel", req["paper_order_id"], req, "/api/orders/%s/cancel" % native_id, None, ())


def _validated(docs: list) -> list:
    """Validate LedgerEntry/v1 documents; an identical document (entries are immutable) is validated once per run dir."""
    f = lib.run_dir(NAME) / "validated_ledger.json"
    seen = set(json.loads(f.read_text("utf-8"))) if f.exists() else set()
    fresh = False
    for d in docs:
        h = canon.hash_value(d)
        if h not in seen:
            lib.validate("platform.ledger_entry/v1", d)
            seen.add(h)
            fresh = True
    if fresh:
        tmp = f.with_suffix(".%d.tmp" % os.getpid())
        tmp.write_text(json.dumps(sorted(seen)))
        tmp.replace(f)
    return docs


def state(_req: dict) -> dict:
    journal = _load_journal()
    _ready(journal)
    proj, by_native = _maps()
    st = _get("/api/state")
    if st.get("mode") != lib.mode():
        raise AdapterError("CONTRACT_MISMATCH", "paper engine mode %r differs from the platform mode %r" % (st.get("mode"), lib.mode()))
    ids = _client_ids(journal)
    accounts, positions, ledger, transactions = [], [], [], []
    for a in sorted(st["accounts"], key=lambda x: x["id"]):
        if a.get("schema_version") != "ptp.paper_account/v1":
            raise AdapterError("CONTRACT_MISMATCH", "unexpected native account schema %r" % a.get("schema_version"), a)
        ref = _account(a["id"], proj)
        accounts.append({"account_ref": ref, "cash_paise": a["cash_paise"], "reserved_paise": a["reserved_cash_paise"],
                         "initial_cash_paise": a["initial_cash_paise"], "total_charges_paise": a["total_charges_paise"],
                         "realized_pnl_paise": a["realized_pnl_paise"], "ledger_sequence": a["ledger_sequence"], "ledger_hash": a["ledger_hash"]})
        for p in (st["positions"].get(a["id"]) or []):
            positions.append({"account_ref": ref, "listing_id": _listing(p["instrument_id"], by_native), "quantity": p["quantity"],
                              "reserved_sell_quantity": p["reserved_sell_qty"], "avg_cost_paise": p["avg_cost_paise"],
                              "realized_pnl_paise": p["realized_pnl_paise"], "updated_at": p["updated_at_utc"]})
        for e in (st["ledger_entries"].get(a["id"]) or []):
            if e.get("schema_version") != "ptp.ledger_entry/v1":
                raise AdapterError("CONTRACT_MISMATCH", "unexpected native ledger schema %r" % e.get("schema_version"), e)
            tx = _pid(e["id"])
            ref_id = _pid(e["ref_id"]) if re.match(r"^(ORD|FILL)-[0-9]{6}$", e["ref_id"]) else e["ref_id"]
            lineage = [{"kind": "ptp.ledger_entry/v1", "id": e["id"], "hash": "sha256:" + e["entry_hash"]},
                       {"kind": "ptp.entry_type/" + e["entry_type"], "id": ref_id, "hash": None}]
            if sum(p["amount_paise"] for p in e["postings"]) != 0:
                raise AdapterError("CONTRACT_MISMATCH", "native ledger entry %s does not balance" % e["id"], e)
            for i, p in enumerate(e["postings"]):
                amt = p["amount_paise"]
                ledger.append({"schema_version": "platform.ledger_entry/v1", "entry_id": "%s#%d" % (tx, i + 1), "transaction_id": tx,
                               "mode": st["mode"], "ledger_account": "%s/%s" % (ref, p["account"]), "currency": "INR",
                               "debit_paise": amt if amt > 0 else 0, "credit_paise": -amt if amt < 0 else 0,
                               "event_lineage": lineage, "posted_at": e["timestamp_utc"]})
            transactions.append({"transaction_id": tx, "account_ref": ref, "entry_type": e["entry_type"], "ref_id": ref_id,
                                 "sequence": e["sequence"], "cash_delta_paise": e["cash_delta_paise"],
                                 "position_qty_delta": e["position_qty_delta"], "note": e.get("note"), "posted_at": e["timestamp_utc"],
                                 "prev_hash": e["prev_hash"], "entry_hash": e["entry_hash"]})
    return {"accounts": accounts, "positions": positions, "ledger_entries": _validated(ledger),
            "orders": [_order_doc(o, proj, by_native) for o in st["orders"]],
            "fills": [_fill_doc(f, ids, proj, by_native) for f in st["fills"]],
            "native": {"combined_ledger_hash": st["combined_ledger_hash"], "mode": st["mode"], "epoch": _epoch(),
                       "fill_model": st["fill_model"], "ledger_transactions": transactions, "journal_records": len(journal)}}


def health(_req: dict) -> dict:
    journal = _load_journal()
    if lib.daemon_info(NAME) is None:
        raise AdapterError("UNAVAILABLE", "paper-trading-platform daemon is not running (use the `start` op)")
    h = _get("/api/health")
    try:
        _ready(journal)
        replayed = True
    except AdapterError:
        replayed = False
    guard = h.get("credential_guard") or {}
    ok = (h.get("status") == "ok" and h.get("mode") == lib.mode() and h.get("live_execution") is False and guard.get("passed") is True and replayed)
    return {"status": "ok" if ok else "degraded",
            "native": {"status": h.get("status"), "mode": h.get("mode"), "live_execution": h.get("live_execution"),
                       "store_kind": h.get("store_kind"), "credential_guard_passed": guard.get("passed"),
                       "combined_ledger_hash": h.get("combined_ledger_hash"), "fill_model_version": h.get("fill_model_version"),
                       "fee_schedule_version": h.get("fee_schedule_version"), "journal_replayed": replayed, "journal_records": len(journal)}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["state"], "writes": ["submit", "quote", "cancel"], "listings": sorted(proj["listing_to_native"]),
            "accounts": sorted(proj["accounts"]), "order_type": "LIMIT", "product": "CNC (delivery)",
            "native": {"fill_model": proj["fill_model"], "max_stale_ms": proj["max_stale_ms"], "mode": proj["mode"],
                       "opening_holdings_loaded": False, "idempotency": "adapter journal (the component has none)",
                       "persistence": "adapter journal replay (the component is memory only)"}}


def selftest(_req: dict) -> dict:
    """Stock `papertrader check-guard`, plus a trial balance of the live ledger."""
    cp = lib.run([_bin(), "check-guard"], env=lib.clean_env({"TRADING_MODE": lib.mode()}), timeout=20)
    guard = json.loads(cp.stdout.decode("utf-8"))
    s = state({})
    debit = sum(e["debit_paise"] for e in s["ledger_entries"])
    credit = sum(e["credit_paise"] for e in s["ledger_entries"])
    return {"credential_guard_passed": guard.get("passed") is True, "ledger_postings": len(s["ledger_entries"]),
            "debit_paise": debit, "credit_paise": credit, "balanced": debit == credit, "accounts": len(s["accounts"])}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "start": start, "stop": stop, "reset": reset, "health": health,
                    "capabilities": capabilities, "selftest": selftest, "submit": submit, "quote": quote, "cancel": cancel,
                    "state": state}, NATIVE, "adapter.paper-trading/v1")

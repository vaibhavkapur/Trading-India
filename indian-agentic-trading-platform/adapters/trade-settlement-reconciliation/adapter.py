#!/usr/bin/env python3
"""Adapter: trade-settlement-reconciliation (#7) — trades vs contract notes vs cash ledger, breaks as ReconciliationCase/v1.

Every call writes the component's CSV inputs into a fresh data dir per (broker, account), ingests them with the stock CLI and
runs the native engine. Nothing is corrected: a break is reported, never repaired.
"""
from __future__ import annotations

import csv
import datetime
import decimal
import hashlib
import io
import json
import pathlib
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "trade-settlement-reconciliation"
NATIVE_SCHEMA = "v1.0.0"
NATIVE = ["trade-settlement-reconciliation schema_version v1.0.0 (ReconciliationRun, ReconciliationBreak, MatchRecord, SettlementObligation)"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "IMMUTABLE_RECORD": "CONFLICT",
                "UNSAFE_WRITE_BLOCKED": "DENIED", "NOT_FOUND": "NOT_FOUND", "REDACTION_VIOLATION": "DENIED"}
SEVERITY = {"INFO": "info", "LOW": "warning", "MEDIUM": "warning", "HIGH": "critical", "CRITICAL": "critical"}
STATUS = {"OPEN": "open", "UNDER_REVIEW": "open", "EXPLAINED": "reviewed", "ESCALATED": "reviewed", "CLOSED_WITH_EVIDENCE": "reviewed"}
CHARGE_COLUMNS = {"brokerage": "brokerage", "stt": "stt", "exchange_txn": "exchange_txn_fee", "exchange_txn_fee": "exchange_txn_fee",
                  "sebi_fee": "sebi_charge", "sebi_charge": "sebi_charge", "stamp_duty": "stamp_duty", "gst": "gst", "ipft": "ipft"}
FEE_COLS = ["brokerage", "stt", "exchange_txn_fee", "sebi_charge", "stamp_duty", "gst", "ipft"]
LEDGER_CATEGORIES = ("OPENING_BALANCE", "TRADE_DEBIT", "TRADE_CREDIT", "CHARGES", "PAYIN", "PAYOUT", "DP_CHARGES", "TAX_ADJUSTMENT")
WALL_CLOCK_FIELDS = ["run.correlation_id", "run.started_at_utc", "run.completed_at_utc", "run.duration_ms", "breaks[].correlation_id",
                     "breaks[].created_at_utc", "ingest.artifact.observation_time_utc", "ingest.artifact.first_ingested_time_utc"]
LIMITATIONS = [
    "Matching evidence only: a case reports a difference between the supplied trades, contract notes and cash ledger; nothing is corrected, "
    "no balancing entry is booked and no order is created.",
    "Fees are compared on total charges per matched pair (native rule); the per-charge lists of both sides are attached as evidence, "
    "the component does not say which charge differs.",
    "Settlement due dates come from a calendar projected from the synthetic scenario calendar with the component's T+1 segment rules; "
    "they are not exchange settlement schedules.",
    "Cash-ledger checks need reference_id = contract_note_no; a note whose due date has passed with no linked ledger entry is reported "
    "as a native CASH_LEDGER_MISMATCH.",
]
MICRO = re.compile(r"^-?(0|[1-9][0-9]*)\.[0-9]{4}$")
DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:#/-]{0,95}$")
IST = datetime.timedelta(hours=5, minutes=30)


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "recon"


def _env() -> dict:
    return lib.clean_env({"RECON_STORE_DRIVER": "file"})


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/recon", _bin(), flags=["-trimpath"], env_extra={"GOWORK": "off"})
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


def _calendar_path() -> pathlib.Path:
    return lib.run_dir(NAME) / "input" / "calendar.json"


def project(_req: dict) -> dict:
    """Project the scenario calendar into the native settlement calendar and record the listing/account id mappings."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    native_cal = lib.build_dir(NAME) / "src" / "fixtures" / "calendars" / "nse_bse_2026_v1.json"
    if not native_cal.exists():
        raise AdapterError("NOT_BUILT", "component source not copied yet (run the `build` op)")
    shipped = json.loads(native_cal.read_text("utf-8"))
    if shipped.get("schema_version") != NATIVE_SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "native calendar schema is %r, adapter is written for %s" % (shipped.get("schema_version"), NATIVE_SCHEMA))
    cal = sc.json("calendar.json")
    year_end = sc.manifest["market_date"][:4] + "-12-31"
    native = {"schema_version": NATIVE_SCHEMA, "calendar_version": "IATP-" + cal["revision"], "timezone": cal["timezone"],
              "effective_from": cal["sessions"][0], "effective_to": max(year_end, cal["sessions"][-1]),
              "source": "projection of flagship scenario %s calendar.json (synthetic holidays); segment settlement cycles copied from the "
                        "component's shipped fixture calendar %s" % (sc.manifest["scenario_id"], shipped.get("calendar_version")),
              "segment_rules": shipped["segment_rules"],
              "holidays": [{"date": d, "name": "Synthetic scenario holiday", "type": "TRADING_AND_SETTLEMENT", "exchange": "ALL"}
                           for d in sorted(cal["synthetic_holidays"])]}
    (rd / "input").mkdir(exist_ok=True)
    _calendar_path().write_text(json.dumps(native, indent=1, sort_keys=True) + "\n")
    listings = {}
    for snap in sc.json("instruments.json")["snapshots"]:
        for l in snap["listings"]:
            if l["segment"] == "CASH":
                listings[l["listing_id"]] = {"exchange": l["exchange"], "segment": "EQ", "symbol": l["symbol"], "isin": l["isin"]}
    accounts = {a["account_ref"]: {"native_account_ref": "SYNTH_" + a["account_ref"], "broker": a["broker"], "workspace_id": a["workspace_id"]}
                for a in sc.json("accounts.json")["accounts"]}
    h = _health_native()
    projection = {"scenario_manifest_hash": sc.manifest_hash, "calendar_version": native["calendar_version"],
                  "listing_to_native": listings, "accounts": accounts, "native_health_status": h.get("status"),
                  "input_files": {"input/calendar.json": lib.file_sha256(_calendar_path())}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _native_error(cp, what: str) -> AdapterError:
    stderr = cp.stderr.decode("utf-8", "replace")
    line = next((ln for ln in reversed(stderr.splitlines()) if ln.startswith("error: ")), stderr.strip()[-400:])
    msg = line[len("error: "):] if line.startswith("error: ") else line
    code = next((c for c in NATIVE_CODES if re.search(r"\b%s\b" % c, msg)), None)
    return AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "%s: %s" % (what, msg),
                        {"native_code": code, "exit_status": cp.returncode, "message": msg})


def _recon(args: list, data_dir: pathlib.Path, what: str) -> dict:
    cmd = [_bin(), args[0], "--data-dir", data_dir, "--store", "file", "--calendar", _calendar_path(), "--mode", lib.mode(), *args[1:]]
    cp = lib.run(cmd, env=_env(), timeout=60, check=False)
    if cp.returncode != 0:
        raise _native_error(cp, what)
    try:
        return json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "%s printed non-JSON output" % what, {"stdout": cp.stdout.decode("utf-8", "replace")[:400]})


def _health_native() -> dict:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="health-", dir=str(lib.run_dir(NAME))))
    try:
        return _recon(["health"], tmp / "store", "health")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ----------------------------------------------------------------------------- request validation

def _bad(msg: str) -> AdapterError:
    return AdapterError("INVALID_INPUT", msg)


def _str(obj: dict, key: str, where: str, pattern=None, optional: bool = False):
    v = obj.get(key)
    if v is None and optional:
        return None
    if not isinstance(v, str) or not v or (pattern is not None and not pattern.match(v)):
        raise _bad("%s.%s is missing or malformed: %r" % (where, key, v))
    return v


def _qty(obj: dict, where: str) -> int:
    v = obj.get("quantity")
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise _bad("%s.quantity must be a positive integer number of units, got %r" % (where, v))
    return v


def _micro(v, where: str) -> str:
    if not isinstance(v, str) or not MICRO.match(v):
        raise _bad("%s must be a decimal rupee string with exactly 4 places (10^-4 INR), got %r" % (where, v))
    return v


def _charges(obj: dict, where: str) -> tuple:
    """-> (native fee columns, total 4dp string or '' when no charge is known, verbatim list)."""
    raw = obj.get("charges")
    if raw is None:
        return {}, "", None
    if not isinstance(raw, list):
        raise _bad("%s.charges must be a list of {name, amount_micro_inr}" % where)
    cols, total, seen = {}, decimal.Decimal(0), set()
    for i, c in enumerate(raw):
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"] or c["name"] in seen:
            raise _bad("%s.charges[%d] needs a unique name" % (where, i))
        seen.add(c["name"])
        amt = decimal.Decimal(_micro(c.get("amount_micro_inr"), "%s.charges[%d].amount_micro_inr" % (where, i)))
        total += amt
        col = CHARGE_COLUMNS.get(c["name"])
        if col:
            cols[col] = format(cols.get(col, decimal.Decimal(0)) + amt, "f")
    return cols, (format(total.quantize(decimal.Decimal("0.0001")), "f") if raw else ""), raw


def _listing(proj: dict, listing_id, where: str) -> dict:
    m = proj["listing_to_native"].get(listing_id) if isinstance(listing_id, str) else None
    if m is None:
        raise _bad("%s.listing_id %r is not a cash listing of the projected scenario" % (where, listing_id))
    return m


def _side(obj: dict, where: str) -> str:
    if obj.get("side") not in ("BUY", "SELL"):
        raise _bad("%s.side must be BUY or SELL" % where)
    return obj["side"]


def _broker(obj: dict, where: str) -> str:
    b = obj.get("broker")
    if not isinstance(b, str) or not re.match(r"^[a-z][a-z0-9_]{0,31}$", b):
        raise _bad("%s.broker must be a lower-case broker id, got %r" % (where, b))
    return b


def _native_account(ref: str) -> str:
    return "SYNTH_" + ref


def _csv(header: list, rows: list) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue().encode("utf-8")


TRADE_HEADER = ["trade_id", "order_id", "exchange_order_id", "broker", "account_ref", "exchange", "segment", "symbol", "isin", "side", "quantity",
                "instrument_unit", "currency", "price", *FEE_COLS, "total_charges", "trade_date", "trade_time_utc"]
NOTE_HEADER = ["contract_note_no", "line_no", "line_id", "exchange_order_id", "broker", "account_ref", "exchange", "segment", "symbol", "isin", "side",
               "quantity", "instrument_unit", "currency", "price", *FEE_COLS, "total_charges", "trade_date", "settlement_no", "settlement_date"]
CASH_HEADER = ["entry_id", "broker", "account_ref", "posting_date", "value_date", "category", "currency", "debit", "credit", "running_balance",
               "reference_id", "description"]


def _partitions(req: dict, proj: dict) -> dict:
    """Validate the request and translate it to native CSV rows, one partition per (broker, account_ref):
    the native engine groups by broker only, so accounts are reconciled in separate stores."""
    parts: dict = {}

    def part(broker: str, account_ref: str) -> dict:
        return parts.setdefault((broker, account_ref), {"trades": [], "lines": [], "cash": [], "trade_src": {}, "line_src": {}, "cash_src": {}})

    trade_ids, line_ids, entry_ids = set(), set(), set()
    for i, t in enumerate(req.get("trades") or []):
        w = "trades[%d]" % i
        if not isinstance(t, dict):
            raise _bad("%s must be an object" % w)
        tid = _str(t, "trade_id", w, SAFE_ID)
        if tid in trade_ids:
            raise _bad("%s.trade_id %r is duplicated" % (w, tid))
        trade_ids.add(tid)
        broker, acct = _broker(t, w), _str(t, "account_ref", w, SAFE_ID)
        m = _listing(proj, t.get("listing_id"), w)
        px = t.get("price_paise")
        if isinstance(px, bool) or not isinstance(px, int) or px <= 0:
            raise _bad("%s.price_paise must be a positive integer" % w)
        executed = lib.parse_utc(_str(t, "executed_at", w))
        cols, total, raw = _charges(t, w)
        p = part(broker, acct)
        p["trades"].append({"trade_id": tid, "order_id": _str(t, "order_id", w, SAFE_ID), "exchange_order_id": tid, "broker": broker.upper(),
                            "account_ref": _native_account(acct), "exchange": m["exchange"], "segment": m["segment"], "symbol": m["symbol"],
                            "isin": m["isin"], "side": _side(t, w), "quantity": _qty(t, w), "instrument_unit": "SHARES", "currency": "INR",
                            "price": lib.paise_to_inr(px, 4), **cols, "total_charges": total,
                            "trade_date": (executed + IST).date().isoformat(), "trade_time_utc": lib.format_utc(executed)})
        p["trade_src"][tid] = {"hash": canon.hash_value(t), "listing_id": t["listing_id"], "charges": raw}
    for i, n in enumerate(req.get("contract_notes") or []):
        w = "contract_notes[%d]" % i
        if not isinstance(n, dict):
            raise _bad("%s must be an object" % w)
        no = _str(n, "contract_note_no", w, SAFE_ID)
        broker, acct = _broker(n, w), _str(n, "account_ref", w, SAFE_ID)
        trade_date = _str(n, "trade_date", w, DATE)
        settle = _str(n, "settlement_date", w, DATE, optional=True)
        settle_no = _str(n, "settlement_no", w, SAFE_ID, optional=True)
        lines = n.get("lines")
        if not isinstance(lines, list) or not lines:
            raise _bad("%s.lines must be a non-empty list" % w)
        p = part(broker, acct)
        for j, ln in enumerate(lines):
            lw = "%s.lines[%d]" % (w, j)
            if not isinstance(ln, dict):
                raise _bad("%s must be an object" % lw)
            m = _listing(proj, ln.get("listing_id"), lw)
            line_id = "%s#%d" % (no, j + 1)
            if (broker, line_id) in line_ids:
                raise _bad("%s: contract note %r appears twice for broker %s" % (lw, no, broker))
            line_ids.add((broker, line_id))
            cols, total, raw = _charges(ln, lw)
            ref = _str(ln, "trade_id", lw, SAFE_ID, optional=True)
            p["lines"].append({"contract_note_no": no, "line_no": j + 1, "line_id": line_id, "exchange_order_id": ref or "",
                               "broker": broker.upper(), "account_ref": _native_account(acct), "exchange": m["exchange"], "segment": m["segment"],
                               "symbol": m["symbol"], "isin": m["isin"], "side": _side(ln, lw), "quantity": _qty(ln, lw),
                               "instrument_unit": "SHARES", "currency": "INR", "price": _micro(ln.get("price_micro_inr"), lw + ".price_micro_inr"),
                               **cols, "total_charges": total, "trade_date": trade_date, "settlement_no": settle_no or "",
                               "settlement_date": settle or ""})
            p["line_src"][line_id] = {"hash": canon.hash_value({"contract_note_no": no, "broker": broker, "account_ref": acct,
                                                                "trade_date": trade_date, "line_no": j + 1, "line": ln}),
                                      "listing_id": ln["listing_id"], "charges": raw, "contract_note_no": no, "line_no": j + 1,
                                      "claimed_trade_id": ref}
    for i, e in enumerate(req.get("cash_ledger") or []):
        w = "cash_ledger[%d]" % i
        if not isinstance(e, dict):
            raise _bad("%s must be an object" % w)
        extra = sorted(set(e) - {"entry_id", "broker", "account_ref", "posting_date", "value_date", "category", "debit_micro_inr",
                                 "credit_micro_inr", "running_balance_micro_inr", "reference_id", "description"})
        if extra:
            raise _bad("%s has unsupported field(s): %s" % (w, ", ".join(extra)))
        eid = _str(e, "entry_id", w, SAFE_ID)
        if eid in entry_ids:
            raise _bad("%s.entry_id %r is duplicated" % (w, eid))
        entry_ids.add(eid)
        broker, acct = _broker(e, w), _str(e, "account_ref", w, SAFE_ID)
        if e.get("category") not in LEDGER_CATEGORIES:
            raise _bad("%s.category must be one of %s" % (w, ", ".join(LEDGER_CATEGORIES)))
        debit, credit = e.get("debit_micro_inr"), e.get("credit_micro_inr")
        if (debit is None) == (credit is None):
            raise _bad("%s needs exactly one of debit_micro_inr / credit_micro_inr" % w)
        desc = e.get("description") or ""
        if not isinstance(desc, str):
            raise _bad("%s.description must be a string" % w)
        bal = e.get("running_balance_micro_inr")
        p = part(broker, acct)
        p["cash"].append({"entry_id": eid, "broker": broker.upper(), "account_ref": _native_account(acct),
                          "posting_date": _str(e, "posting_date", w, DATE), "value_date": _str(e, "value_date", w, DATE),
                          "category": e["category"], "currency": "INR",
                          "debit": "" if debit is None else _micro(debit, w + ".debit_micro_inr"),
                          "credit": "" if credit is None else _micro(credit, w + ".credit_micro_inr"),
                          "running_balance": "" if bal is None else _micro(bal, w + ".running_balance_micro_inr"),
                          "reference_id": _str(e, "reference_id", w, SAFE_ID, optional=True) or "", "description": desc})
        p["cash_src"][eid] = {"hash": canon.hash_value(e)}
    if not parts:
        raise _bad("nothing to reconcile: trades, contract_notes and cash_ledger are all empty")
    return parts


def _m(v):
    """Native 4-dp decimal string (or null) -> platform micro_inr string."""
    if v is None:
        return None
    if not isinstance(v, str) or not MICRO.match(v):
        raise AdapterError("CONTRACT_MISMATCH", "native amount is not a 4-place decimal string: %r" % (v,))
    return v


def _run_partition(key: tuple, p: dict, as_of_date: str, work: pathlib.Path) -> tuple:
    broker, acct = key
    d = work / ("%s--%s" % (broker, re.sub(r"[^A-Za-z0-9_.-]", "_", acct)))
    (d / "in").mkdir(parents=True)
    files, ingests = {}, []
    for fname, header, rows, cmd in (("trades.csv", TRADE_HEADER, p["trades"], ["ingest-trades"]),
                                     ("contract_notes.csv", NOTE_HEADER, p["lines"], ["ingest-contract-note", "--format", "csv"]),
                                     ("cash_ledger.csv", CASH_HEADER, p["cash"], ["ingest-cash-ledger"])):
        if not rows:
            continue
        data = _csv(header, rows)
        (d / "in" / fname).write_bytes(data)
        files[fname] = hashlib.sha256(data).hexdigest()
        res = _recon([cmd[0], "--file", d / "in" / fname, *cmd[1:]], d / "store", "%s (%s/%s)" % (cmd[0], broker, acct))
        art = res.get("artifact") or {}
        if art.get("schema_version") != NATIVE_SCHEMA or art.get("content_sha256") != files[fname] or res.get("records_persisted") != len(rows):
            raise AdapterError("CONTRACT_MISMATCH", "native ingest of %s did not persist the projected rows" % fname,
                               {"records_persisted": res.get("records_persisted"), "expected": len(rows), "artifact": art})
        ingests.append({"file": fname, "source_id": art.get("source_id"), "source_type": art.get("source_type"),
                        "content_sha256": "sha256:" + files[fname], "record_count": art.get("record_count")})
    run = _recon(["run", "--as-of", as_of_date], d / "store", "run (%s/%s)" % (broker, acct))
    if run.get("schema_version") != NATIVE_SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "native run schema_version is %r, adapter is written for %s" % (run.get("schema_version"), NATIVE_SCHEMA))
    if run.get("as_of_date") != as_of_date or run.get("trades_evaluated") != len(p["trades"]) or run.get("contract_lines_evaluated") != len(p["lines"]):
        raise AdapterError("CONTRACT_MISMATCH", "native run did not evaluate exactly the projected inputs",
                           {k: run.get(k) for k in ("as_of_date", "trades_evaluated", "contract_lines_evaluated", "cash_entries_evaluated")})
    return run, files, ingests


def _listing_id(proj_rev: dict, exchange, symbol, what: str):
    if not exchange and not symbol:
        return None
    lid = proj_rev.get((exchange, symbol))
    if lid is None:
        raise AdapterError("CONTRACT_MISMATCH", "native %s names %s:%s, which is not part of the projected scenario" % (what, exchange, symbol))
    return lid


def reconcile(req: dict) -> dict:
    extra = sorted(set(req) - {"as_of_date", "trades", "contract_notes", "cash_ledger", "workspace_id", "cutoff"})
    if extra:
        raise _bad("unsupported request field(s): %s" % ", ".join(extra))
    as_of_date = req.get("as_of_date")
    try:
        datetime.datetime.strptime(as_of_date if isinstance(as_of_date, str) and DATE.match(as_of_date) else "", "%Y-%m-%d")
    except ValueError:
        raise _bad("as_of_date (YYYY-MM-DD, Asia/Kolkata) is required; the adapter never uses the component's built-in default date")
    for k in ("trades", "contract_notes", "cash_ledger"):
        if req.get(k) is not None and not isinstance(req[k], list):
            raise _bad("%s must be a list" % k)
    cutoff = req.get("cutoff")
    if cutoff is None:
        # end of the as-of market date in Asia/Kolkata
        cutoff = lib.format_utc(datetime.datetime.strptime(as_of_date, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
                                + datetime.timedelta(days=1) - IST - datetime.timedelta(seconds=1))
    else:
        lib.parse_utc(cutoff)
    proj = _projection()
    rev = {(m["exchange"], m["symbol"]): lid for lid, m in proj["listing_to_native"].items()}
    parts = _partitions(req, proj)
    workspaces = {}
    for (_b, acct) in parts:
        ws = req.get("workspace_id") or (proj["accounts"].get(acct) or {}).get("workspace_id")
        if not isinstance(ws, str) or not ws:
            raise _bad("account_ref %r is not a scenario account; supply workspace_id" % acct)
        workspaces[acct] = ws
    rd = lib.run_dir(NAME)
    (rd / "work").mkdir(exist_ok=True)
    work = pathlib.Path(tempfile.mkdtemp(prefix="reconcile-", dir=str(rd / "work")))
    matched, cases, obligations, balances, runs, inputs = [], [], [], [], [], {}
    counts = {"trades_evaluated": 0, "contract_lines_evaluated": 0, "cash_entries_evaluated": 0, "exact_matches": 0, "partial_matches": 0}
    try:
        for key in sorted(parts):
            broker, acct = key
            p = parts[key]
            run, files, ingests = _run_partition(key, p, as_of_date, work)
            for f, sha in files.items():
                inputs["%s/%s/%s" % (broker, acct, f)] = "sha256:" + sha
            file_by_hash = {sha: f for f, sha in files.items()}
            for k in counts:
                counts[k] += run.get(k) or 0

            def line_refs(ids):
                out = []
                for lid in ids or []:
                    src = p["line_src"].get(lid)
                    if src is None:
                        raise AdapterError("CONTRACT_MISMATCH", "native contract note line id %r was not projected by the adapter" % lid)
                    out.append(src)
                return out

            def trade_refs(ids):
                for tid in ids or []:
                    if tid not in p["trade_src"]:
                        raise AdapterError("CONTRACT_MISMATCH", "native trade id %r was not projected by the adapter" % tid)
                return list(ids or [])

            for m in run.get("matches") or []:
                matched.append({"native_match_id": m["match_id"], "match_type": m["match_type"], "broker": broker, "account_ref": acct,
                                "listing_id": _listing_id(rev, m.get("exchange"), m.get("symbol"), "match"), "side": m["side"],
                                "trade_date": m["trade_date"], "matched_quantity": m["matched_quantity"], "trade_quantity": m["trade_quantity"],
                                "contract_quantity": m["contract_quantity"], "price_micro_inr": _m(m["price"]),
                                "fee_variance_micro_inr": _m(m.get("fee_variance")), "trade_ids": trade_refs(m.get("trade_record_ids")),
                                "contract_note_lines": [{"contract_note_no": s["contract_note_no"], "line_no": s["line_no"]}
                                                        for s in line_refs(m.get("contract_note_line_ids"))]})
            for b in run.get("breaks") or []:
                if b.get("schema_version") != NATIVE_SCHEMA or b.get("severity") not in SEVERITY or b.get("status") not in STATUS:
                    raise AdapterError("CONTRACT_MISMATCH", "unexpected native break shape", {k: b.get(k) for k in ("schema_version", "severity", "status")})
                tids, lsrc = trade_refs(b.get("trade_record_ids")), line_refs(b.get("contract_note_line_ids"))
                sources = [{"kind": "trade", "id": t, "hash": p["trade_src"][t]["hash"]} for t in tids]
                sources += [{"kind": "contract_note_line", "id": "%s#%d" % (s["contract_note_no"], s["line_no"]), "hash": s["hash"]} for s in lsrc]
                for eid in b.get("cash_ledger_entry_ids") or []:
                    if eid not in p["cash_src"]:
                        raise AdapterError("CONTRACT_MISMATCH", "native cash entry id %r was not projected by the adapter" % eid)
                    sources.append({"kind": "cash_ledger_entry", "id": eid, "hash": p["cash_src"][eid]["hash"]})
                for h in b.get("source_hashes") or []:
                    if h not in file_by_hash:
                        raise AdapterError("CONTRACT_MISMATCH", "native break cites a source hash the adapter did not ingest: %s" % h)
                    sources.append({"kind": "native_source_csv", "id": "%s/%s/%s" % (broker, acct, file_by_hash[h]), "hash": "sha256:" + h})
                evidence = {"native_break_id": b["break_id"], "native_run_id": b["run_id"], "native_category": b["category"],
                            "native_severity": b["severity"], "native_status": b["status"], "broker": broker, "account_ref": acct,
                            "listing_id": _listing_id(rev, b.get("exchange"), b.get("symbol"), "break"), "isin": b.get("isin") or None,
                            "trade_date": b.get("trade_date") or None, "expected_micro_inr": _m(b.get("expected_value")),
                            "observed_micro_inr": _m(b.get("observed_value")), "variance_micro_inr": _m(b.get("variance")),
                            "tolerance_micro_inr": _m(b.get("tolerance_applied")), "expected_quantity": b.get("expected_quantity"),
                            "observed_quantity": b.get("observed_quantity"), "summary": b.get("summary"),
                            "trade_charges": [{"trade_id": t, "charges": p["trade_src"][t]["charges"]} for t in tids],
                            "contract_note_charges": [{"contract_note_no": s["contract_note_no"], "line_no": s["line_no"], "charges": s["charges"]}
                                                      for s in lsrc],
                            "corrected": False}
                case = {"schema_version": "platform.reconciliation_case/v1", "case_id": "case_" + b["break_id"], "mode": lib.mode(),
                        "workspace_id": workspaces[acct], "cutoff": cutoff, "category": b["category"], "severity": SEVERITY[b["severity"]],
                        "status": STATUS[b["status"]], "sources": sources, "evidence": evidence, "review_history": [], "opened_at": cutoff}
                lib.validate("platform.reconciliation_case/v1", case)
                cases.append(case)
            for o in run.get("obligations") or []:
                obligations.append({"native_obligation_id": o["obligation_id"], "broker": broker, "account_ref": acct,
                                    "listing_id": _listing_id(rev, o.get("exchange"), o.get("symbol"), "obligation"),
                                    "settlement_cycle": o["settlement_cycle"], "trade_date": o["trade_date"], "nominal_due_date": o["nominal_due_date"],
                                    "due_date": o["due_date"], "holiday_shifts": o.get("holiday_shifts") or [], "net_quantity": o["net_quantity"],
                                    "funds_obligation_micro_inr": _m(o["funds_obligation"]), "settled_micro_inr": _m(o["settled_amount"]),
                                    "pending_micro_inr": _m(o["pending_amount"]), "status": o["status"],
                                    "contract_note_nos": o.get("contract_note_nos") or [], "cash_entry_ids": o.get("linked_cash_entry_ids") or []})
            for bal in run.get("balances") or []:
                balances.append({"broker": broker, "account_ref": acct, "as_of_date": bal["as_of_date"],
                                 "settled_cash_balance_micro_inr": _m(bal["settled_cash_balance"]), "pending_pay_in_micro_inr": _m(bal["pending_pay_in"]),
                                 "pending_pay_out_micro_inr": _m(bal["pending_pay_out"]), "net_projected_balance_micro_inr": _m(bal["net_projected_balance"]),
                                 "pending_obligations": bal["pending_obligations"], "settled_obligations": bal["settled_obligations"],
                                 "overdue_obligations": bal["overdue_obligations"], "ledger_entries_counted": bal["ledger_entries_counted"]})
            runs.append({"broker": broker, "account_ref": acct, "native_account_ref": _native_account(acct), "run_id": run["run_id"],
                         "execution_mode": run["execution_mode"], "calendar_version": run["calendar_version"],
                         "fee_rounding_tolerance_micro_inr": _m(run["fee_rounding_tolerance"]), "price_tolerance_micro_inr": _m(run["price_tolerance"]),
                         "total_breaks": run["total_breaks"], "breaks_by_category": run.get("breaks_by_category") or {}, "sources": ingests})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    by_cat: dict = {}
    for c in cases:
        by_cat[c["category"]] = by_cat.get(c["category"], 0) + 1
    result = {"matched": matched, "cases": cases,
              "summary": {"as_of_date": as_of_date, "cutoff": cutoff, **counts, "total_cases": len(cases), "cases_by_category": by_cat,
                          "accounts_reconciled": [{"broker": b, "account_ref": a} for b, a in sorted(parts)],
                          "obligations": obligations, "balances": balances, "corrections_applied": 0},
              "native": {"schema_version": NATIVE_SCHEMA, "runs": runs}}
    data_hash = canon.hash_value({"calendar": proj["input_files"]["input/calendar.json"], "inputs": inputs})
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": None, "native_schema": NATIVE_SCHEMA,
                         "result_hash": canon.hash_value(result), "temporal_splits": [], "native_input_files": inputs,
                         "wall_clock_fields_excluded": WALL_CLOCK_FIELDS,
                         "opened_at_rule": "opened_at = cutoff (the native created_at_utc is the wall clock and is dropped)"},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    h = _health_native()
    # The probe store is empty by construction, so the native status is "degraded_incomplete_inputs"; health here means the binary
    # answers with the schema and the projected calendar the adapter was written for.
    ok = h.get("schema_version") == NATIVE_SCHEMA and h.get("calendar_version") == proj["calendar_version"] \
        and lib.file_sha256(_calendar_path()) == proj["input_files"]["input/calendar.json"]
    return {"status": "ok" if ok else "degraded", "native": json.loads(json.dumps(h), parse_float=str)}


def capabilities(_req: dict) -> dict:
    return {"reads": ["reconcile"], "writes": [],
            "native": {"break_categories": ["UNMATCHED_TRADE", "UNMATCHED_CONTRACT_NOTE", "PARTIAL_MATCH", "PRICE_MISMATCH", "FEE_ROUNDING_DIFF",
                                            "FEE_MISMATCH", "CASH_LEDGER_MISMATCH", "SETTLEMENT_DATE_DIFF", "STALE_SOURCE"],
                       "ledger_categories": list(LEDGER_CATEGORIES), "segments": ["EQ"], "currency": "INR",
                       "store": "throwaway file store per call; nothing persists between calls"}}


def selftest(_req: dict) -> dict:
    sc = lib.Scenario()
    acct = "acct_zerodha_main"
    trade = {"trade_id": "trd_selftest_1", "order_id": "ord_selftest_1", "account_ref": acct, "broker": "zerodha",
             "listing_id": "fixture:NSE:CASH:EQ:FIXCO", "side": "BUY", "quantity": 10, "price_paise": 12345,
             "executed_at": sc.clock_start, "charges": [{"name": "stt", "amount_micro_inr": "123.0000"}]}
    note = {"contract_note_no": "CN-SELFTEST-1", "broker": "zerodha", "account_ref": acct, "trade_date": sc.manifest["market_date"],
            "lines": [{"trade_id": "trd_selftest_1", "listing_id": "fixture:NSE:CASH:EQ:FIXCO", "side": "BUY", "quantity": 10,
                       "price_micro_inr": "123.4500", "charges": [{"name": "stt", "amount_micro_inr": "123.0000"}]}]}
    r = reconcile({"as_of_date": sc.manifest["market_date"], "trades": [trade], "contract_notes": [note], "cash_ledger": []})
    return {"matched": len(r["result"]["matched"]), "cases": len(r["result"]["cases"]), "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "reconcile": reconcile}, NATIVE, "adapter.trade-settlement-reconciliation/v1")

#!/usr/bin/env python3
"""Adapter: market-microstructure-lab (#25) — top-of-book spread, midpoint, imbalance and arrival-gap features.

Research only. The component analyses one (venue, instrument, source, window) order-book document per run.
The scenario quote stream carries one displayed level per side, so every document is top-of-book.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "market-microstructure-lab"
VERSION = "microstructure.v1"
NATIVE = [VERSION]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_SCHEMA": "CONTRACT_MISMATCH", "MISSING_CAPABILITY": "UNSUPPORTED",
                "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "OUTPUT_UNAVAILABLE": "UNAVAILABLE"}
CAPABILITIES = ("spread_and_mid", "depth_imbalance", "received_snapshot_rate", "observed_update_rate", "full_exchange_queue_position")
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STREAM_SECONDS = 90
LIMITATIONS = [
    "Scenario data is synthetic; these features are not evidence of real liquidity, execution quality or profitability.",
    "Top-of-book only: the scenario quote stream carries one displayed level per side, so imbalance is level-1 and no deeper book, queue position or hidden liquidity is observed.",
    "Broker snapshots are sampled (about one per second per source); rapid book changes between snapshots are not observed and no update rate is inferred.",
    "Apparent age is receive time minus source time on synthetic clocks; it is not exchange latency.",
    "Research output only: it is not a quote for execution and never an order trigger.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _us(ts: str) -> int:
    return (lib.parse_utc(ts) - EPOCH) // dt.timedelta(microseconds=1)


def _ts(us: int) -> str:
    return lib.format_utc(EPOCH + dt.timedelta(microseconds=us), millis=True)


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    files = sorted(p for p in (src / "microstructure").glob("*.py"))
    return {"source": str(src), "interpreter": lib.find_python((3, 9)), "dependencies": "standard library only",
            "package_sha256": {p.name: lib.file_sha256(p) for p in files}}


def _native(args: list, timeout: float = 60.0):
    """Run the stock CLI. Returns (rc, stdout, status line parsed from stderr)."""
    if not (_src() / "microstructure" / "__main__.py").exists():
        raise AdapterError("NOT_BUILT", "component source is not copied yet (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src()), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture"})
    cp = lib.run([lib.find_python((3, 9)), "-m", "microstructure", *args], cwd=lib.run_dir(NAME), env=env, timeout=timeout, check=False)
    status = None
    for line in reversed(cp.stderr.decode("utf-8", "replace").splitlines()):
        try:
            status = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(status, dict) or "status" not in status:
        raise AdapterError("NATIVE_ERROR", "microstructure printed no status line (rc=%d)" % cp.returncode,
                           {"stderr": cp.stderr.decode("utf-8", "replace")[-1500:]})
    return cp.returncode, cp.stdout, status


def _fail(rc: int, status: dict):
    code = status.get("error_code")
    raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native analyze failed: %s (field %s)" % (code, status.get("field")),
                       {"native_code": code, "field": status.get("field"), "status": status.get("status"), "rc": rc})


def _doc_name(listing: dict, broker: str) -> str:
    return "%s.%s.%s" % (listing["exchange"], listing["symbol"], broker)


def _snapshot(event: dict) -> dict:
    p = event["payload"]
    side = lambda price, qty: None if price is None else [{"price_paise": price, "shares": qty}]  # noqa: E731
    return {"id": event["event_id"], "receive_us": _us(event["received_at"]),
            "source_us": None if event["occurred_at"] is None else _us(event["occurred_at"]),
            "sequence": p.get("exchange_sequence"), "session": "continuous",
            "bids": side(p["bid_paise"], p["bid_qty"]), "asks": side(p["ask_paise"], p["ask_qty"])}


def project(_req: dict) -> dict:
    """One native order-book document per (listing, broker source) covering the whole scenario quote stream."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    books = rd / "books"
    books.mkdir(parents=True, exist_ok=True)
    listings = {l["listing_id"]: l for l in sc.listings()}
    max_age_us = sc.json("policy.json")["risk"]["max_quote_age_ms"] * 1000
    start_us = _us(sc.clock_start)
    grouped: dict = {}
    for ev in sc.jsonl("quotes.jsonl"):
        lid = ev["payload"]["listing_id"]
        if lid not in listings:
            raise AdapterError("CONTRACT_MISMATCH", "quote for a listing that is not in the scenario: %s" % lid)
        g = grouped.setdefault((lid, ev["source"]["broker"]), {"snapshots": [], "gaps": [], "duplicates": [], "seen": set()})
        if ev["event_type"] == "quote.gap":
            g["gaps"].append({"event_id": ev["event_id"], "received_at": ev["received_at"], "reason": ev["payload"]["reason"],
                              "expected_resume_after_ms": ev["payload"]["expected_resume_after_ms"]})
        elif ev["event_type"] == "quote.observed":
            if ev["event_id"] in g["seen"]:          # redelivery of one event id: the native document requires unique ids
                g["duplicates"].append(ev["event_id"])
                continue
            g["seen"].add(ev["event_id"])
            g["snapshots"].append(_snapshot(ev))
    documents = {}
    for (lid, broker), g in sorted(grouped.items()):
        l = listings[lid]
        name = _doc_name(l, broker)
        doc = {"schema_version": VERSION,
               "window": {"id": "%s.%s" % (sc.manifest["scenario_id"], name), "start_us": start_us, "end_us": start_us + STREAM_SECONDS * 1000000,
                          "effective_date": sc.manifest["market_date"], "venue": l["exchange"], "instrument": "%s.%s" % (l["exchange"], l["symbol"]),
                          "source": broker, "mode": "fixture", "granularity": "sampled", "max_levels": 1, "provides_sizes": True,
                          "imbalance_levels": 1, "tick_paise": l["tick_paise"], "stale_us": max_age_us, "silence_us": max_age_us},
               "snapshots": g["snapshots"]}
        f = books / (name + ".json")
        f.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        documents[name] = {"listing_id": lid, "source_broker": broker, "native_instrument": doc["window"]["instrument"], "file": "books/" + f.name,
                           "sha256": lib.file_sha256(f), "snapshots": len(g["snapshots"]), "gap_events": g["gaps"],
                           "duplicate_event_ids_dropped": g["duplicates"]}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "depth": "top_of_book", "documents": documents,
                  "window_parameters": {"stale_us": max_age_us, "silence_us": max_age_us, "source": "policy.json risk.max_quote_age_ms",
                                        "granularity": "sampled", "max_levels": 1, "imbalance_levels": 1},
                  "input_files": {v["file"]: v["sha256"] for v in documents.values()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _str(req: dict, key: str) -> str:
    v = req.get(key)
    if not isinstance(v, str) or not v:
        raise AdapterError("INVALID_INPUT", "%s (string) is required" % key)
    return v


def features(req: dict) -> dict:
    """features {listing_id, source_broker, from, to, require_capability?}: native features for snapshots received in [from, to)."""
    unknown = set(req) - {"listing_id", "source_broker", "from", "to", "require_capability"}
    if unknown:
        raise AdapterError("INVALID_INPUT", "unknown request fields: %s" % ", ".join(sorted(unknown)))
    lid, broker, t_from, t_to = _str(req, "listing_id"), _str(req, "source_broker"), _str(req, "from"), _str(req, "to")
    from_us, to_us = _us(t_from), _us(t_to)
    required = req.get("require_capability")
    if required is not None and required not in CAPABILITIES:
        raise AdapterError("INVALID_INPUT", "require_capability must be one of %s" % ", ".join(CAPABILITIES))
    proj = _projection()
    entry = next((d for d in proj["documents"].values() if d["listing_id"] == lid and d["source_broker"] == broker), None)
    if entry is None:
        raise AdapterError("NOT_FOUND", "no projected quote stream for listing %s from source %s" % (lid, broker))
    rd = lib.run_dir(NAME)
    full = json.loads((rd / entry["file"]).read_text("utf-8"))
    doc = {"schema_version": VERSION,
           "window": dict(full["window"], start_us=from_us, end_us=to_us, effective_date=(EPOCH + dt.timedelta(microseconds=from_us)).astimezone(IST).date().isoformat()),
           "snapshots": [s for s in full["snapshots"] if from_us <= s["receive_us"] < to_us]}
    data_hash = lib.canon.hash_value(doc)
    job = rd / "jobs" / data_hash.split(":")[1][:24]
    job.mkdir(parents=True, exist_ok=True)
    (job / "book.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    out = job / "features.json"
    if out.exists():
        out.unlink()
    args = ["analyze", str(job / "book.json"), "--output", str(out)] + (["--require", required] if required else [])
    rc, _stdout, status = _native(args)
    if rc != 0 or status.get("status") != "succeeded":
        _fail(rc, status)
    report = json.loads(out.read_text("utf-8"))
    if report.get("schema_version") != VERSION:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for %s)" % (report.get("schema_version"), VERSION))
    if report["window"]["instrument"] != entry["native_instrument"] or report["window"]["source"] != broker:
        raise AdapterError("CONTRACT_MISMATCH", "native report is for %s/%s, not the requested stream" % (report["window"]["instrument"], report["window"]["source"]))
    wanted = [s["id"] for s in doc["snapshots"]]
    if [f["snapshot_id"] for f in report["features"]] != wanted:
        raise AdapterError("CONTRACT_MISMATCH", "native features do not match the projected snapshots one to one")
    snapshots = []
    for f in report["features"]:
        snapshots.append({"event_id": f["snapshot_id"], "received_at": _ts(f["receive_us"]),
                          "source_time": None if f["source_us"] is None else _ts(f["source_us"]),
                          "session": f["session"], "flags": f["flags"],
                          # every derived field is the native value: an integer or null, never a substituted zero
                          "spread_paise": f["spread_paise"], "mid_milli_inr": f["mid_milli_inr"],
                          "bid_shares": f["bid_shares"], "ask_shares": f["ask_shares"], "imbalance_ppm": f["imbalance_ppm"],
                          "arrival_gap_us": f["arrival_gap_us"], "source_gap_us": f["source_gap_us"], "apparent_age_us": f["apparent_age_us"]})
    result = {"listing_id": lid, "source_broker": broker, "window": {"from": t_from, "to": t_to}, "depth": "top_of_book",
              "units": {"spread_paise": "integer paise", "mid_milli_inr": "integer thousandths of INR = (bid_paise + ask_paise) * 5, exact to half a paise",
                        "imbalance_ppm": "signed parts per million of (bid - ask) / (bid + ask) level-1 shares, half-even",
                        "arrival_gap_us": "microseconds between consecutive receive times", "summary_means": "decimal strings, 6 places"},
              "snapshots": snapshots, "summary": report["summary"], "capabilities": report["capabilities"],
              "gap_events": [g for g in entry["gap_events"] if from_us <= _us(g["received_at"]) < to_us],
              "duplicate_event_ids_dropped": entry["duplicate_event_ids_dropped"],
              "native": {"window": report["window"], "assumptions": report["assumptions"], "broker_validation": report["broker_validation"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": None, "native_schema": VERSION,
                         "result_hash": lib.canon.hash_value(result), "temporal_splits": [],
                         "scenario_manifest_hash": proj["scenario_manifest_hash"], "projected_document_sha256": entry["sha256"]},
            "limitations": LIMITATIONS, "research_only": True}


def _first_window() -> dict:
    sc = lib.Scenario()
    start = lib.parse_utc(sc.clock_start)
    return {"listing_id": "fixture:NSE:CASH:EQ:FIXCO", "source_broker": "zerodha", "from": lib.format_utc(start),
            "to": lib.format_utc(start + dt.timedelta(seconds=5))}


def health(_req: dict) -> dict:
    """Real native call: the stock CLI analyses the component's own hand-book fixture."""
    rc, stdout, status = _native(["analyze", str(_src() / "fixtures" / "hand-book.v1.json")])
    ok = rc == 0 and status.get("status") == "succeeded" and json.loads(stdout).get("schema_version") == VERSION
    return {"status": "ok" if ok else "degraded",
            "native": {"rc": rc, "status": status.get("status"), "snapshots": status.get("snapshots"), "usable_spreads": status.get("usable_spreads"),
                       "projected": (lib.run_dir(NAME) / "projection.json").exists()}}


def capabilities(_req: dict) -> dict:
    r = features(_first_window())
    return {"reads": ["features"], "writes": [], "depth": "top_of_book", "native": r["result"]["capabilities"]}


def selftest(_req: dict) -> dict:
    r = features(_first_window())
    first = r["result"]["snapshots"][0]
    return {"snapshots": len(r["result"]["snapshots"]), "first_event_id": first["event_id"], "first_spread_paise": first["spread_paise"],
            "first_mid_milli_inr": first["mid_milli_inr"], "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "features": features, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.market-microstructure-lab/v1")

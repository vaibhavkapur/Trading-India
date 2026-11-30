#!/usr/bin/env python3
"""Adapter: nse-bse-price-monitor (#17) — NSE/BSE top-of-book discrepancy observations for dual-listed scenario securities.

Research only. The component replays a quote feed and reports, for every aligned NSE/BSE pair of quotes, both
directional comparisons (one venue's ask against the other venue's bid) with flat-bps fee estimates. Nothing here is an
order, a route or an executable arbitrage.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "nse-bse-price-monitor"
NATIVE = ["monitor.config/v1", "monitor.cost/v1", "monitor.venue_quote/v1", "monitor.discrepancy/v1", "monitor.report/v1"]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "unsupported_capability": "UNSUPPORTED", "permission_denied": "DENIED",
                "source_unavailable": "UNAVAILABLE", "stale_input": "STALE", "non_equivalent_series": "INVALID_INPUT",
                "isin_mismatch": "INVALID_INPUT", "ambiguous_mapping": "AMBIGUOUS", "cancelled": "UNAVAILABLE"}
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_SOURCES = {"NSE": "zerodha", "BSE": "zerodha"}
DEFAULT_TARGET_SHARES = 100
DEFAULT_MAX_SKEW_MS = 1000
REQUEST_FIELDS = {"symbol", "from", "to", "target_shares", "max_age_ms", "max_skew_ms", "nse_source", "bse_source", "faults"}
LIMITATIONS = [
    "Scenario data is synthetic; a positive spread here is not evidence of real profitability.",
    "This is not executable arbitrage: quotes are displayed top-of-book snapshots from broker feeds, the two legs cannot be traded atomically, and settlement, inventory, short-sale availability and latency are unverified (see feasibility_flags).",
    "Fees are a single flat bps per leg derived from policy.json (fixture rates, not statutory or broker rates): flat per-trade charges and brokerage caps are not modelled.",
    "Research observation only: never an order, a route or an instruction to trade.",
]


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "monitor"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/monitor", _bin())
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


def _native(args: list):
    """Run the stock binary. Returns (rc, stdout bytes, status dict from the single stderr JSON line)."""
    cp = lib.run([_bin(), *args], cwd=lib.run_dir(NAME), env=lib.clean_env({"TRADING_MODE": "fixture"}), timeout=30, check=False)
    lines = [ln for ln in cp.stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
    try:
        status = json.loads(lines[-1])
    except (IndexError, ValueError):
        raise AdapterError("NATIVE_ERROR", "monitor printed no status line (rc=%d)" % cp.returncode, {"stderr": "\n".join(lines)[-1500:]})
    return cp.returncode, cp.stdout, status


def _fail(rc: int, status: dict):
    code = status.get("code")
    raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native replay failed: %s (%s)" % (code, status.get("detail")),
                       {"native_code": code, "detail": status.get("detail"), "status": status.get("status"), "rc": rc})


def _dual_listed(sc: "lib.Scenario") -> dict:
    """symbol -> {NSE: listing, BSE: listing} for securities listed on both venues on the market date."""
    by_isin: dict = {}
    for l in sc.listings():
        by_isin.setdefault(l["isin"], {})[l["exchange"]] = l
    return {v["NSE"]["symbol"]: v for v in by_isin.values() if set(v) == {"NSE", "BSE"}}


def _quote(ev: dict, listing: dict) -> dict:
    p = ev["payload"]
    q = {"schema_version": "monitor.venue_quote/v1", "id": ev["event_id"], "mode": "fixture", "source": ev["source"]["broker"],
         "venue": listing["exchange"], "listing_id": listing["symbol"], "isin": listing["isin"], "series": listing["series"],
         "exchange_ts": ev["occurred_at"], "receive_ts": ev["received_at"], "ingest_ts": ev["received_at"],
         "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"], "bid_shares": p["bid_qty"], "ask_shares": p["ask_qty"]}
    if p.get("last_paise") is not None:
        q["last_paise"] = p["last_paise"]
    return q


def project(_req: dict) -> dict:
    """Per (dual-listed listing, broker source): the scenario quotes as native venue_quote rows, in received order."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    feeds = rd / "feeds"
    feeds.mkdir(parents=True, exist_ok=True)
    pairs = _dual_listed(sc)
    by_listing = {l["listing_id"]: l for v in pairs.values() for l in v.values()}
    rows: dict = {}
    dups: dict = {}
    seen = set()
    for ev in sc.jsonl("quotes.jsonl"):
        l = by_listing.get(ev["payload"]["listing_id"])
        if l is None or ev["event_type"] != "quote.observed":
            continue                                    # single-venue listings and quote.gap markers have no native representation
        key = "%s.%s.%s" % (l["exchange"], l["symbol"], ev["source"]["broker"])
        if ev["event_id"] in seen:                      # a repeated quote id is fatal natively: redeliveries are dropped and recorded
            dups.setdefault(key, []).append(ev["event_id"])
            continue
        seen.add(ev["event_id"])
        rows.setdefault(key, []).append(_quote(ev, l))
    files = {}
    for key, qs in sorted(rows.items()):
        f = feeds / (key + ".jsonl")
        f.write_text("".join(json.dumps(q, sort_keys=True) + "\n" for q in qs))
        files["feeds/" + f.name] = lib.file_sha256(f)
    mapping = {"%s/%s" % (l["exchange"], l["symbol"]): l["listing_id"] for l in by_listing.values()}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "native_listing_to_listing_id": mapping,
                  "symbols": {s: {"isin": v["NSE"]["isin"], "NSE": v["NSE"]["listing_id"], "BSE": v["BSE"]["listing_id"]} for s, v in sorted(pairs.items())},
                  "sources": sc.manifest["brokers"], "default_sources": DEFAULT_SOURCES, "duplicate_event_ids_dropped": dups,
                  "time_mapping": {"exchange_ts": "event occurred_at", "receive_ts": "event received_at", "ingest_ts": "event received_at (the scenario has no separate ingest time)"},
                  "input_files": files}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _side_ppm_x1e6(schedule: dict, side: str) -> int:
    """Effective proportional rate (ppm x 10^6) of one fee schedule for one side: every rate_ppm component that applies
    to the side, plus GST on the proportional part of its base. Flat components and caps are ignored (recorded)."""
    comps = [c for c in schedule["components"] if side in c["sides"]]
    rate = {c["name"]: c.get("rate_ppm", 0) for c in comps if "base" not in c}
    total = sum(rate.values()) * 1000000
    for c in comps:
        if "base" in c:
            total += c["rate_ppm"] * sum(rate.get(b, 0) for b in c["base"])
    return total


def _fees(sc: "lib.Scenario", sources: dict, date: str) -> dict:
    policy = sc.json("policy.json")["fees"]
    used, ppm = [], {"BUY": 0, "SELL": 0}
    for venue in ("NSE", "BSE"):
        sched = [s for s in policy["schedules"] if s["broker"] == sources[venue] and s["exchange"] == venue and s["segment"] == "CASH"
                 and s["effective_from"] <= date and (s["effective_to"] is None or date <= s["effective_to"])]
        if len(sched) != 1:
            raise AdapterError("NOT_FOUND", "no single fee schedule for %s on %s effective %s in policy.json" % (sources[venue], venue, date))
        used.append(sched[0]["schedule_id"])
        for side in ppm:
            ppm[side] = max(ppm[side], _side_ppm_x1e6(sched[0], side))
    bps = {side: -(-v // 100000000) for side, v in ppm.items()}          # ceil(ppm / 100)
    return {"buy_bps": bps["BUY"], "sell_bps": bps["SELL"], "schedules": used, "revision": policy["revision"],
            "effective_ppm_x1e6": {"ask_leg": ppm["BUY"], "bid_leg": ppm["SELL"]}}


def _int(req: dict, key: str, default: int, lo: int, hi: int) -> int:
    v = req.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise AdapterError("INVALID_INPUT", "%s must be an integer in %d..%d" % (key, lo, hi))
    return v


def _leg(native: dict, mapping: dict) -> dict:
    lid = mapping.get("%s/%s" % (native["venue"], native["listing_id"]))
    if lid is None:
        raise AdapterError("CONTRACT_MISMATCH", "native listing %s/%s is not part of the projection" % (native["venue"], native["listing_id"]), native)
    return {"venue": native["venue"], "listing_id": lid, "quote_event_id": native["quote_id"], "source_time": native["exchange_ts"],
            "received_at": native["receive_ts"], "price_paise": native["price_paise"], "displayed_shares": native["displayed_shares"],
            "fee_paise": native["fee_paise"]}


def _inject(faults, quotes: list) -> list:
    """Optional fault injection on the projected feed (research/test aid, always echoed in the result):
    faults = [{kind: "null_side", event_id, null_side: "bid"|"ask"}] blanks one side of one projected quote."""
    if faults is None:
        return []
    if not isinstance(faults, list):
        raise AdapterError("INVALID_INPUT", "faults must be a list")
    by_id = {q["id"]: q for q in quotes}
    done = []
    for f in faults:
        if not isinstance(f, dict) or set(f) != {"kind", "event_id", "null_side"} or f["kind"] != "null_side" or f["null_side"] not in ("bid", "ask"):
            raise AdapterError("INVALID_INPUT", 'each fault must be {kind: "null_side", event_id, null_side: "bid"|"ask"}')
        q = by_id.get(f["event_id"])
        if q is None:
            raise AdapterError("NOT_FOUND", "fault targets %r, which is not a quote of the selected sources inside the window" % (f["event_id"],))
        q[f["null_side"] + "_paise"] = None
        q[f["null_side"] + "_shares"] = None
        done.append({"kind": "null_side", "event_id": f["event_id"], "null_side": f["null_side"]})
    return done


def discrepancy(req: dict) -> dict:
    """discrepancy {symbol, from, to, target_shares?, max_age_ms?, max_skew_ms?, nse_source?, bse_source?, faults?}"""
    unknown = set(req) - REQUEST_FIELDS
    if unknown:
        raise AdapterError("INVALID_INPUT", "unknown request fields: %s" % ", ".join(sorted(unknown)))
    for k in ("symbol", "from", "to"):
        if not isinstance(req.get(k), str) or not req[k]:
            raise AdapterError("INVALID_INPUT", "%s (string) is required" % k)
    t_from, t_to = lib.parse_utc(req["from"]), lib.parse_utc(req["to"])
    if t_from >= t_to:
        raise AdapterError("INVALID_INPUT", "from must be before to")
    sc = lib.Scenario()
    proj = _projection()
    sym = proj["symbols"].get(req["symbol"])
    if sym is None:
        raise AdapterError("NOT_FOUND", "%s is not listed on both NSE and BSE in the scenario (dual-listed: %s)" % (req["symbol"], ", ".join(sorted(proj["symbols"]))))
    sources = {"NSE": req.get("nse_source", DEFAULT_SOURCES["NSE"]), "BSE": req.get("bse_source", DEFAULT_SOURCES["BSE"])}
    for venue, broker in sources.items():
        if broker not in proj["sources"]:
            raise AdapterError("NOT_FOUND", "unknown %s quote source %r (available: %s)" % (venue, broker, ", ".join(proj["sources"])))
    max_age = _int(req, "max_age_ms", sc.json("policy.json")["risk"]["max_quote_age_ms"], 0, 60000)
    max_skew = _int(req, "max_skew_ms", DEFAULT_MAX_SKEW_MS, 0, 60000)
    target = _int(req, "target_shares", DEFAULT_TARGET_SHARES, 1, 1000000)
    date = t_from.astimezone(IST).date().isoformat()
    fees = _fees(sc, sources, date)
    source_id = "nse-%s.bse-%s" % (sources["NSE"], sources["BSE"])
    listings = {l["listing_id"]: l for l in sc.listings()}
    rd = lib.run_dir(NAME)
    quotes = []
    for venue in ("NSE", "BSE"):
        f = rd / "feeds" / ("%s.%s.%s.jsonl" % (venue, req["symbol"], sources[venue]))
        for line in f.read_text("utf-8").splitlines():
            q = json.loads(line)
            if t_from <= lib.parse_utc(q["receive_ts"]) < t_to:
                q["source"] = source_id
                quotes.append(q)
    injected = _inject(req.get("faults"), quotes)
    quotes.sort(key=lambda q: (lib.parse_utc(q["ingest_ts"]), q["id"]))   # the component requires non-decreasing ingest_ts
    native_leg = lambda venue: {"venue": venue, "listing_id": req["symbol"], "isin": sym["isin"], "series": listings[sym[venue]]["series"],  # noqa: E731
                                "segment": "CASH", "tick_paise": listings[sym[venue]]["tick_paise"], "available_shares": None}
    config = {"schema_version": "monitor.config/v1", "id": "%s.%s" % (sc.manifest["scenario_id"], req["symbol"]), "mode": "fixture", "source": source_id,
              "session_date_ist": date, "max_age_ms": max_age, "max_skew_ms": max_skew, "target_shares": target,
              "fees": {"schema_version": "monitor.cost/v1", "effective_date": date, "buy_bps": fees["buy_bps"], "sell_bps": fees["sell_bps"]},
              "pairs": [{"nse": native_leg("NSE"), "bse": native_leg("BSE")}]}
    config_bytes = (json.dumps(config, indent=1, sort_keys=True) + "\n").encode()
    feed_bytes = "".join(json.dumps(q, sort_keys=True) + "\n" for q in quotes).encode()
    inputs = {"config_sha256": hashlib.sha256(config_bytes).hexdigest(), "feed_sha256": hashlib.sha256(feed_bytes).hexdigest()}
    data_hash = lib.canon.hash_value(inputs)
    job = rd / "jobs" / data_hash.split(":")[1][:24]
    job.mkdir(parents=True, exist_ok=True)
    (job / "config.json").write_bytes(config_bytes)
    (job / "quotes.jsonl").write_bytes(feed_bytes)
    out = job / "report.json"
    if out.exists():
        out.unlink()
    rc, _stdout, status = _native(["replay", "-config", str(job / "config.json"), "-feed", str(job / "quotes.jsonl"), "-out", str(out)])
    if rc != 0 or status.get("status") not in ("complete", "partial"):
        _fail(rc, status)
    report = json.loads(out.read_text("utf-8"))
    if report.get("schema_version") != "monitor.report/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report schema %r" % report.get("schema_version"))
    mapping = proj["native_listing_to_listing_id"]
    events = report["events"]
    if len(events) != 2 * report["statistics"]["aligned_pairs"]:
        raise AdapterError("CONTRACT_MISMATCH", "native report has %d events for %d aligned pairs" % (len(events), report["statistics"]["aligned_pairs"]))
    observations = []
    for i in range(0, len(events), 2):
        directions = []
        for ev in events[i:i + 2]:
            if ev.get("schema_version") != "monitor.discrepancy/v1" or ev["match_key"]["isin"] != sym["isin"]:
                raise AdapterError("CONTRACT_MISMATCH", "unexpected native event", ev)
            ask, bid = _leg(ev["buy"], mapping), _leg(ev["sell"], mapping)   # native "buy" leg lifts an ask; native "sell" leg hits a bid
            directions.append({"direction": "%s_ask_vs_%s_bid" % (ask["venue"], bid["venue"]), "native_event_id": ev["id"],
                               "ask_leg": ask, "bid_leg": bid, "matched_shares": ev["shares"], "gross_paise": ev["gross_paise"],
                               "fee_paise": ask["fee_paise"] + bid["fee_paise"], "estimated_net_paise": ev["estimated_net_paise"],
                               "feasibility_flags": ev["feasibility_flags"]})
        if {d["direction"] for d in directions} != {"NSE_ask_vs_BSE_bid", "BSE_ask_vs_NSE_bid"}:
            raise AdapterError("CONTRACT_MISMATCH", "native events are not one NSE->BSE and one BSE->NSE direction per aligned pair")
        first = events[i]
        by_venue = {d["ask_leg"]["venue"]: d["ask_leg"]["quote_event_id"] for d in directions}
        observations.append({"observed_at": first["observed_at"], "oldest_age_ms": first["oldest_age_ms"], "exchange_skew_ms": first["exchange_skew_ms"],
                             "nse_quote_event_id": by_venue["NSE"], "bse_quote_event_id": by_venue["BSE"], "directions": directions})
    venue_of = {q["id"]: q["venue"] for q in quotes}
    diagnostics = [{"line": d["line"], "quote_event_id": d["quote_id"], "venue": venue_of.get(d["quote_id"]), "code": d["code"]} for d in report["diagnostics"]]
    result = {"symbol": req["symbol"], "isin": sym["isin"], "listings": {"NSE": sym["NSE"], "BSE": sym["BSE"]}, "sources": sources,
              "window": {"from": req["from"], "to": req["to"], "session_date_ist": date},
              "parameters": {"target_shares": target, "max_age_ms": max_age, "max_skew_ms": max_skew},
              "fees": {"ask_leg_fee_bps": fees["buy_bps"], "bid_leg_fee_bps": fees["sell_bps"], "policy_revision": fees["revision"], "schedules": fees["schedules"],
                       "effective_ppm_x1e6": fees["effective_ppm_x1e6"],
                       "simplification": "flat bps per leg = ceil of the larger of the two venue schedules' proportional rates (rate_ppm components plus GST on their proportional base); flat per-trade charges (dp_charges) and brokerage caps are ignored; the component then applies ceil(notional * bps / 10000) per leg"},
              "status": report["status"], "observations": observations, "diagnostics": diagnostics, "statistics": report["statistics"],
              "unmatched": [k["isin"] for k in report.get("unmatched_pairs", [])],
              "matched_size_shares": report["matched_size_shares"], "observed_positive_spans_ms": report["observed_positive_spans_ms"],
              "inventory": "unknown (available_shares is null for both venues, so every direction carries inventory_unknown)",
              "duplicate_event_ids_dropped": sorted(e for venue in ("NSE", "BSE")
                                                    for e in proj["duplicate_event_ids_dropped"].get("%s.%s.%s" % (venue, req["symbol"], sources[venue]), [])),
              "injected_faults": injected, "executable": False,
              "native": {"job_id": report["job_id"], "report_schema": report["schema_version"], "config_id": config["id"], "config_source": source_id}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": None, "native_schema": "monitor.report/v1",
                         "result_hash": lib.canon.hash_value(result), "temporal_splits": [], "native_job_id": report["job_id"],
                         "scenario_manifest_hash": proj["scenario_manifest_hash"], **inputs},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    """Real native call: replay the component's own fixture (checked-in config and feed in the copied source)."""
    src = lib.build_dir(NAME) / "src" / "fixtures"
    rc, stdout, status = _native(["replay", "-config", str(src / "config.json"), "-feed", str(src / "quotes.jsonl")])
    ok = rc == 0 and status.get("status") in ("complete", "partial") and json.loads(stdout).get("schema_version") == "monitor.report/v1"
    return {"status": "ok" if ok else "degraded",
            "native": {"rc": rc, "status": status.get("status"), "rows": status.get("rows"), "aligned_pairs": status.get("aligned_pairs"),
                       "job_id": status.get("job_id"), "projected": (lib.run_dir(NAME) / "projection.json").exists()}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["discrepancy"], "writes": [], "symbols": sorted(proj["symbols"]), "sources": proj["sources"],
            "native": {"subcommands": ["replay"], "formats": ["json", "prometheus"], "schemas": NATIVE}}


def selftest(_req: dict) -> dict:
    start = lib.parse_utc(lib.Scenario().clock_start)
    r = discrepancy({"symbol": "FIXCO", "from": lib.format_utc(start), "to": lib.format_utc(start + dt.timedelta(seconds=10))})
    return {"status": r["result"]["status"], "aligned_pairs": r["result"]["statistics"]["aligned_pairs"], "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "discrepancy": discrepancy, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.nse-bse-price-monitor/v1")

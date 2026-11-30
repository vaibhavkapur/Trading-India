#!/usr/bin/env python3
"""Adapter: market-data-aggregator (#24) — per-source normalised quotes, gaps and feed health.

The component has no runtime input: it replays a bundle embedded at compile time. So

  build    projects the scenario quote stream into the four broker wire formats (wire.py) inside the
           private source copy and compiles the binary with that bundle embedded;
  project  checks the embedded bundle still equals the current scenario, runs the real
           `aggregator stream` and `aggregator demo` once and stores their output under the run dir;
  events / snapshot / health   are served from that stored native output, never from the scenario file.
"""
from __future__ import annotations

import bisect
import concurrent.futures
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402
import wire  # noqa: E402

NAME = "market-data-aggregator"
EVENT_SCHEMA, RESULT_SCHEMA, GAP_SCHEMA = "mda.market_event/v1", "mda.replay_result/v1", "mda.feed_gap/v1"
NATIVE = [EVENT_SCHEMA, RESULT_SCHEMA, GAP_SCHEMA, "mda.replay/v1", "mda.instrument_map/v1", "mda.subscription/v1"]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "unsupported_capability": "UNSUPPORTED", "permission_denied": "DENIED",
                "source_unavailable": "UNAVAILABLE", "stale_input": "STALE", "quota_exceeded": "NATIVE_ERROR",
                "unknown_instrument": "NOT_FOUND", "cancelled": "UNAVAILABLE"}
MAX_LIMIT = 5000


# ----------------------------------------------------------------------------- build

def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "aggregator"


def _fixture_manifest() -> pathlib.Path:
    return lib.build_dir(NAME) / "fixture-manifest.json"


def _bundle() -> dict:
    try:
        return wire.build_bundle(lib, lib.Scenario())
    except wire.WireError as e:
        raise AdapterError("UNSUPPORTED", "scenario cannot be carried by the component's wire formats: %s" % e)


def build(_req: dict) -> dict:
    bundle = _bundle()
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    v1 = src / "fixtures" / "v1"
    for old in v1.iterdir():            # every file in v1/ is embedded, so the stock SYNTH bundle must go
        old.unlink()
    for name, data in bundle["files"].items():
        (v1 / name).write_bytes(data)
    lib.go_build(src, "./cmd/aggregator", _bin())
    sc = lib.Scenario()
    manifest = {"scenario_id": sc.manifest["scenario_id"], "scenario_manifest_hash": sc.manifest_hash,
                "binary_sha256": lib.file_sha256(_bin()), "files": wire.bundle_hashes(bundle["files"])}
    _fixture_manifest().write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return {"binary": str(_bin()), "sha256": manifest["binary_sha256"], "embedded_files": len(bundle["files"]),
            "embedded_bundle_sha256": canon.hash_value(manifest["files"]), "frames": bundle["frames"]}


# ----------------------------------------------------------------------------- native calls

def _native(args: list) -> bytes:
    if not _bin().exists():
        raise AdapterError("NOT_BUILT", "aggregator binary is not built (run the `build` op)")
    cp = lib.run([_bin(), *args], timeout=60, check=False)
    if cp.returncode != 0:
        text = cp.stderr.decode("utf-8", "replace").strip()
        try:
            native = json.loads(text.splitlines()[-1])
        except (ValueError, IndexError):
            native = {"stderr": text[-1000:]}
        code = native.get("code") if isinstance(native, dict) else None
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "aggregator %s failed: %s" % (args[0], code or "rc=%d" % cp.returncode),
                           {"native_code": code, "native_status": cp.returncode, "native": native})
    return cp.stdout


def _parse_stream(raw: bytes) -> list:
    out = []
    for n, line in enumerate(raw.decode("utf-8").splitlines()):
        if not line.strip():
            continue
        try:
            ev = canon.loads(line)      # rejects floats: the native stream is integers and strings only
        except canon.CanonError as e:
            raise AdapterError("CONTRACT_MISMATCH", "native stream line %d is not integer/string JSON: %s" % (n, e), {"line": n})
        if ev.get("schema_version") != EVENT_SCHEMA:
            raise AdapterError("CONTRACT_MISMATCH", "native stream line %d has schema_version %r (adapter is written for %s)"
                               % (n, ev.get("schema_version"), EVENT_SCHEMA), {"line": n})
        if ev.get("mode") != "fixture":
            raise AdapterError("CONTRACT_MISMATCH", "native event %s is not fixture mode" % ev.get("id"))
        out.append(ev)
    return out


def _parse_demo(raw: bytes) -> dict:
    try:
        doc = canon.loads(raw)
    except canon.CanonError as e:
        raise AdapterError("CONTRACT_MISMATCH", "native result is not integer/string JSON: %s" % e)
    if doc.get("schema_version") != RESULT_SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "native result has schema_version %r (adapter is written for %s)"
                           % (doc.get("schema_version"), RESULT_SCHEMA))
    if doc.get("mode") != "fixture" or doc.get("synthetic") is not True:
        raise AdapterError("CONTRACT_MISMATCH", "native result is not a synthetic fixture replay")
    for g in doc.get("recent_gaps") or []:
        if g.get("schema_version") != GAP_SCHEMA:
            raise AdapterError("CONTRACT_MISMATCH", "native gap has schema_version %r" % g.get("schema_version"))
    return doc


# ----------------------------------------------------------------------------- projection

def _ts(native_ts):
    return None if native_ts is None else lib.format_utc(lib.parse_utc(native_ts))


def _observed(ev: dict):
    """Native observation time: first of exchange, provider, last-trade time (market.Quote.Observed)."""
    for k in ("exchange_ts", "provider_ts", "last_trade_ts"):
        if ev.get(k) is not None:
            return _ts(ev[k])
    return None


def _listing(proj: dict, instrument: str, native) -> str:
    listing = proj["instrument_to_listing"].get(instrument)
    if listing is None:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument %r is not part of the projected scenario" % instrument, native)
    return listing


def _envelope(proj: dict, event_id: str, event_type: str, broker: str, occurred, received, schema: str, payload: dict) -> dict:
    return {"schema_version": "platform.event/v1", "event_id": event_id, "event_type": event_type, "mode": "fixture",
            "workspace_id": proj["workspace_id"], "scenario_id": proj["scenario_id"], "correlation_id": "mda_fixture_replay",
            "causation_id": None, "occurred_at": occurred, "received_at": received,
            "source": {"component": NAME, "broker": broker, "native_schema": schema}, "data_rights": "synthetic", "payload": payload}


def _quote_event(proj: dict, ev: dict) -> dict:
    if ev["source"] not in proj["provider_keys"] or ev["provider_key"] not in proj["provider_keys"][ev["source"]]:
        raise AdapterError("CONTRACT_MISMATCH", "native provider key %s/%s is not in the projection" % (ev["source"], ev.get("provider_key")), ev)
    depth = ev.get("depth") or {}
    bids, asks = depth.get("bids") or [], depth.get("asks") or []
    payload = {"listing_id": _listing(proj, ev["instrument"], ev), "bid_paise": ev["bid_paise"], "ask_paise": ev["ask_paise"],
               "bid_qty": bids[0]["quantity_shares"] if bids else None, "ask_qty": asks[0]["quantity_shares"] if asks else None,
               "last_paise": ev["last_paise"], "exchange_sequence": ev["sequence"]}
    return _envelope(proj, "evt_mda_" + ev["id"], "quote.observed", ev["source"], _observed(ev), _ts(ev["receive_ts"]), EVENT_SCHEMA, payload)


def _gap_events(proj: dict, gap: dict) -> list:
    """A native gap is per source (disconnect) or per instrument (queue_full). A source-wide gap is expanded
    to one quote.gap per listing that source is subscribed to, each pointing at the one native gap."""
    if gap["source"] not in proj["provider_keys"]:
        raise AdapterError("CONTRACT_MISMATCH", "native gap source %r is not in the projection" % gap["source"], gap)
    if gap.get("instrument"):
        listings, scope = [_listing(proj, gap["instrument"], gap)], "instrument"
    else:
        listings, scope = sorted(v["listing_id"] for v in proj["provider_keys"][gap["source"]].values()), "source"
    out = []
    for listing in listings:
        ex, _, _, sym = listing.split(":")[1:]
        out.append(_envelope(proj, "evt_mdagap_%s.%s.%s" % (gap["id"], ex, sym), "quote.gap", gap["source"], None, _ts(gap["at"]), GAP_SCHEMA,
                             {"listing_id": listing, "reason": gap["reason"], "expected_resume_after_ms": None,
                              "native_gap_id": gap["id"], "scope": scope}))
    return out


def _merge(proj: dict, stream: list, demo: dict) -> list:
    """Dense native-ordered list: stream events in emission order, each gap placed before the first event
    received at or after the gap instant. Entries are (received_at datetime, canonical event, native)."""
    items = [(lib.parse_utc(ev["receive_ts"]), _quote_event(proj, ev), ev) for ev in stream]
    times = [t for t, _, _ in items]
    if times != sorted(times):
        raise AdapterError("CONTRACT_MISMATCH", "native stream is not ordered by receive_ts")
    for gap in sorted(demo.get("recent_gaps") or [], key=lambda g: (lib.parse_utc(g["at"]), g["id"]), reverse=True):
        at = lib.parse_utc(gap["at"])
        pos = bisect.bisect_left(times, at)
        block = [(at, e, gap) for e in _gap_events(proj, gap)]
        items[pos:pos] = block
        times[pos:pos] = [at] * len(block)
    return items


def _validate_many(schema: str, docs: list, sample: int = 0) -> int:
    """Validate documents with the platform validator (one process each, in parallel). With `sample`, a large
    page is checked at evenly spaced positions; every event was already validated once by `project`."""
    if sample and len(docs) > sample:
        step = (len(docs) - 1) / float(sample - 1)
        docs = [docs[int(round(i * step))] for i in range(sample)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda d: lib.validate(schema, d), docs))
    return len(docs)


def _native_dir() -> pathlib.Path:
    return lib.run_dir(NAME) / "native"


def project(_req: dict) -> dict:
    """Verify the embedded bundle against the scenario, run the real replay once, store its native output."""
    sc = lib.Scenario()
    if not _bin().exists() or not _fixture_manifest().exists():
        raise AdapterError("NOT_BUILT", "aggregator is not built with the scenario embedded (run the `build` op)")
    built = json.loads(_fixture_manifest().read_text("utf-8"))
    bundle = _bundle()
    want = wire.bundle_hashes(bundle["files"])
    v1 = lib.build_dir(NAME) / "src" / "fixtures" / "v1"
    on_disk = {p.name: lib.file_sha256(p) for p in sorted(v1.iterdir())} if v1.is_dir() else {}
    if built["files"] != want or on_disk != want or built["scenario_manifest_hash"] != sc.manifest_hash \
            or built["binary_sha256"] != lib.file_sha256(_bin()):
        raise AdapterError("NOT_BUILT", "the bundle embedded in the aggregator binary does not match the current scenario (run the `build` op)",
                           {"built_for": built.get("scenario_manifest_hash"), "scenario": sc.manifest_hash})

    stream_raw, demo_raw = _native(["stream"]), _native(["demo"])
    stream, demo = _parse_stream(stream_raw), _parse_demo(demo_raw)
    nd = _native_dir()
    nd.mkdir(parents=True, exist_ok=True)
    (nd / "stream.jsonl").write_bytes(stream_raw)
    (nd / "demo.json").write_bytes(demo_raw)

    rejected = {s: m["errors"] for s, m in demo["metrics"].items() if m["errors"]}
    frames = {s: demo["metrics"][s]["frames"] for s in wire.SOURCES}
    if rejected or demo.get("recent_rejections") or frames != bundle["frames"] or any(m["dropped"] or m["expired_queued"] for m in demo["metrics"].values()):
        raise AdapterError("NATIVE_ERROR", "the component rejected, dropped or expired projected frames",
                           {"errors": rejected, "frames_native": frames, "frames_projected": bundle["frames"],
                            "recent_rejections": demo.get("recent_rejections")})
    if demo["metrics"] and sum(m["snapshots_applied"] for m in demo["metrics"].values()) != len(stream):
        raise AdapterError("CONTRACT_MISMATCH", "native stream length differs from snapshots_applied")

    projection = {
        "scenario_id": sc.manifest["scenario_id"], "scenario_manifest_hash": sc.manifest_hash,
        "workspace_id": bundle["workspace_id"], "fresh_ms": bundle["fresh_ms"],
        "instrument_to_listing": bundle["instrument_to_listing"], "provider_keys": bundle["provider_keys"],
        "embedded_bundle_sha256": canon.hash_value(want), "embedded_files": len(want), "binary_sha256": built["binary_sha256"],
        "input_files": {"native/stream.jsonl": lib.file_sha256(nd / "stream.jsonl"), "native/demo.json": lib.file_sha256(nd / "demo.json")},
        "wire_losses": bundle["losses"],
        "native": {"replay_as_of": _ts(demo["as_of"]), "health": demo["health"], "stream_events": len(stream),
                   "gaps": len(demo.get("recent_gaps") or []),
                   "metrics": {s: {k: v for k, v in m.items() if k != "errors"} for s, m in sorted(demo["metrics"].items())}},
    }
    if projection["workspace_id"] is None:
        raise AdapterError("UNSUPPORTED", "scenario quote stream spans several workspaces; the native stream carries none")
    merged = _merge(projection, stream, demo)
    projection["events"] = len(merged)
    projection["validated_events"] = _validate_many("platform.event/v1", [e for _, e, _ in merged])
    (lib.run_dir(NAME) / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


class _State:
    """The stored native output, re-read and re-checked on every op."""

    def __init__(self):
        rd = lib.run_dir(NAME)
        pf = rd / "projection.json"
        if not pf.exists():
            raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
        self.proj = json.loads(pf.read_text("utf-8"))
        if self.proj.get("scenario_manifest_hash") != lib.Scenario().manifest_hash:
            raise AdapterError("STALE", "stored native output was produced for another scenario revision (run `build` and `project`)")
        raw = {}
        for rel, sha in self.proj["input_files"].items():
            f = rd / rel
            if not f.exists():
                raise AdapterError("UNAVAILABLE", "stored native output %s is missing (run the `project` op)" % rel)
            raw[rel] = f.read_bytes()
            if hashlib.sha256(raw[rel]).hexdigest() != sha:
                raise AdapterError("CONFLICT", "stored native output %s changed since `project`" % rel, {"expected_sha256": sha})
        self.stream = _parse_stream(raw["native/stream.jsonl"])
        self.demo = _parse_demo(raw["native/demo.json"])
        self.demo_sha256 = self.proj["input_files"]["native/demo.json"]
        self.items = _merge(self.proj, self.stream, self.demo)
        self.gaps = sorted(self.demo.get("recent_gaps") or [], key=lambda g: (lib.parse_utc(g["at"]), g["id"]))

    def disconnected(self, source: str, as_of) -> dict:
        """The native disconnect gap `source` is still inside at as_of, else None. A source is back when the
        native stream shows an event from it received after the gap instant."""
        current = None
        for gap in self.gaps:
            at = lib.parse_utc(gap["at"])
            if gap["source"] != source or gap["reason"] != "disconnect" or at > as_of:
                continue
            resumed = any(ev["source"] == source and at < lib.parse_utc(ev["receive_ts"]) <= as_of for ev in self.stream)
            current = None if resumed else gap
        return current


# ----------------------------------------------------------------------------- ops

def _int(req: dict, key: str, default: int, lo: int, hi: int) -> int:
    v = req.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or v > hi:
        raise AdapterError("INVALID_INPUT", "%s must be an integer in %d..%d, got %r" % (key, lo, hi, v))
    return v


def _only(req: dict, allowed: tuple) -> None:
    extra = sorted(set(req) - set(allowed))
    if extra:
        raise AdapterError("INVALID_INPUT", "unknown request field(s): %s" % ", ".join(extra))


def events(req: dict) -> dict:
    """Page through the native normalised stream. `after` is the number of entries already consumed."""
    _only(req, ("after", "limit"))
    st = _State()
    total = len(st.items)
    after = _int(req, "after", 0, 0, total)
    limit = _int(req, "limit", 500, 1, MAX_LIMIT)
    page = [e for _, e, _ in st.items[after:after + limit]]
    _validate_many("platform.event/v1", page, sample=48)
    nxt = after + len(page)
    return {"events": page, "next": nxt, "end": nxt >= total, "total": total,
            "_evidence": {"native_stream_sha256": st.proj["input_files"]["native/stream.jsonl"]}}


def _quality(st: _State, source: str, quote: dict, as_of) -> tuple:
    age = None
    if quote["occurred_at"] is not None:
        delta = as_of - lib.parse_utc(quote["occurred_at"])
        ms = (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
        age = ms if ms >= 0 else None          # a source time ahead of as_of is not an age
    if st.disconnected(source, as_of) is not None:
        return age, "gap"
    if age is None:
        return age, "unknown"
    if age > st.proj["fresh_ms"]:
        return age, "stale"
    if quote["payload"]["bid_paise"] is None or quote["payload"]["ask_paise"] is None:
        return age, "missing_side"
    return age, "fresh"


def snapshot(req: dict) -> dict:
    _only(req, ("listing_id", "as_of"))
    st = _State()
    listing = req.get("listing_id")
    if not isinstance(listing, str) or not listing:
        raise AdapterError("INVALID_INPUT", "listing_id is required")
    if listing not in st.proj["instrument_to_listing"].values():
        raise AdapterError("NOT_FOUND", "listing %s is not in the projected scenario" % listing)
    if "as_of" not in req:
        raise AdapterError("INVALID_INPUT", "as_of (UTC, Z) is required; the adapter never defaults to the wall clock")
    as_of = lib.parse_utc(req["as_of"])
    latest = {}
    for received, ev, native in st.items:
        if received > as_of:
            break
        if ev["event_type"] == "quote.observed" and ev["payload"]["listing_id"] == listing:
            latest[ev["source"]["broker"]] = (ev, native)      # the stream only carries accepted updates, so last wins
    quotes, used = [], []
    for source in sorted(latest):
        ev, native = latest[source]
        age, quality = _quality(st, source, ev, as_of)
        p = ev["payload"]
        quotes.append({"source": ev["source"], "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"], "bid_qty": p["bid_qty"],
                       "ask_qty": p["ask_qty"], "last_paise": p["last_paise"], "source_time": ev["occurred_at"],
                       "received_at": ev["received_at"], "exchange_sequence": p["exchange_sequence"], "age_ms": age, "quality": quality})
        used.append(native["id"])
    as_of_text = lib.format_utc(as_of)
    checksum = canon.hash_value({"listing_id": listing, "as_of": as_of_text, "native_event_ids": used})
    snap = {"schema_version": "platform.market_snapshot/v1", "snapshot_id": "snap_mda_" + checksum[7:39], "mode": "fixture",
            "listing_id": listing, "as_of": as_of_text, "quotes": quotes, "data_rights": "synthetic", "source_checksum": checksum}
    lib.validate("platform.market_snapshot/v1", snap)
    at_end = as_of == lib.parse_utc(st.demo["as_of"])
    instrument = next(k for k, v in st.proj["instrument_to_listing"].items() if v == listing)
    native_states = None
    if at_end:      # the component only publishes snapshot state for the end of the replay
        native_states = {k.split("/")[0]: {"state": v["state"], "observation_age_ms": v["observation_age_ms"], "event_id": v["event"]["id"]}
                         for k, v in st.demo["snapshots"].items() if k.split("/", 1)[1] == instrument}
    return {"snapshot": snap,
            "native": {"instrument": instrument, "event_ids": dict(zip(sorted(latest), used)), "fresh_ms": st.proj["fresh_ms"],
                       "disconnected_sources": [s for s in wire.SOURCES if st.disconnected(s, as_of) is not None],
                       "replay_as_of": _ts(st.demo["as_of"]), "end_of_replay_states": native_states}}


def health(req: dict) -> dict:
    """Feed health at `as_of` derived from the native stream and gaps, plus the component's own end-of-replay
    verdict. The component is run again here and must reproduce the stored result byte for byte."""
    _only(req, ("as_of",))
    live = _native(["demo"])
    st = _State()
    if hashlib.sha256(live).hexdigest() != st.demo_sha256:
        raise AdapterError("CONFLICT", "the aggregator no longer reproduces the stored replay result (run `build` and `project`)")
    end = lib.parse_utc(st.demo["as_of"])
    as_of = lib.parse_utc(req["as_of"]) if "as_of" in req else end
    sources = []
    for source in wire.SOURCES:
        seen = [ev for ev in st.stream if ev["source"] == source and lib.parse_utc(ev["receive_ts"]) <= as_of]
        gaps = [g for g in st.gaps if g["source"] == source and lib.parse_utc(g["at"]) <= as_of]
        open_gap = st.disconnected(source, as_of)
        last_by_instrument = {}
        for ev in seen:
            last_by_instrument[ev["instrument"]] = ev
        stale = []
        for instrument, ev in sorted(last_by_instrument.items()):
            observed = _observed(ev)
            if observed is not None and (as_of - lib.parse_utc(observed)).total_seconds() * 1000 > st.proj["fresh_ms"]:
                stale.append(_listing(st.proj, instrument, ev))
        sources.append({"source": source, "state": "disconnected" if open_gap is not None else "connected",
                        "events": len(seen), "last_received_at": _ts(seen[-1]["receive_ts"]) if seen else None,
                        "stale_listings": stale,
                        "gaps": [{"native_gap_id": g["id"], "reason": g["reason"], "at": _ts(g["at"]),
                                  "listing_id": _listing(st.proj, g["instrument"], g) if g.get("instrument") else None,
                                  "open": open_gap is not None and g["id"] == open_gap["id"]} for g in gaps]})
    degraded = any(s["state"] != "connected" or s["stale_listings"] for s in sources)
    if as_of == end and st.demo["health"] != "healthy":
        degraded = True
    return {"status": "degraded" if degraded else "ok", "as_of": lib.format_utc(as_of), "sources": sources,
            "native": {"replay_as_of": _ts(st.demo["as_of"]), "end_of_replay_health": st.demo["health"], "sources": st.demo["sources"],
                       "metrics": st.demo["metrics"], "queue_high_watermark": st.demo["queue_high_watermark"],
                       "reproduced_sha256": st.demo_sha256}}


def capabilities(_req: dict) -> dict:
    st = _State()
    products = {}
    for ev in st.stream:
        products.setdefault(ev["source"], ev["product"])
    return {"reads": ["events", "snapshot", "health"], "writes": [], "segments": ["CASH"],
            "native": {"schemas": NATIVE, "products": products,
                       "two_sided_sources": sorted({ev["source"] for ev in st.stream if ev["bid_paise"] is not None and ev["ask_paise"] is not None}),
                       "listings": sorted(st.proj["instrument_to_listing"].values()), "replay_as_of": _ts(st.demo["as_of"])}}


def selftest(_req: dict) -> dict:
    """Run the real `aggregator stream` and require it to reproduce the stored native stream exactly."""
    live = _native(["stream"])
    st = _State()
    same = hashlib.sha256(live).hexdigest() == st.proj["input_files"]["native/stream.jsonl"]
    if not same:
        raise AdapterError("CONFLICT", "the aggregator no longer reproduces the stored native stream (run `build` and `project`)")
    first = st.items[0][1]
    return {"reproduced": True, "native_events": len(st.stream), "events": len(st.items),
            "first_event": {"event_id": first["event_id"], "listing_id": first["payload"]["listing_id"], "last_paise": first["payload"]["last_paise"]}}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "events": events, "snapshot": snapshot, "health": health,
                    "capabilities": capabilities, "selftest": selftest}, NATIVE, "adapter.market-data-aggregator/v1")

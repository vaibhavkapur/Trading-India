#!/usr/bin/env python3
"""Adapter: tick-data-replay-engine (#27) — deterministic replay of the scenario quote stream.

The stock `replay` CLI can verify and run a recording but has no command that records custom ticks,
and `replay run` throws every delivered item away. The adapter therefore owns a small Go shim
(shim/main.go) that is copied into the private source copy at build time and calls the component's
own packages: `iatpshim record` (storage.WriteJSONLSegment + BuildManifest) and `iatpshim stream`
(engine.Replay, printing each DeliveredItem). Verification and health use the stock binary.
"""
from __future__ import annotations

import concurrent.futures
import datetime
import json
import pathlib
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "tick-data-replay-engine"
EVENT_SCHEMA, GAP_SCHEMA, CURSOR_SCHEMA, MANIFEST_SCHEMA = "trec.event/v1", "trec.gap/v1", "trec.cursor/v1", "trec.manifest/v1"
NATIVE = [EVENT_SCHEMA, MANIFEST_SCHEMA, CURSOR_SCHEMA, GAP_SCHEMA, "trec.fault_plan/v1", "trec.health/v1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "CHECKSUM_MISMATCH": "CONFLICT",
                "ORDER_VIOLATION": "NATIVE_ERROR", "CORRUPT_CHECKPOINT": "INVALID_INPUT", "PRIVATE_CAPTURE_REJECTED": "DENIED"}
FAULT_KINDS = ("drop", "delay", "duplicate", "disconnect_gap")
AXES = ("event_ts", "receive_ts")
_NATIVE_ERR = re.compile(r"error \[([A-Z_]*)\]: (.*)")


def _replay_bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "replay"


def _shim_bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "iatpshim"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    shim_dir = src / "cmd" / "iatpshim"
    shim_dir.mkdir(parents=True)
    shim_src = pathlib.Path(__file__).resolve().parent / "shim" / "main.go"
    shutil.copyfile(shim_src, shim_dir / "main.go")
    lib.go_build(src, "./cmd/replay", _replay_bin())
    lib.go_build(src, "./cmd/iatpshim", _shim_bin())
    return {"binary": str(_replay_bin()), "sha256": lib.file_sha256(_replay_bin()),
            "shim": {"binary": str(_shim_bin()), "sha256": lib.file_sha256(_shim_bin()), "source_sha256": lib.file_sha256(shim_src)}}


def _native(exe: pathlib.Path, args: list, timeout: float = 120) -> bytes:
    """Run a native command; a failure is mapped to an adapter code with the native code and message kept."""
    if not exe.exists():
        raise AdapterError("NOT_BUILT", "%s is not built (run the `build` op)" % exe.name)
    cp = lib.run([exe, *args], timeout=timeout, check=False)
    if cp.returncode != 0:
        text = cp.stderr.decode("utf-8", "replace").strip()
        m = None
        for line in reversed(text.splitlines()):
            m = _NATIVE_ERR.match(line)
            if m:
                break
        code, message = (m.group(1), m.group(2)) if m else (None, text[-600:])
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "%s %s failed: %s" % (exe.name, args[0], message),
                           {"native_code": code, "native_status": cp.returncode, "native_message": message})
    return cp.stdout


def _recording_dir() -> pathlib.Path:
    return lib.run_dir(NAME) / "recording"


def _manifest_path() -> pathlib.Path:
    return _recording_dir() / "manifest.json"


def _instrument(listing: dict) -> str:
    return "%s:CASH:%s" % (listing["exchange"], listing["symbol"])


def _plus_ms(ts: str, ms: int) -> str:
    return lib.format_utc(lib.parse_utc(ts) + datetime.timedelta(milliseconds=ms), millis=True)


def _unsealed_events(sc: "lib.Scenario") -> tuple:
    """One unsealed trec.event/v1 per scenario line, in file order (ordinal = 1-based line number)."""
    listings = {l["listing_id"]: _instrument(l) for l in sc.listings()}
    date = sc.manifest["market_date"]
    prov = {"data_rights": "synthetic", "synthetic": True, "capture_id": sc.manifest["scenario_id"],
            "source_schema_version": "platform.event/v1", "seed": sc.manifest["seed"], "generator_version": "iatp-adapter-v1"}
    if sc.manifest["data_rights"] != "synthetic" or sc.manifest["mode"] != "fixture":
        raise AdapterError("DENIED", "only a synthetic fixture scenario may be recorded")
    out, index = [], []
    for n, e in enumerate(sc.jsonl("quotes.jsonl"), start=1):
        p, src = e["payload"], e["source"]["broker"]
        inst = listings.get(p["listing_id"])
        if inst is None:
            raise AdapterError("CONTRACT_MISMATCH", "scenario listing %s has no native instrument id" % p["listing_id"])
        ev = {"schema_version": EVENT_SCHEMA, "ordinal": n}
        if e["occurred_at"] is not None:
            ev["event_ts"] = e["occurred_at"]
        ev.update({"receive_ts": e["received_at"], "ingest_ts": e["received_at"], "source": src, "instrument": inst,
                   "effective_date": date, "execution_mode": "fixture"})
        if p.get("exchange_sequence") is not None:
            ev["source_seq"] = p["exchange_sequence"]
        if e["event_type"] == "quote.observed":
            payload = {"currency": "INR", "price_unit": "paise", "qty_unit": "shares"}
            for k in ("last_paise", "bid_paise", "ask_paise", "bid_qty", "ask_qty"):
                if p.get(k) is not None:        # an unknown side is omitted, never written as zero
                    payload[k] = p[k]
            ev.update({"event_kind": "quote", "provenance": prov, "payload": payload})
        elif e["event_type"] == "quote.gap" and p.get("reason") == "disconnect":
            ev.update({"event_kind": "gap_marker", "provenance": prov,
                       "gap": {"schema_version": GAP_SCHEMA, "gap_id": "", "source": src, "instrument": inst, "reason": "source_disconnect",
                               "gap_start_ts": e["received_at"], "gap_end_ts": _plus_ms(e["received_at"], p["expected_resume_after_ms"]),
                               "detected_at_ordinal": n, "details": "scenario quote.gap %s" % e["event_id"]}})
        else:
            raise AdapterError("UNSUPPORTED", "scenario event %s (%s) has no native recording form" % (e["event_id"], e["event_type"]))
        out.append(ev)
        index.append(e)
    return out, index, listings


def _verify_native() -> dict:
    out = json.loads(_native(_replay_bin(), ["verify", "--manifest", _manifest_path()]).decode("utf-8"))
    if out.get("status") != "verified":
        raise AdapterError("CONTRACT_MISMATCH", "replay verify returned status %r" % out.get("status"), out)
    return out


def project(_req: dict) -> dict:
    """Record the scenario quote stream natively, verify it with the stock CLI, and check a full replay."""
    sc = lib.Scenario()
    events, scenario_events, listings = _unsealed_events(sc)
    rd = lib.run_dir(NAME)
    rec = _recording_dir()
    if rec.exists():
        shutil.rmtree(rec)
    rec.mkdir(parents=True)
    unsealed = rd / "recording-input.jsonl"
    unsealed.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events))
    _native(_shim_bin(), ["record", "--events", unsealed, "--out", rec, "--manifest-id", "mf_" + sc.manifest["scenario_id"],
                          "--recording-id", "rec_" + sc.manifest["scenario_id"], "--created-at", sc.manifest["virtual_clock"]["session_close"]])
    verified = _verify_native()
    if verified["total_events"] != len(events):
        raise AdapterError("CONTRACT_MISMATCH", "recording holds %s events, scenario has %d" % (verified["total_events"], len(events)), verified)

    sealed = [canon.loads(line) for line in (rec / "segment-001.jsonl").read_text("utf-8").splitlines() if line]
    ids, gaps, by_ordinal, seen, unfaultable = {}, {}, {}, set(), {}
    for native, scen in zip(sealed, scenario_events):
        if native["schema_version"] != EVENT_SCHEMA or native["ordinal"] != len(by_ordinal) + 1:
            raise AdapterError("CONTRACT_MISMATCH", "recorded event is not the trec.event/v1 the adapter wrote", native)
        ids[native["id"]] = scen["event_id"]
        by_ordinal[str(native["ordinal"])] = scen["event_id"]
        if native["event_kind"] == "gap_marker":
            gaps[native["gap"]["gap_id"]] = scen["event_id"]
            unfaultable[str(native["ordinal"])] = "recorded gap marker"
        elif scen["event_id"] in seen:
            unfaultable[str(native["ordinal"])] = "duplicate of an earlier recorded event (skipped by native dedup)"
        seen.add(scen["event_id"])
    manifest = json.loads(_manifest_path().read_text("utf-8"))
    if manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "manifest schema_version %r" % manifest.get("schema_version"))
    workspaces = sorted({e["workspace_id"] for e in scenario_events})
    if len(workspaces) != 1:
        raise AdapterError("UNSUPPORTED", "scenario quote stream spans several workspaces; the native recording carries none")
    projection = {
        "scenario_id": sc.manifest["scenario_id"], "scenario_manifest_hash": sc.manifest_hash, "workspace_id": workspaces[0],
        "instrument_to_listing": {v: k for k, v in listings.items()},
        "native_event_id_to_event_id": ids, "native_gap_id_to_event_id": gaps, "ordinal_to_event_id": by_ordinal,
        "unfaultable_ordinals": unfaultable, "total_events": len(events),
        "manifest": {"manifest_id": manifest["manifest_id"], "manifest_sha256": manifest["manifest_sha256"], "format": manifest["format"]},
        "native_verify": verified,
        "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in [unsealed] + sorted(rec.iterdir())},
    }
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")

    # The shim must deliver exactly what the stock `replay run` would have delivered (same running stream hash),
    # and every delivered event must be a valid canonical event.
    checks = {}
    for axis in AXES:
        stock = canon.loads(_native(_replay_bin(), ["run", "--manifest", _manifest_path(), "--axis", axis]))
        items, result = _stream(["--axis", axis])
        if stock["metrics"]["stream_sha256"] != result["metrics"]["stream_sha256"] or not result["metrics"]["completed"]:
            raise AdapterError("CONTRACT_MISMATCH", "shim stream differs from stock `replay run` on axis %s" % axis,
                               {"stock": stock["metrics"]["stream_sha256"], "shim": result["metrics"]["stream_sha256"]})
        converted = [_item(projection, it) for it in items]
        checks[axis] = {"stream_sha256": result["metrics"]["stream_sha256"], "items": len(items),
                        "events_delivered": result["metrics"]["events_delivered"], "gaps_emitted": result["metrics"]["gaps_emitted"],
                        "duplicates_skipped": result["metrics"]["duplicates_skipped"]}
        if axis == "receive_ts":
            checks[axis]["validated_events"] = _validate_many([c["event"] for c in converted if c["event"] is not None])
    projection["replay_checks"] = checks
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return {k: v for k, v in projection.items() if k not in ("native_event_id_to_event_id", "ordinal_to_event_id")}


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists() or not _manifest_path().exists():
        raise AdapterError("UNAVAILABLE", "scenario not recorded yet (run the `project` op)")
    proj = json.loads(f.read_text("utf-8"))
    if proj.get("scenario_manifest_hash") != lib.Scenario().manifest_hash:
        raise AdapterError("STALE", "the recording was made from another scenario revision (run the `project` op)")
    return proj


def _stream(args: list) -> tuple:
    raw = _native(_shim_bin(), ["stream", "--manifest", _manifest_path(), *args])
    items, result = [], None
    for line in raw.decode("utf-8").splitlines():
        if not line:
            continue
        try:
            doc = canon.loads(line)
        except canon.CanonError as e:
            raise AdapterError("CONTRACT_MISMATCH", "native replay output is not integer/string JSON: %s" % e)
        if "item" in doc:
            items.append(doc["item"])
        else:
            result = doc["result"]
    if result is None:
        raise AdapterError("NATIVE_ERROR", "replay ended without a result")
    if result["cursor"].get("schema_version") != CURSOR_SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "native cursor schema_version %r" % result["cursor"].get("schema_version"))
    return items, result


def _ts(native_ts):
    return None if native_ts is None else lib.format_utc(lib.parse_utc(native_ts))


def _listing(proj: dict, instrument: str, native) -> str:
    listing = proj["instrument_to_listing"].get(instrument)
    if listing is None:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument %r is not part of the recorded scenario" % instrument, native)
    return listing


def _item(proj: dict, it: dict) -> dict:
    """One native DeliveredItem -> the contract item. Exactly one of event / gap is set, as natively."""
    out = {"delivery_seq": it["delivery_seq"], "virtual_clock_ts": _ts(it["virtual_clock_ts"]), "scheduled_ts": _ts(it["scheduled_ts"]),
           "injected_fault": it.get("injected_fault"), "used_receive_fallback": bool(it.get("used_receive_fallback", False)),
           "ordinal": None, "event": None, "gap": None}
    ev, gap = it.get("event"), it.get("gap")
    if (ev is None) == (gap is None):
        raise AdapterError("CONTRACT_MISMATCH", "native delivered item must hold exactly one of event and gap", it)
    if ev is not None:
        if ev.get("schema_version") != EVENT_SCHEMA or ev.get("execution_mode") != "fixture":
            raise AdapterError("CONTRACT_MISMATCH", "delivered event is not a fixture %s" % EVENT_SCHEMA, ev)
        event_id = proj["native_event_id_to_event_id"].get(ev["id"])
        if event_id is None:
            raise AdapterError("CONTRACT_MISMATCH", "native event id %s is not part of the recorded scenario" % ev["id"], ev)
        p = ev.get("payload") or {}
        out["ordinal"] = ev["ordinal"]
        out["event"] = {
            "schema_version": "platform.event/v1", "event_id": event_id, "event_type": "quote.observed", "mode": "fixture",
            "workspace_id": proj["workspace_id"], "scenario_id": proj["scenario_id"], "correlation_id": "trec_" + proj["manifest"]["manifest_id"],
            "causation_id": None, "occurred_at": _ts(ev.get("event_ts")), "received_at": _ts(ev["receive_ts"]),
            "source": {"component": NAME, "broker": ev["source"], "native_schema": EVENT_SCHEMA}, "data_rights": "synthetic",
            "payload": {"listing_id": _listing(proj, ev["instrument"], ev), "bid_paise": p.get("bid_paise"), "ask_paise": p.get("ask_paise"),
                        "bid_qty": p.get("bid_qty"), "ask_qty": p.get("ask_qty"), "last_paise": p.get("last_paise"),
                        "exchange_sequence": ev.get("source_seq")}}
        if ev.get("event_kind") != "quote":
            raise AdapterError("CONTRACT_MISMATCH", "delivered event kind %r is not one the adapter recorded" % ev.get("event_kind"), ev)
    else:
        if gap.get("schema_version") != GAP_SCHEMA:
            raise AdapterError("CONTRACT_MISMATCH", "delivered gap is not %s" % GAP_SCHEMA, gap)
        out["ordinal"] = gap["detected_at_ordinal"]
        out["gap"] = {"gap_id": gap["gap_id"], "reason": gap["reason"], "source": gap["source"], "listing_id": _listing(proj, gap["instrument"], gap),
                      "gap_start_ts": _ts(gap["gap_start_ts"]), "gap_end_ts": _ts(gap["gap_end_ts"]),
                      "detected_at_ordinal": gap["detected_at_ordinal"], "details": gap.get("details"),
                      "expected_seq": gap.get("expected_seq"), "observed_seq": gap.get("observed_seq"), "missing_count": gap.get("missing_count"),
                      "recorded": gap["gap_id"] in proj["native_gap_id_to_event_id"],
                      "event_id": proj["native_gap_id_to_event_id"].get(gap["gap_id"]), "native_schema": GAP_SCHEMA}
    return out


def _validate_many(docs: list, sample: int = 0) -> int:
    """Validate canonical events with the platform validator (one process each, in parallel). With `sample`, a
    long list is checked at evenly spaced positions; `project` validates every event of a full replay."""
    if sample and len(docs) > sample:
        step = (len(docs) - 1) / float(sample - 1)
        docs = [docs[int(round(i * step))] for i in range(sample)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda d: lib.validate("platform.event/v1", d), docs))
    return len(docs)


def _posint(v, name: str, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > hi:
        raise AdapterError("INVALID_INPUT", "%s must be an integer in 1..%d, got %r" % (name, hi, v))
    return v


def _fault_plan(proj: dict, faults) -> dict:
    if not isinstance(faults, list):
        raise AdapterError("INVALID_INPUT", "faults must be a list")
    rules = []
    for i, f in enumerate(faults):
        if not isinstance(f, dict) or set(f) - {"kind", "ordinal", "delay_ms"}:
            raise AdapterError("INVALID_INPUT", "fault %d must be {kind, ordinal, delay_ms?}" % i)
        if f.get("kind") not in FAULT_KINDS:
            raise AdapterError("INVALID_INPUT", "fault %d kind must be one of %s, got %r" % (i, ", ".join(FAULT_KINDS), f.get("kind")))
        ordinal = _posint(f.get("ordinal"), "fault %d ordinal" % i, proj["total_events"])
        if str(ordinal) in proj["unfaultable_ordinals"]:
            raise AdapterError("UNSUPPORTED", "the engine injects no fault at ordinal %d: %s" % (ordinal, proj["unfaultable_ordinals"][str(ordinal)]))
        rule = {"id": "f%d" % i, "kind": f["kind"], "target_ordinal": ordinal}
        if f["kind"] == "delay":
            rule["delay_ms"] = _posint(f.get("delay_ms"), "fault %d delay_ms" % i, 86400000)
        elif "delay_ms" in f:
            raise AdapterError("INVALID_INPUT", "fault %d: delay_ms only applies to kind=delay" % i)
        if f["kind"] == "drop":
            rule["emit_gap"] = True       # a drop is always made visible as a fault_injected_drop gap
        rules.append(rule)
    return {"schema_version": "trec.fault_plan/v1", "plan_id": "fp_iatp_" + canon.hash_value(rules)[7:23], "seed": 0, "rules": rules}


def replay(req: dict) -> dict:
    """Replay the recording on the virtual clock. Stateless: pass the returned cursor (and the same faults) to resume."""
    extra = sorted(set(req) - {"axis", "pause_after", "resume", "faults"})
    if extra:
        raise AdapterError("INVALID_INPUT", "unknown request field(s): %s (the clock is always virtual, speed 0)" % ", ".join(extra))
    axis = req.get("axis")
    if axis not in AXES:
        raise AdapterError("INVALID_INPUT", "axis must be event_ts or receive_ts, got %r" % (axis,))
    proj = _projection()
    args = ["--axis", axis]
    if req.get("pause_after") is not None:
        args += ["--pause-after", _posint(req["pause_after"], "pause_after", proj["total_events"])]
    work = pathlib.Path(tempfile.mkdtemp(prefix="replay-", dir=str(lib.run_dir(NAME))))
    try:
        plan = None
        if req.get("faults"):
            plan = _fault_plan(proj, req["faults"])
            (work / "faults.json").write_text(json.dumps(plan))
            args += ["--faults", work / "faults.json"]
        elif req.get("faults") is not None and not isinstance(req["faults"], list):
            raise AdapterError("INVALID_INPUT", "faults must be a list")
        if req.get("resume") is not None:
            cur = req["resume"]
            if not isinstance(cur, dict) or cur.get("schema_version") != CURSOR_SCHEMA:
                raise AdapterError("INVALID_INPUT", "resume must be a %s cursor returned by this op" % CURSOR_SCHEMA)
            (work / "cursor.json").write_bytes(canon.dumps(cur))
            args += ["--resume", work / "cursor.json"]
        items, result = _stream(args)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out_items = [_item(proj, it) for it in items]
    _validate_many([i["event"] for i in out_items if i["event"] is not None], sample=48)
    metrics = dict(result["metrics"])
    # Two native metrics are not functions of the recording: the wall time, and the consumer queue high-water mark
    # (it depends on goroutine scheduling). They are evidence, not part of the deterministic result.
    wall_ns = metrics.pop("wall_elapsed_ns", None)
    queue_peak = metrics.pop("queue_high_watermark", None)
    return {"items": out_items, "cursor": result["cursor"], "metrics": metrics, "axis": axis,
            "recording": dict(proj["manifest"], total_events=proj["total_events"]),
            "fault_plan": plan,
            "_evidence": {"wall_elapsed_ns": wall_ns, "queue_high_watermark": queue_peak, "clock": "virtual", "speed_factor": 0}}


def verify(_req: dict) -> dict:
    """Stock `replay verify` over the recording: manifest checksum, segment sha256 and the per-event hash chain."""
    proj = _projection()
    native = _verify_native()
    if native["manifest_sha256"] != proj["manifest"]["manifest_sha256"]:
        raise AdapterError("CONFLICT", "the recording on disk is not the one `project` recorded", native)
    return {"ok": True, "total_events": native["total_events"], "manifest_sha256": native["manifest_sha256"], "native": native}


def health(_req: dict) -> dict:
    native = canon.loads(_native(_replay_bin(), ["health", "--manifest", _manifest_path() if _manifest_path().exists() else ""]))
    if native.get("schema_version") != "trec.health/v1":
        raise AdapterError("CONTRACT_MISMATCH", "native health schema_version %r" % native.get("schema_version"))
    ok = native.get("status") == "ok" and native.get("manifest_status") == "verified" and native.get("network_enabled") is False \
        and native.get("execution_mode") == "fixture"
    checked = native.pop("checked_at_utc", None)             # wall clock: evidence only
    return {"status": "ok" if ok else "degraded", "native": native, "_evidence": {"checked_at_utc": checked}}


def capabilities(_req: dict) -> dict:
    native = canon.loads(_native(_replay_bin(), ["health", "--manifest", ""]))
    return {"reads": ["replay", "verify"], "writes": [], "axes": list(AXES), "fault_kinds": list(FAULT_KINDS), "clock": "virtual",
            "native": {"capabilities": native.get("capabilities"), "network_enabled": native.get("network_enabled")}}


def selftest(_req: dict) -> dict:
    """Verify the recording and replay its first three events."""
    v = verify({})
    r = replay({"axis": "receive_ts", "pause_after": 3})
    first = r["items"][0]["event"]
    return {"verified": v["ok"], "total_events": v["total_events"], "items": len(r["items"]), "paused": r["metrics"]["paused"],
            "first_event": {"event_id": first["event_id"], "listing_id": first["payload"]["listing_id"], "last_paise": first["payload"]["last_paise"]}}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "replay": replay, "verify": verify, "health": health,
                    "capabilities": capabilities, "selftest": selftest}, NATIVE, "adapter.tick-data-replay-engine/v1")

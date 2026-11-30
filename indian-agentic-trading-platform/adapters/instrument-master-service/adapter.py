#!/usr/bin/env python3
"""Adapter: instrument-master-service (#26) — effective-dated listing and broker-token resolution."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import pathlib
import sys
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "instrument-master-service"
NATIVE = ["instrument-master schema_version 1", "im1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "NOT_FOUND": "NOT_FOUND", "AMBIGUOUS_LOOKUP": "AMBIGUOUS",
                "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "PERMISSION_DENIED": "DENIED",
                "STALE_INPUT": "STALE"}


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "imaster"


def _env() -> dict:
    return lib.clean_env({"IM_DATA_DIR": str(lib.run_dir(NAME) / "journal"), "IM_STORE": "file"})


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/imaster", _bin())
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


def _native_id(listing: dict) -> str:
    # zerodha rows force series EQ, and all brokers must agree, so every cash listing is EQ natively.
    return "im1:%s:CASH:EQ:isin-%s" % (listing["exchange"], listing["isin"])


def _inr(paise: int) -> str:
    return lib.paise_to_inr(paise)


def _broker_files(listings: list) -> dict:
    tok = lambda l, b: next(t["token"] for t in l["broker_tokens"] if t["broker"] == b)  # noqa: E731
    z = io.StringIO()
    w = csv.writer(z, lineterminator="\n")
    w.writerow(["instrument_token", "tradingsymbol", "name", "expiry", "strike", "tick_size", "lot_size", "instrument_type", "segment", "exchange"])
    for l in listings:
        w.writerow([tok(l, "zerodha"), l["symbol"], l["symbol"], "", "", _inr(l["tick_paise"]), l["lot_size"], "EQ", l["exchange"], l["exchange"]])
    g = io.StringIO()
    w = csv.writer(g, lineterminator="\n")
    w.writerow(["exchange", "exchange_token", "trading_symbol", "instrument_type", "segment", "series", "isin", "underlying_symbol",
                "expiry_date", "strike_price", "lot_size", "tick_size"])
    for l in listings:
        w.writerow([l["exchange"], tok(l, "groww"), l["symbol"], "EQ", "CASH", "EQ", l["isin"], "", "", "", l["lot_size"], _inr(l["tick_paise"])])
    d = io.StringIO()
    w = csv.writer(d, lineterminator="\n")
    w.writerow(["EXCH_ID", "SEGMENT", "SECURITY_ID", "INSTRUMENT", "SYMBOL_NAME", "SERIES", "ISIN", "LOT_SIZE", "TICK_SIZE"])
    for l in listings:
        w.writerow([l["exchange"], "E", tok(l, "dhan"), "EQUITY", l["symbol"], "EQ", l["isin"], l["lot_size"], _inr(l["tick_paise"])])
    u = [{"exchange": l["exchange"], "segment": l["exchange"] + "_EQ", "instrument_type": "EQ", "trading_symbol": l["symbol"],
          "isin": l["isin"], "instrument_key": tok(l, "upstox"), "tick_size": l["tick_paise"], "lot_size": l["lot_size"]} for l in listings]
    return {"zerodha.csv": z.getvalue().encode(), "groww.csv": g.getvalue().encode(), "dhan.csv": d.getvalue().encode(),
            "upstox.json": (json.dumps(u, indent=1) + "\n").encode()}


def project(_req: dict) -> dict:
    """Generate broker-native snapshot files from the scenario and apply them to a private journal."""
    sc = lib.Scenario()
    inst = sc.json("instruments.json")
    rd = lib.run_dir(NAME)
    lib.run([_bin(), "init"], env=_env(), timeout=30)
    mapping, applied = {}, []
    for snap in sorted(inst["snapshots"], key=lambda s: s["effective_date"]):
        date = snap["effective_date"]
        d = rd / "input" / date
        d.mkdir(parents=True, exist_ok=True)
        files = _broker_files(snap["listings"])
        sources = []
        for fname, data in files.items():
            (d / fname).write_bytes(data)
            sources.append({"broker": fname.split(".")[0], "source_version": "%s-%s" % (sc.manifest["scenario_id"], date),
                            "observed_at": date + "T03:00:00Z", "file": fname, "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"schema_version": 1, "mode": "fixture", "effective_date": date, "sources": sources}
        (d / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
        cp = lib.run([_bin(), "apply", str(d / "manifest.json")], env=_env(), timeout=40, check=False)
        review = _parse(cp.stdout)
        if "error" in review:
            code = review["error"].get("code")
            # Re-projecting an already applied (older) snapshot is reported as STALE_INPUT by the component: that is idempotence.
            if code != "STALE_INPUT":
                raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "apply %s: %s" % (date, review["error"].get("message")), review)
            applied.append({"effective_date": date, "status": "already_applied"})
        else:
            applied.append({"effective_date": date, "status": review.get("status"), "revision": review.get("revision")})
        for l in snap["listings"]:
            mapping[_native_id(l)] = {"listing_id": l["listing_id"], "series": l["series"]}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "native_id_to_listing": mapping, "snapshots": applied,
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted((rd / "input").rglob("*")) if p.is_file()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _parse(raw: bytes) -> dict:
    lines = [ln for ln in raw.decode("utf-8", "replace").splitlines() if ln.strip()]
    if not lines:
        raise AdapterError("NATIVE_ERROR", "imaster printed nothing")
    try:
        return json.loads(lines[-1])
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "imaster printed non-JSON output", {"stdout": lines[-1][:500]})


def _request(path: str, params: dict) -> tuple:
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    cp = lib.run([_bin(), "request", path + "?" + q], env=_env(), timeout=30, check=False)
    out = _parse(cp.stdout)
    if "status" not in out:
        err = out.get("error", {})
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), err.get("message", "imaster request failed"), out)
    body = out.get("body") or {}
    if body.get("schema_version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for 1)" % body.get("schema_version"), body)
    return out["status"], body


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _to_ref(cand: dict, body: dict, names: dict, proj: dict) -> dict:
    m = proj["native_id_to_listing"].get(cand["id"])
    if m is None:
        raise AdapterError("CONTRACT_MISMATCH", "native id %s is not part of the projected scenario" % cand["id"], cand)
    tokens = [{"broker": mp["broker"], "token": mp["token"], "valid_from": mp["valid_from"], "valid_to": _inclusive(mp.get("valid_to"))}
              for mp in body.get("mappings", []) if mp["instrument_id"] == cand["id"]]
    tokens.sort(key=lambda t: t["broker"])
    spec = cand["contract_spec"]
    ref = {"schema_version": "platform.instrument_ref/v1", "listing_id": m["listing_id"], "isin": cand.get("isin"),
           "exchange": cand["exchange"], "segment": "CASH", "series": m["series"], "symbol": cand["symbol"],
           "name": names.get(cand.get("isin"), cand["symbol"]), "revision": 1,
           "valid_from": min([t["valid_from"] for t in tokens] or [body["effective_date"]]),
           "valid_to": None, "tick_paise": lib.inr_to_paise(spec["tick_inr"]), "lot_size": spec["lot_units"],
           "broker_tokens": tokens, "derivative": None}
    return ref


def _inclusive(valid_to):
    """Native valid_to is exclusive; the canonical field is the last valid date."""
    if valid_to is None:
        return None
    import datetime
    return (datetime.date.fromisoformat(valid_to) - datetime.timedelta(days=1)).isoformat()


def resolve(req: dict) -> dict:
    """Resolve by exactly one of: listing_id | symbol (+exchange) | broker+token. as_of (YYYY-MM-DD) is required."""
    as_of = req.get("as_of")
    if not isinstance(as_of, str) or len(as_of) != 10:
        raise AdapterError("INVALID_INPUT", "as_of (YYYY-MM-DD, Asia/Kolkata market date) is required; the adapter never defaults to today")
    keys = [k for k in ("listing_id", "symbol", "token") if req.get(k)]
    if len(keys) != 1:
        raise AdapterError("INVALID_INPUT", "supply exactly one of listing_id, symbol or broker+token")
    proj = _projection()
    sc = lib.Scenario()
    names = {s["isin"]: s["name"] for s in sc.json("instruments.json")["securities"]}
    if req.get("listing_id"):
        native = [nid for nid, m in proj["native_id_to_listing"].items() if m["listing_id"] == req["listing_id"]]
        if not native:
            raise AdapterError("NOT_FOUND", "listing %s is not in the scenario" % req["listing_id"])
        status, body = _request("/v1/instruments", {"id": native[0], "as_of": as_of})
    elif req.get("symbol"):
        status, body = _request("/v1/instruments", {"symbol": req["symbol"], "exchange": req.get("exchange"), "as_of": as_of})
    else:
        if not req.get("broker"):
            raise AdapterError("INVALID_INPUT", "broker is required with token")
        status, body = _request("/v1/mappings", {"token": req["token"], "broker": req["broker"], "as_of": as_of})
    evidence = {"_evidence": {"native_status": status}}
    if status == 409:
        result = body.get("result") or {}
        cands = [_to_ref(c, result, names, proj) for c in result.get("candidates", [])]
        raise AdapterError("AMBIGUOUS", "symbol matches %d listings; choose one" % len(cands),
                           {"native_code": body.get("error", {}).get("code"), "candidates": cands})
    if status != 200:
        err = body.get("error", {})
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), err.get("message", "lookup failed"),
                           {"native_code": err.get("code"), "native_status": status})
    refs = [_to_ref(c, body, names, proj) for c in body.get("candidates", [])]
    if len(refs) != 1:
        raise AdapterError("CONTRACT_MISMATCH", "native 200 with %d candidates" % len(refs), body)
    lib.validate("platform.instrument_ref/v1", refs[0])
    return {"instrument": refs[0], "as_of": as_of,
            "native": {"id": body["candidates"][0]["id"], "revision": body.get("revision"), "effective_date": body.get("effective_date")},
            **evidence}


def health(_req: dict) -> dict:
    status, body = _request("/health", {})
    return {"status": "ok" if status == 200 and body.get("status") == "ready" else "degraded", "native": body}


def capabilities(_req: dict) -> dict:
    status, body = _request("/v1/capabilities", {})
    return {"reads": ["resolve"], "writes": [], "segments": ["CASH"], "native": body}


def selftest(_req: dict) -> dict:
    r = resolve({"listing_id": "fixture:NSE:CASH:EQ:FIXCO", "as_of": lib.Scenario().manifest["market_date"]})
    return {"resolved": r["instrument"]["listing_id"], "tick_paise": r["instrument"]["tick_paise"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "resolve": resolve, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.instrument-master/v1")

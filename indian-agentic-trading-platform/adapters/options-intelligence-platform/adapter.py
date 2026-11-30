#!/usr/bin/env python3
"""Adapter: options-intelligence-platform (#20) — research-only option chain quality, parity, model IV/Greeks."""
from __future__ import annotations

import datetime
import decimal
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "options-intelligence-platform"
VERSION = "options-intelligence/v1"
NATIVE = [VERSION]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "unsupported_schema": "CONTRACT_MISMATCH", "permission_denied": "DENIED",
                "unsupported_capability": "UNSUPPORTED", "source_unavailable": "UNAVAILABLE", "unavailable_premium": "UNAVAILABLE"}
MAX_AGE_SECONDS, PARITY_TOLERANCE_INR, BASELINE_OFFSET_SECONDS = 30, "0.05", 300
MODEL_LABEL = "model-derived by the component (BSM with dividend yield, ACT/365F, IV bisected on the bid/ask mid); not an observed or vendor value"
GREEKS = (("iv", "iv_fraction"), ("delta", "delta_per_unit"), ("gamma", "gamma_per_inr"), ("vega", "vega_inr_per_vol_point"),
          ("theta", "theta_inr_per_day"), ("rho", "rho_inr_per_rate_point"))
LIMITATIONS = [
    "Synthetic research chain. Model IV and Greeks are per underlying unit, derived by the component from the mid, and are labelled model output.",
    "OI and OI delta are in underlying units as given by the chain; the OI baseline instant is an adapter placeholder.",
    "lot_size_units is the chain's per-contract lot size; the component's own lot (native_lot_units) comes from a listing-date schedule.",
    "Research output only: nothing here is an order, a recommendation or an executable instruction.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src(), extra_ignore=("web",))
    return {"source": str(_src()), "python": sys.executable, "third_party_packages": []}


def _dec(s: str) -> str:
    return format(decimal.Decimal(s), "f")


def _drive(bundle: pathlib.Path) -> dict:
    if not (_src() / "src" / "options_intel").is_dir():
        raise AdapterError("NOT_BUILT", "options-intelligence-platform is not built (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1"})
    cp = lib.run([sys.executable, pathlib.Path(__file__).with_name("driver.py")], env=env,
                 stdin=json.dumps({"bundle": str(bundle), "mode": "fixture"}).encode(), timeout=60)
    try:
        out = json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1], parse_float=_dec)
    except (ValueError, IndexError):
        raise AdapterError("NATIVE_ERROR", "driver printed no JSON", {"stdout": cp.stdout.decode("utf-8", "replace")[-800:]})
    if not out["ok"]:
        e = out["error"]
        raise AdapterError(NATIVE_CODES.get(e["code"], "NATIVE_ERROR"), e["message"], {"native_code": e["code"]})
    if out["native"].get("schema_version") != VERSION:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for %s)"
                           % (out["native"].get("schema_version"), VERSION))
    return out["native"]


def _chain() -> dict:
    chain = lib.Scenario().json("options_chain.json")
    if chain.get("schema_version") != "scenario.options_chain/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected options chain schema %r" % chain.get("schema_version"))
    return chain


def _bundle_path() -> pathlib.Path:
    return lib.run_dir(NAME) / "input" / "bundle.json"


def _rate(bps: int) -> str:
    return "%d.%04d" % (bps // 10000, bps % 10000)


def _native_id(r: dict) -> str:
    return "OPT:NIFTY:%s:%s:%s00" % (r["expiry"].replace("-", ""), r["right"][0], lib.paise_to_inr(r["strike_paise"]))


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    chain = _chain()
    rows = chain["contracts"]
    as_of = lib.parse_utc(chain["as_of"])
    base_as_of = as_of - datetime.timedelta(seconds=BASELINE_OFFSET_SECONDS)
    base_observed = lib.format_utc(base_as_of - datetime.timedelta(seconds=2))
    base_ingested = lib.format_utc(base_as_of - datetime.timedelta(seconds=1))
    contracts, quotes, base_quotes, mapping, filtered = [], [], [], {}, []
    for r in rows:
        contracts.append({"key": r["contract_id"], "expiry": r["expiry"], "strike": lib.paise_to_inr(r["strike_paise"]),
                          "right": r["right"], "listed": r["listed_on"]})
        mapping[_native_id(r)] = {"contract_id": r["contract_id"], "lot_size": r["lot_size"]}
        if r["status"] != "live" or r["observed_at"] is None:
            filtered.append({"contract_id": r["contract_id"], "action": "listed_without_quote",
                             "reason": "expired: the chain has no quote; the component flags it expired/missing_quote itself"})
            continue
        quotes.append({"key": r["contract_id"], "observed_at": r["observed_at"], "ingested_at": r["ingested_at"],
                       "bid_inr": lib.paise_to_inr(r["bid_paise"]), "ask_inr": lib.paise_to_inr(r["ask_paise"]), "oi": r["oi"],
                       "vendor": {"iv_pct": "%d.%02d" % (r["iv_bps"] // 100, r["iv_bps"] % 100)}})
        base_quotes.append({"key": r["contract_id"], "observed_at": base_observed, "ingested_at": base_ingested,
                            "bid_inr": None, "ask_inr": None, "oi": r["prev_oi"], "vendor": {}})
    lots = sorted({r["lot_size"] for r in rows})
    schedule_lot = max(lots, key=lambda n: sum(1 for r in rows if r["lot_size"] == n))   # the lot most contracts carry
    source = "fixture-flagship-options-chain"
    bundle = {"schema_version": VERSION, "mode": "fixture", "universe": "NSE:NIFTY",
              "settings": {"rate": _rate(chain["risk_free_bps"]), "dividend_yield": _rate(chain["dividend_yield_bps"]),
                           "max_age_seconds": MAX_AGE_SECONDS, "parity_tolerance_inr": PARITY_TOLERANCE_INR},
              "lot_history": [{"from": "2020-01-01", "until": "2099-01-01", "lot": schedule_lot}],
              "contracts": contracts,
              "previous": {"schema_version": VERSION, "as_of": lib.format_utc(base_as_of), "source": source, "spot_inr": None,
                           "spot_observed_at": None, "oi_unit": "underlying_units", "quotes": base_quotes},
              "current": {"schema_version": VERSION, "as_of": chain["as_of"], "source": source,
                          "spot_inr": lib.paise_to_inr(chain["spot_paise"]), "spot_observed_at": chain["as_of"],
                          "oi_unit": "underlying_units", "quotes": quotes}}
    path = _bundle_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n")
    rd = lib.run_dir(NAME)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "chain_as_of": chain["as_of"], "native_id_to_contract": mapping,
                  "filtered": filtered,
                  "lot_schedule": {"lot": schedule_lot, "unrepresentable_per_contract_lots": [
                      {"contract_id": r["contract_id"], "chain_lot_size": r["lot_size"], "native_lot": schedule_lot}
                      for r in rows if r["lot_size"] != schedule_lot]},
                  "adapter_assumptions": {"max_age_seconds": MAX_AGE_SECONDS, "parity_tolerance_inr": PARITY_TOLERANCE_INR,
                                          "oi_baseline_as_of": lib.format_utc(base_as_of),
                                          "note": "the baseline instant is a placeholder (as-of minus %d s): the chain states prev_oi without a time; "
                                                  "spot_observed_at is the chain as-of" % BASELINE_OFFSET_SECONDS},
                  "dropped_chain_fields": ["bid_lots", "ask_lots", "tick_paise", "multiplier", "contract_version"],
                  "input_files": {str(path.relative_to(rd)): lib.file_sha256(path)}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists() or not _bundle_path().exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _paise(inr):
    return None if inr is None else lib.inr_to_paise(inr)


def _row(n: dict, proj: dict) -> dict:
    m = proj["native_id_to_contract"].get(n["contract_id"])
    if m is None or m["contract_id"] != n["provider_key"]:
        raise AdapterError("CONTRACT_MISMATCH", "native contract %s is not part of the projected chain" % n["contract_id"])
    model = {"origin": "model_derived", "status": n["model"]["status"]}
    for native, name in GREEKS:
        model[name] = n["model"][native]
    return {"contract_id": m["contract_id"], "native_contract_id": n["contract_id"], "expiry": n["expiry"],
            "strike_paise": lib.inr_to_paise(n["strike_inr"]), "right": {"C": "CE", "P": "PE"}[n["right"]],
            "lot_size_units": m["lot_size"], "native_lot_units": n["lot"], "lot_matches_native": m["lot_size"] == n["lot"],
            "observed": {"bid_paise": _paise(n["bid_inr"]), "ask_paise": _paise(n["ask_inr"]), "mid_paise": _paise(n["mid_inr"]),
                         "oi_units": n["oi"], "oi_delta_units": n["oi_delta"], "oi_status": n["oi_status"],
                         "observed_at": n["observed_at"], "ingested_at": n["ingested_at"],
                         "chain_iv_pct": n["vendor"].get("iv_pct")},
            "quality_flags": n["quality"]["flags"], "quote_age_seconds": n["quality"]["age_seconds"],
            "model": model, "parity_status": n["parity_status"]}


def chain(req: dict) -> dict:
    """chain {expiry?} -> per-contract rows, parity, term structure, alerts, summary from the native analysis."""
    extra = set(req) - {"expiry"}
    if extra:
        raise AdapterError("INVALID_INPUT", "unexpected field(s): %s" % ", ".join(sorted(extra)))
    proj = _projection()
    expiry = req.get("expiry")
    expiries = sorted({r["expiry"] for r in _chain()["contracts"]})
    if expiry is not None and expiry not in expiries:
        raise AdapterError("NOT_FOUND", "expiry %r is not in the chain (have %s)" % (expiry, ", ".join(expiries)))
    n = _drive(_bundle_path())
    keep = (lambda e: True) if expiry is None else (lambda e: e == expiry)
    rows = [_row(r, proj) for r in n["rows"] if keep(r["expiry"])]
    ids = {r["native_contract_id"]: r["contract_id"] for r in rows}
    parity = []
    for p in n["parity"]:
        if not keep(p["expiry"]):
            continue
        q = {"expiry": p["expiry"], "strike_paise": lib.inr_to_paise(p["strike_inr"]), "status": p["status"]}
        for k in ("low_inr", "high_inr", "theoretical_inr", "outside_interval_inr"):
            q["call_minus_put_" + k if k != "outside_interval_inr" else k] = p.get(k)
        parity.append(q)
    alerts = [{"code": a["code"], "contracts": [ids[c] for c in a["contracts"]]} for a in n["alerts"] if all(c in ids for c in a["contracts"])]
    term = [{"expiry": t["expiry"], "forward_inr": t["forward_inr"], "atm_strike_paise": _paise(t["atm_strike_inr"]),
             "model_atm_iv_fraction": t["atm_iv"]} for t in n["term_structure"] if keep(t["expiry"])]
    result = {"as_of": n["as_of"], "underlying": "NIFTY", "spot_paise": _paise(n["spot_inr"]), "oi_unit": n["oi_unit"],
              "expiry_filter": expiry, "model_basis": MODEL_LABEL,
              "observed_basis": "observed.* fields are the chain's own quotes and open interest, passed through the component unchanged",
              "rows": rows, "parity": parity, "term_structure": term, "alerts": alerts,
              "summary": {"scope": "whole chain (native summary; not narrowed by expiry_filter)", "rows_returned": len(rows), **n["summary"]},
              "settings": n["settings"],
              "native": {"schema_version": n["schema_version"], "snapshot_id": n["snapshot_id"], "previous_snapshot_id": n["previous_snapshot_id"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": VERSION, "result_hash": canon.hash_value(result), "temporal_splits": []},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    _projection()
    n = _drive(_bundle_path())
    return {"status": "ok" if n["mode"] == "fixture" and n["summary"]["priced"] > 0 else "degraded",
            "native": {"schema_version": n["schema_version"], "snapshot_id": n["snapshot_id"], "mode": n["mode"], "coverage": n["summary"]}}


def capabilities(_req: dict) -> dict:
    return {"reads": ["chain"], "writes": [], "research_only": True,
            "native": {"universe": "NSE:NIFTY", "quality_flags": ["expired", "missing_quote", "nonpositive_quote", "crossed_quote",
                                                                   "unknown_quote_time", "stale_input", "missing_spot", "stale_spot"],
                       "model": "BSM with dividend yield; IV from mid", "native_error_codes": sorted(NATIVE_CODES)}}


def selftest(_req: dict) -> dict:
    r = chain({"expiry": "2026-12-15"})["result"]
    row = next(x for x in r["rows"] if x["contract_id"] == "NIFTY-20261215-25000-CE")
    return {"rows": len(r["rows"]), "mid_paise": row["observed"]["mid_paise"], "model_status": row["model"]["status"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "chain": chain}, NATIVE, "adapter.options-intelligence-platform/v1")

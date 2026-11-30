#!/usr/bin/env python3
"""Adapter: fo-margin-optimization (#21) — research-only model margin estimate, preview-fixture comparison, ranked hedges."""
from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "fo-margin-optimization"
NATIVE = ["fo-margin-optimization schema_version 1.0"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "INVALID_LOT": "INVALID_INPUT", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED",
                "STALE_INPUT": "STALE", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "PERMISSION_DENIED": "DENIED", "RATE_LIMITED": "UNAVAILABLE"}
PINS = ["pydantic==2.14.4", "pydantic_core==2.50.5", "annotated-types==0.8.0", "typing-inspection==0.4.5", "typing_extensions==4.16.0"]
PREVIEW_LABEL = "synthetic preview fixture authored by the flagship"
PREVIEW_SOURCE_ID = "synthetic-preview-fixture-authored-by-the-flagship"
MODEL_ID, BOOK_ID = "synthetic-stress-v1", "synthetic-basket-preview"
CONTRACT_ID = re.compile(r"^NIFTY-(\d{4})(\d{2})(\d{2})-(\d{1,7})-(CE|PE)$")
UNUSABLE = {"crossed_quote": "bid above ask: no usable mid premium", "stale_quote": "observed 3 h before the chain as-of: premium not usable at the replay clock"}


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src())
    wheelhouse = lib.component_src(NAME) / ".wheelhouse"   # read-only use of the component's pinned wheels
    args = ["--no-index", "--find-links", str(wheelhouse)] if wheelhouse.is_dir() else []
    py = lib.make_venv(NAME, (3, 12), PINS, args)
    return {"python": str(py), "source": str(_src()), "pins": PINS, "offline_wheelhouse": bool(args)}


def _drive(payload: dict) -> dict:
    if not _py().exists() or not (_src() / "src").is_dir():
        raise AdapterError("NOT_BUILT", "fo-margin-optimization is not built (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1"})
    payload = dict(payload, mode="fixture")          # never live_read_only: that path calls api.kite.trade
    cp = lib.run([_py(), pathlib.Path(__file__).with_name("driver.py")], env=env, stdin=json.dumps(payload).encode(), timeout=60)
    try:
        out = json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1], parse_float=str)
    except (ValueError, IndexError):
        raise AdapterError("NATIVE_ERROR", "driver printed no JSON", {"stdout": cp.stdout.decode("utf-8", "replace")[-800:]})
    chain_as_of = _chain()["as_of"]
    if out["replay_time"].replace("+00:00", "Z") != chain_as_of:
        raise AdapterError("CONTRACT_MISMATCH", "component replay clock %s is not the chain as-of %s" % (out["replay_time"], chain_as_of))
    if not out["ok"]:
        e = out["error"]
        raise AdapterError(NATIVE_CODES.get(e["error_code"], "NATIVE_ERROR"), e["message"],
                           {"native_code": e["error_code"], "http_status": e["http_status"]})
    if out["native"].get("schema_version") != "1.0" or (out["model"], out["book"]) != (MODEL_ID, BOOK_ID):
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema/model markers", {k: out.get(k) for k in ("model", "book")})
    return out["native"]


def _chain() -> dict:
    chain = lib.Scenario().json("options_chain.json")
    if chain.get("schema_version") != "scenario.options_chain/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected options chain schema %r" % chain.get("schema_version"))
    return chain


def _authored() -> dict:
    doc = json.loads(pathlib.Path(__file__).with_name("previews.demo.json").read_text("utf-8"))
    if doc.get("label") != PREVIEW_LABEL or len(doc["baskets"]) > 2:
        raise AdapterError("INTERNAL", "previews.demo.json must carry the flagship label and at most two baskets")
    return doc


def _ist_date(ts: str) -> str:
    return (lib.parse_utc(ts) + datetime.timedelta(hours=5, minutes=30)).date().isoformat()


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    chain = _chain()
    rd = lib.run_dir(NAME)
    by_expiry, filtered, mapping = {}, [], {}
    for r in chain["contracts"]:
        fault = r.get("scenario_fault")
        if r["status"] != "live":
            filtered.append({"contract_id": r["contract_id"], "action": "omitted", "reason": "expired: no premium, and a native contract requires one"})
        elif fault in UNUSABLE or r["bid_paise"] is None or r["bid_paise"] >= r["ask_paise"]:
            filtered.append({"contract_id": r["contract_id"], "action": "omitted", "reason": UNUSABLE.get(fault, "no two-sided quote")})
        else:
            by_expiry.setdefault(r["expiry"], []).append(r)
    observed = sorted({r["observed_at"] for rows in by_expiry.values() for r in rows})
    ingested = sorted({r["ingested_at"] for rows in by_expiry.values() for r in rows})
    if len(observed) != 1 or len(ingested) != 1:
        raise AdapterError("CONTRACT_MISMATCH", "usable chain rows do not share one observation instant; a native market has exactly one")
    authored = _authored()
    files, markets = {}, {}
    for expiry, rows in sorted(by_expiry.items()):
        if len(rows) > 64:
            raise AdapterError("CONTRACT_MISMATCH", "expiry %s has %d contracts; the native market limit is 64" % (expiry, len(rows)))
        snapshot_id = "%s_options-chain_%s" % (sc.manifest["scenario_id"], expiry.replace("-", ""))
        contracts = []
        for r in rows:
            if (r["bid_paise"] + r["ask_paise"]) % 2:
                raise AdapterError("CONTRACT_MISMATCH", "mid of %s is not a whole number of paise" % r["contract_id"])
            contracts.append({"instrument_id": r["contract_id"], "underlying": "NIFTY", "exchange": "NFO", "kind": r["right"],
                              "strike_paise": r["strike_paise"], "premium_paise": (r["bid_paise"] + r["ask_paise"]) // 2,
                              "lot_units": r["lot_size"], "expiry": r["expiry"]})
            mapping[r["contract_id"]] = {"instrument_id": r["contract_id"], "expiry": expiry, "lot_size": r["lot_size"]}
        market = {"schema_version": "1.0", "snapshot_id": snapshot_id, "mode": "fixture", "source": "flagship-scenario-options-chain",
                  "effective_date": _ist_date(observed[0]), "observed_at": observed[0], "ingested_at": ingested[0],
                  "spot_paise": chain["spot_paise"], "contracts": contracts}
        d = rd / "input" / expiry
        d.mkdir(parents=True, exist_ok=True)
        (d / "market.v1.json").write_text(json.dumps(market, indent=1, sort_keys=True) + "\n")
        files[str((d / "market.v1.json").relative_to(rd))] = lib.file_sha256(d / "market.v1.json")
        markets[expiry] = {"snapshot_id": snapshot_id, "contracts": len(contracts), "preview_book": False}
        book_path = d / "previews.v1.json"
        if expiry == authored["expiry"]:
            if authored["chain_as_of"] != chain["as_of"]:
                raise AdapterError("CONTRACT_MISMATCH", "previews.demo.json was authored for another chain as-of")
            book = {"schema_version": "1.0", "snapshot_id": "flagship-demo-previews-v1", "mode": "fixture", "source": PREVIEW_SOURCE_ID,
                    "effective_date": market["effective_date"], "observed_at": observed[0], "ingested_at": ingested[0],
                    "market_snapshot_id": snapshot_id, "account_mode": "flat", "available_paise": authored["available_paise"],
                    "baskets": [{"legs": [{"instrument_id": l["contract_id"], "side": l["side"], "quantity": l["quantity_units"]} for l in b["legs"]],
                                 "initial_paise": b["initial_paise"], "required_paise": b["required_paise"], "components": b["components"]}
                                for b in authored["baskets"]]}
            book_path.write_text(json.dumps(book, indent=1, sort_keys=True) + "\n")
            files[str(book_path.relative_to(rd))] = lib.file_sha256(book_path)
            markets[expiry]["preview_book"] = True
        elif book_path.exists():
            book_path.unlink()
    projection = {"scenario_manifest_hash": sc.manifest_hash, "chain_as_of": chain["as_of"], "markets": markets,
                  "contract_id_to_native": mapping, "filtered": filtered,
                  "premium_basis": "premium_paise = (bid_paise + ask_paise) / 2 of the chain row (exact)",
                  "preview_fixture": {"label": PREVIEW_LABEL, "authored_file": "adapters/fo-margin-optimization/previews.demo.json",
                                      "baskets": [b["name"] for b in authored["baskets"]], "expiry": authored["expiry"]},
                  "dropped_chain_fields": ["iv_bps", "bid_lots", "ask_lots", "oi", "prev_oi", "tick_paise", "risk_free_bps", "dividend_yield_bps"],
                  "input_files": files}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _units(leg: dict, proj: dict) -> dict:
    m = proj["contract_id_to_native"].get(leg["instrument_id"])
    if m is None:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected chain" % leg["instrument_id"])
    if leg["quantity"] % m["lot_size"]:
        raise AdapterError("CONTRACT_MISMATCH", "native accepted %d units of %s, not a multiple of lot %d" % (leg["quantity"], leg["instrument_id"], m["lot_size"]))
    return {"contract_id": leg["instrument_id"], "side": leg["side"], "quantity_units": leg["quantity"],
            "lot_size_units": m["lot_size"], "lots": leg["quantity"] // m["lot_size"]}


def margin(req: dict) -> dict:
    """margin {legs: [{contract_id, side, quantity_units}], constraint?} -> model estimate, preview-fixture comparison, ranked hedges."""
    extra = set(req) - {"legs", "constraint"}
    if extra:
        raise AdapterError("INVALID_INPUT", "unexpected field(s): %s" % ", ".join(sorted(extra)))
    legs = req.get("legs")
    if not isinstance(legs, list) or not legs:
        raise AdapterError("INVALID_INPUT", "legs must be a non-empty list of {contract_id, side, quantity_units}")
    proj = _projection()
    native_legs, expiries = [], set()
    for leg in legs:
        if not isinstance(leg, dict) or set(leg) != {"contract_id", "side", "quantity_units"} or not isinstance(leg["contract_id"], str):
            raise AdapterError("INVALID_INPUT", "each leg is exactly {contract_id, side, quantity_units}; quantity is in contract units, not lots")
        m = proj["contract_id_to_native"].get(leg["contract_id"])
        if m:
            expiries.add(m["expiry"])
        elif not CONTRACT_ID.match(leg["contract_id"]):
            raise AdapterError("INVALID_INPUT", "contract_id %r is not of the form NIFTY-YYYYMMDD-STRIKE-CE|PE" % leg["contract_id"])
        native_legs.append({"instrument_id": leg["contract_id"], "side": leg["side"], "quantity": leg["quantity_units"]})
    if len(expiries) > 1:
        raise AdapterError("UNSUPPORTED", "all legs must be in one expiry: the native market holds at most 64 contracts and is projected per expiry",
                           {"expiries": sorted(expiries)})
    # A leg that is not in the projection (expired, crossed, stale, unlisted) is still sent: the component rejects it itself.
    expiry = next(iter(expiries)) if expiries else sorted(proj["markets"])[0]
    request = {"schema_version": "1.0", "account_mode": "flat", "legs": native_legs}
    if req.get("constraint") is not None:
        request["constraint"] = req["constraint"]
    n = _drive({"action": "estimate", "fixture_dir": str(lib.run_dir(NAME) / "input" / expiry), "request": request})
    model, preview = n["quotes"]
    if (model["source"], preview["source"]) != (MODEL_ID, BOOK_ID) or model["status"] != "ok":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native quote order or model status", {"sources": [model["source"], preview["source"]]})
    ev = model["evidence"]
    out_legs = [_units(l, proj) for l in n["legs"]]
    authored = _authored()
    name = next((b["name"] for b in authored["baskets"]
                 if [(l["contract_id"], l["side"], l["quantity_units"]) for l in b["legs"]]
                 == [(l["contract_id"], l["side"], l["quantity_units"]) for l in out_legs]), None)
    pv = {"label": PREVIEW_LABEL, "status": preview["status"], "native_error_code": preview["error_code"], "basket_name": None,
          "required_paise": None, "initial_paise": None, "available_paise": None, "components": None,
          "preview_minus_model_paise": None, "difference_components_paise": None, "is_broker_response": False}
    if preview["status"] == "ok":
        if name is None or preview["evidence"].get("source") != PREVIEW_SOURCE_ID:
            raise AdapterError("CONTRACT_MISMATCH", "native preview does not come from the flagship-authored fixture", preview["evidence"])
        pv.update({"basket_name": name, "required_paise": preview["required_paise"], "initial_paise": preview["initial_paise"],
                   "available_paise": preview["available_paise"], "components": preview["evidence"]["components"],
                   "preview_minus_model_paise": n["provider_minus_model_paise"], "difference_components_paise": n["difference_components_paise"]})
    scenarios = []
    for i, s in enumerate(n["scenarios"]):
        scenarios.append({"rank": i + 1, "scenario_id": s["scenario_id"], "added_leg": _units(s["added_leg"], proj) if s["added_leg"] else None,
                          "gross_units": s["gross_units"], "added_premium_paise": s["added_premium_paise"], "required_paise": s["required_paise"],
                          "change_from_baseline_paise": s["change_from_baseline_paise"], "peak_paise": s["peak_paise"]})
    result = {"status": n["status"], "as_of": n["as_of"].replace("+00:00", "Z"), "account_mode": n["account_mode"], "legs": out_legs,
              "quantity_basis": "quantity_units are contract units; lots = quantity_units / lot_size_units, stated per leg",
              "model": {"model_id": model["source"], "required_paise": model["required_paise"], "gross_paise": model["gross_paise"],
                        "offset_paise": model["offset_paise"], "peak_paise": model["peak_paise"],
                        "components": {k: ev[k] for k in ("long_premium_paise", "short_addon_paise", "stress_loss_paise")},
                        "spot_shocks_bps": ev["spot_shocks_bps"], "signed_loss_by_expiry_paise": ev["signed_loss_by_expiry_paise"],
                        "is_exchange_margin": False},
              "broker_preview": pv, "hedge_scenarios": scenarios, "constraint": n["constraint"], "expiry_risk": n["expiry_risk"],
              "coverage": n["coverage"],
              "native": {"schema_version": n["schema_version"], "request_id": n["request_id"], "constraint_id": n["constraint_id"],
                         "market_snapshot_id": n["market_snapshot_id"], "model_quote_id": model["quote_id"], "preview_quote_id": preview["quote_id"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": NATIVE[0], "result_hash": canon.hash_value(result), "temporal_splits": []},
            "limitations": list(n["limitations"]) + [
                "The broker preview is a %s for two named demo baskets; it is not a broker response." % PREVIEW_LABEL,
                "Research output only: nothing here is an order, a recommendation or an executable instruction."],
            "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    n = _drive({"action": "health", "fixture_dir": str(lib.run_dir(NAME) / "input" / sorted(proj["markets"])[0])})
    return {"status": "ok" if n.get("status") == "ready" and n.get("mode") == "fixture" else "degraded", "native": n}


def capabilities(_req: dict) -> dict:
    return {"reads": ["margin"], "writes": [], "research_only": True,
            "native": {"model": MODEL_ID, "preview_source": BOOK_ID, "max_legs": 8, "max_market_contracts": 64, "account_modes": ["flat"],
                       "native_error_codes": sorted(NATIVE_CODES)}}


def selftest(_req: dict) -> dict:
    r = margin({"legs": [{"contract_id": "NIFTY-20261215-25000-CE", "side": "SELL", "quantity_units": 50}]})["result"]
    return {"status": r["status"], "model_required_paise": r["model"]["required_paise"], "preview_status": r["broker_preview"]["status"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "margin": margin}, NATIVE, "adapter.fo-margin-optimization/v1")

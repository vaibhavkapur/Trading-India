#!/usr/bin/env python3
"""Adapter: options-strategy-assistant (#12) — research-only payoff / Greeks / margin-proxy analysis of typed option legs."""
from __future__ import annotations

import decimal
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "options-strategy-assistant"
NATIVE = ["options-strategy-assistant schema_version 1.0"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "CONTRACT_NOT_LISTED": "NOT_FOUND", "EXPIRED_CONTRACT": "STALE",
                "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE", "PERMISSION_DENIED": "DENIED",
                "SOURCE_UNAVAILABLE": "UNAVAILABLE"}
PINS = ["pydantic==2.14.4", "pydantic_core==2.50.5", "annotated-types==0.8.0", "typing-inspection==0.4.5",
        "typing_extensions==4.16.0", "fastapi==0.165.0", "starlette==1.10.0", "anyio==4.16.0", "idna==3.20", "annotated-doc==0.0.7"]
CONTRACT_ID = re.compile(r"^NIFTY-(\d{4})(\d{2})(\d{2})-(\d{1,7})-(CE|PE)$")
SHORT_MARGIN_BPS = 1200   # component's bundled-fixture parameter for fixture-gross-v1 (not scenario data)
FEE_PAISE_PER_LOT = 0     # no option fee schedule in the scenario
WITHHELD = {"crossed_quote": "bid above ask: no usable mid, premium and IV withheld (native SOURCE_UNAVAILABLE if used)",
            "stale_quote": "observed 3 h before the chain as-of; native freshness is snapshot-level, premium and IV withheld"}
LIMITATIONS = [
    "Synthetic research scenario; entry premium is the chain mid, fees are modelled as zero, margin is the component's fixture-gross-v1 proxy.",
    "Quantities are contract units = signed_lots x the contract's own lot_size (stated per leg).",
    "Greeks are native Black-Scholes position totals with q=0; decimal strings exactly as the component printed them.",
    "Research output only: nothing here is an order, a recommendation or an executable instruction.",
]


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


def _dec(s: str) -> str:
    return format(decimal.Decimal(s), "f")


def _drive(payload: dict) -> dict:
    if not _py().exists() or not (_src() / "src").is_dir():
        raise AdapterError("NOT_BUILT", "options-strategy-assistant is not built (run the `build` op)")
    # the component knows only TRADING_MODE=fixture; lib.main has already refused anything but fixture/paper
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture"})
    cp = lib.run([_py(), pathlib.Path(__file__).with_name("driver.py")], env=env, stdin=json.dumps(payload).encode(), timeout=60)
    try:
        out = json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1], parse_float=_dec)
    except (ValueError, IndexError):
        raise AdapterError("NATIVE_ERROR", "driver printed no JSON", {"stdout": cp.stdout.decode("utf-8", "replace")[-800:]})
    if not out["ok"]:
        e = out["error"]
        raise AdapterError(NATIVE_CODES.get(e["code"], "NATIVE_ERROR"), e["message"],
                           {"native_code": e["code"], "http_status": e["http_status"], "schema_version": e["schema_version"]})
    return out["native"]


def _chain() -> dict:
    chain = lib.Scenario().json("options_chain.json")
    if chain.get("schema_version") != "scenario.options_chain/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected options chain schema %r" % chain.get("schema_version"))
    return chain


def _snapshot_path() -> pathlib.Path:
    return lib.run_dir(NAME) / "input" / "snapshot.json"


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    chain = _chain()
    rows = chain["contracts"]
    observed = sorted({r["observed_at"] for r in rows if r["observed_at"] and not r.get("scenario_fault") == "stale_quote"})
    ingested = sorted({r["ingested_at"] for r in rows if r["ingested_at"]})
    if len(observed) != 1 or len(ingested) != 1:
        raise AdapterError("CONTRACT_MISMATCH", "chain rows do not share one observation instant; a native Snapshot has exactly one")
    contracts, filtered, mapping = [], [], {}
    for r in rows:
        fault = r.get("scenario_fault")
        usable = r["status"] == "live" and fault not in WITHHELD and r["bid_paise"] is not None and r["bid_paise"] < r["ask_paise"]
        c = {"instrument_id": r["contract_id"], "expiry": r["expiry"], "strike_paise": r["strike_paise"], "right": r["right"],
             "lot_units": r["lot_size"], "premium_paise": None, "iv_bps": None}
        if usable:
            if (r["bid_paise"] + r["ask_paise"]) % 2:
                raise AdapterError("CONTRACT_MISMATCH", "mid of %s is not a whole number of paise" % r["contract_id"])
            c["premium_paise"] = (r["bid_paise"] + r["ask_paise"]) // 2
            c["iv_bps"] = r["iv_bps"]
            c["liquidity"] = {"half_spread_paise": (r["ask_paise"] - r["bid_paise"]) // 2,
                              "depth_lots_per_side": min(r["bid_lots"], r["ask_lots"])}
        else:
            reason = "expired: no quotes; kept in the instrument list so the native expiry check answers" if r["status"] != "live" \
                else WITHHELD.get(fault, "no two-sided quote")
            filtered.append({"contract_id": r["contract_id"], "action": "premium_and_iv_withheld", "reason": reason})
        contracts.append(c)
        mapping[r["contract_id"]] = {"instrument_id": r["contract_id"], "lot_size": r["lot_size"]}
    snapshot = {"schema_version": "1.0", "snapshot_id": "%s.options-chain.%s" % (sc.manifest["scenario_id"], re.sub(r"[-:]", "", chain["as_of"])),
                "source": "flagship-scenario-options-chain", "mode": "fixture", "underlying": chain["underlying"],
                "effective_date": _ist_date(observed[0]), "observed_at": observed[0], "ingested_at": ingested[0], "replay_at": chain["as_of"],
                "valid_for_seconds": 300, "spot_paise": chain["spot_paise"], "annual_rate_bps": chain["risk_free_bps"],
                "fee_paise_per_lot": FEE_PAISE_PER_LOT, "short_margin_bps": SHORT_MARGIN_BPS, "contracts": contracts}
    path = _snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    rd = lib.run_dir(NAME)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "chain_as_of": chain["as_of"], "snapshot_id": snapshot["snapshot_id"],
                  "contract_id_to_native": mapping, "filtered": filtered,
                  "premium_basis": "premium_paise = (bid_paise + ask_paise) / 2 of the chain row (exact; the native model has one premium per contract)",
                  "adapter_assumptions": {"fee_paise_per_lot": FEE_PAISE_PER_LOT, "short_margin_bps": SHORT_MARGIN_BPS, "valid_for_seconds": 300,
                                          "note": "not scenario data: fee is zero because the scenario has no option fee schedule; short_margin_bps is the component's bundled fixture value"},
                  "dropped_chain_fields": ["dividend_yield_bps", "oi", "prev_oi", "tick_paise", "multiplier", "contract_version", "listed_on"],
                  "input_files": {str(path.relative_to(rd)): lib.file_sha256(path)}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _ist_date(ts: str) -> str:
    import datetime
    return (lib.parse_utc(ts) + datetime.timedelta(hours=5, minutes=30)).date().isoformat()


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists() or not _snapshot_path().exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _leg(leg: dict, by_id: dict) -> dict:
    if not isinstance(leg, dict) or set(leg) != {"contract_id", "signed_lots"}:
        raise AdapterError("INVALID_INPUT", "each leg is exactly {contract_id, signed_lots}")
    cid, lots = leg["contract_id"], leg["signed_lots"]
    if isinstance(lots, bool) or not isinstance(lots, int) or not isinstance(cid, str):
        raise AdapterError("INVALID_INPUT", "contract_id must be a string and signed_lots an integer number of lots")
    if cid in by_id:
        r = by_id[cid]
        return {"expiry": r["expiry"], "strike_paise": r["strike_paise"], "right": r["right"], "signed_lots": lots}
    m = CONTRACT_ID.match(cid)
    if not m:
        raise AdapterError("INVALID_INPUT", "contract_id %r is not of the form NIFTY-YYYYMMDD-STRIKE-CE|PE" % cid)
    # Not in the chain: the component decides (CONTRACT_NOT_LISTED / EXPIRED_CONTRACT); the adapter does not pre-empt it.
    return {"expiry": "%s-%s-%s" % m.group(1, 2, 3), "strike_paise": int(m.group(4)) * 100, "right": m.group(5), "signed_lots": lots}


def analyze(req: dict) -> dict:
    """analyze {legs: [{contract_id, signed_lots}], as_of?} -> native ScenarioResult, canonicalised. Typed legs only."""
    extra = set(req) - {"legs", "as_of"}
    if extra:
        raise AdapterError("INVALID_INPUT", "analyze takes typed legs only; unexpected field(s): %s" % ", ".join(sorted(extra)))
    legs = req.get("legs")
    if not isinstance(legs, list) or not legs:
        raise AdapterError("INVALID_INPUT", "legs must be a non-empty list of {contract_id, signed_lots}")
    proj = _projection()
    chain = _chain()
    by_id = {r["contract_id"]: r for r in chain["contracts"]}
    request = {"schema_version": "1.0", "strategy": {"schema_version": "1.0", "underlying": "NIFTY", "legs": [_leg(l, by_id) for l in legs]}}
    if req.get("as_of") is not None:
        lib.parse_utc(req["as_of"])
        request["as_of"] = req["as_of"]
    n = _drive({"action": "analyze", "snapshot": str(_snapshot_path()), "request": request})
    if n.get("schema_version") != "1.0" or n["payoff"].get("schema_version") != "1.0" or n["margin"].get("schema_version") != "1.0":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for 1.0)" % n.get("schema_version"))
    out_legs = []
    for l in n["legs"]:
        m = proj["contract_id_to_native"].get(l["instrument_id"])
        if m is None:
            raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected chain" % l["instrument_id"])
        if l["lot_units"] != m["lot_size"] or l["signed_units"] != l["signed_lots"] * m["lot_size"]:
            raise AdapterError("CONTRACT_MISMATCH", "native lot conversion for %s disagrees with the chain lot size" % l["instrument_id"], l)
        out_legs.append({"contract_id": l["instrument_id"], "expiry": l["expiry"], "strike_paise": l["strike_paise"], "right": l["right"],
                         "signed_lots": l["signed_lots"], "lot_size_units": l["lot_units"], "signed_units": l["signed_units"],
                         "entry_premium_paise_per_unit": l["premium_paise"]})
    pay = n["payoff"]
    result = {
        "underlying": n["underlying"], "currency": n["currency"], "as_of": _z(n["provenance"]["as_of"]),
        "legs": out_legs,
        "premium_basis": "chain mid (bid+ask)/2 per unit: the native model takes one premium per contract, never the ask",
        "payoff": {"points": [{"settlement_paise": p["spot_paise"], "pnl_paise": p["pnl_paise"]} for p in pay["points"]],
                   "fees_paise": pay["fees_paise"], "net_premium_debit_paise": pay["net_premium_debit_paise"],
                   "loss_type": pay["loss_type"], "max_loss_paise": pay["max_loss_paise"]},
        "position_greeks": n["greeks"],
        "greeks_basis": "model-derived (native Black-Scholes, q=0, ACT/365F, chain iv_bps); position totals over signed units",
        "margin_proxy": {"model_id": n["margin"]["method"], "estimated_paise": n["margin"]["estimated_paise"],
                         "short_margin_bps": SHORT_MARGIN_BPS, "is_exchange_margin": False},
        "spot_shocks": [{"spot_change_bps": s["spot_change_bps"], "settlement_paise": s["spot_paise"], "expiry_pnl_paise": s["expiry_pnl_paise"],
                         "margin_proxy_paise": s["estimated_margin_paise"]} for s in n["shocks"]],
        "warnings": n["warnings"], "explanation": n["explanation"],
        "native": {"schema_version": n["schema_version"], "strategy_id": n["strategy_id"], "scenario_id": n["scenario_id"],
                   "snapshot_id": n["provenance"]["snapshot_id"], "age_seconds": n["provenance"]["age_seconds"]},
    }
    return _job(result, proj)


def _z(ts: str) -> str:
    return ts.replace("+00:00", "Z")


def _job(result: dict, proj: dict) -> dict:
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": NATIVE[0], "result_hash": canon.hash_value(result), "temporal_splits": []},
            "limitations": LIMITATIONS, "research_only": True}


def parse_text(req: dict) -> dict:
    """Runs only the component's text grammar/guard and returns typed legs; it never analyses. Order-like wording is refused natively."""
    text = req.get("text")
    if not isinstance(text, str) or not text:
        raise AdapterError("INVALID_INPUT", "text is required")
    n = _drive({"action": "parse", "text": text})
    if n.get("schema_version") != "1.0":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r" % n.get("schema_version"))
    by_key = {(r["expiry"], r["strike_paise"], r["right"]): r["contract_id"] for r in _chain()["contracts"]}
    legs = [{"contract_id": by_key.get((l["expiry"], l["strike_paise"], l["right"])), "expiry": l["expiry"], "strike_paise": l["strike_paise"],
             "right": l["right"], "signed_lots": l["signed_lots"]} for l in n["legs"]]
    return {"legs": legs, "underlying": n["underlying"], "research_only": True,
            "note": "contract_id is null when the described strike is not in the chain; nothing is analysed or placed"}


def health(_req: dict) -> dict:
    _projection()
    n = _drive({"action": "health", "snapshot": str(_snapshot_path())})
    return {"status": "ok" if n.get("status") == "ok" and n.get("costs_available") else "degraded", "native": n}


def capabilities(_req: dict) -> dict:
    return {"reads": ["analyze", "parse_text"], "writes": [], "research_only": True,
            "native": {"underlyings": ["NIFTY"], "max_legs": 12, "single_expiry_per_strategy": True, "margin_model": "fixture-gross-v1",
                       "native_error_codes": sorted(NATIVE_CODES)}}


def selftest(_req: dict) -> dict:
    r = analyze({"legs": [{"contract_id": "NIFTY-20261215-25000-CE", "signed_lots": 1}]})["result"]
    return {"loss_type": r["payoff"]["loss_type"], "max_loss_paise": r["payoff"]["max_loss_paise"], "signed_units": r["legs"][0]["signed_units"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "analyze": analyze, "parse_text": parse_text}, NATIVE, "adapter.options-strategy-assistant/v1")

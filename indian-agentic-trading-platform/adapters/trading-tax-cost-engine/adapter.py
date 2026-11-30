#!/usr/bin/env python3
"""Adapter: trading-tax-cost-engine (#30) — effective-dated brokerage and statutory charge estimate.

The component needs Python >= 3.11, so it runs in an isolated 3.12 environment under
.build/trading-tax-cost-engine/venv through ttce_driver.py (one short subprocess per call, about
70 ms; a daemon is not needed at that latency). The service is constructed with persist=False:
no sqlite file is created, and TTCE_DB_PATH points under the run dir regardless.
"""
from __future__ import annotations

import datetime
import decimal
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "trading-tax-cost-engine"
NATIVE = ["tax_cost_engine schema_version 1.0.0", "fee_schedules.v1"]
SCHEMA = "1.0.0"
RUNTIME_DEPS = ("annotated-doc", "annotated-types", "anyio", "click", "fastapi", "h11", "idna", "pydantic", "pydantic-core",
                "starlette", "typing-extensions", "uvicorn")
# requirements.lock pins typing-inspection==0.4.2, which pydantic 2.14.4 (same lock) refuses (needs >=0.4.4) and
# crashes on at import. 0.4.5 is what the component's own working environment carries.
LOCK_CORRECTIONS = ["typing-inspection==0.4.5"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "VALIDATION": "INVALID_INPUT", "CAPABILITY_MISSING": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "MISSING_RATE": "NATIVE_ERROR",
                "SCHEDULE_NOT_FOUND": "NOT_FOUND", "AMBIGUOUS_SCHEDULE": "AMBIGUOUS"}
ROUNDING = {"half_up_paise": {"precision": 2, "mode": "ROUND_HALF_UP"}, "half_up_rupee": {"precision": 0, "mode": "ROUND_HALF_UP"},
            "none": {"precision": 2, "mode": "ROUND_HALF_UP"}}     # "none" is only used for flat whole-paise amounts
POLICY_COMPONENTS = ("brokerage", "stt", "exchange_txn", "sebi_fee", "stamp_duty", "dp_charges", "gst")
SIDE_FILES = ("source_register.v1.json", "instruments.v1.json")


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _python() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    lock = [ln.strip() for ln in (src / "requirements.lock").read_text("utf-8").splitlines() if "==" in ln and not ln.startswith("#")]
    reqs = sorted(ln for ln in lock if ln.split("==")[0] in RUNTIME_DEPS) + LOCK_CORRECTIONS
    missing = set(RUNTIME_DEPS) - {r.split("==")[0] for r in reqs}
    if missing:
        raise AdapterError("CONTRACT_MISMATCH", "requirements.lock no longer pins: %s" % ", ".join(sorted(missing)))
    py = lib.make_venv(NAME, (3, 11), reqs)
    ver = lib.run([py, "-c", "import sys, pydantic; print('%d.%d.%d' % sys.version_info[:3], pydantic.VERSION)"], timeout=60).stdout.decode().split()
    return {"python": str(py), "python_version": ver[0], "pydantic": ver[1], "requirements": reqs}


# ----------------------------------------------------------------------------- projection

def _rate(ppm: int) -> str:
    return format(decimal.Decimal(ppm) / decimal.Decimal(10 ** 6), "f")


def _native_schedules(s: dict, revision: str) -> list:
    """One policy.json schedule -> two native FeeSchedule documents (the engine keys schedules by side)."""
    comps = {c["name"]: c for c in s["components"]}
    unknown = set(comps) - set(POLICY_COMPONENTS)
    if unknown or set(POLICY_COMPONENTS) - set(comps):
        raise AdapterError("UNSUPPORTED", "%s: components %s cannot be mapped onto the engine's fixed component set" % (s["schedule_id"], sorted(unknown ^ (set(POLICY_COMPONENTS) - set(comps)))))
    for c in comps.values():
        if c["rounding"] not in ROUNDING or (c["rounding"] == "none" and "flat_paise" not in c):
            raise AdapterError("UNSUPPORTED", "%s: rounding %r of %s has no engine equivalent" % (s["schedule_id"], c["rounding"], c["name"]))
    if (s["segment"], s["product"]) != ("CASH", "DELIVERY"):
        raise AdapterError("UNSUPPORTED", "%s: only CASH / DELIVERY schedules are projected" % s["schedule_id"])
    out = []
    for side in ("BUY", "SELL"):
        on = lambda name: side in comps[name]["sides"]  # noqa: E731
        b = comps["brokerage"]
        if not on("brokerage") or b.get("rate_ppm", 0) == 0:
            rule = {"model": "ZERO", "rate": "0", "flat": "0"}
        elif b.get("cap_paise"):
            rule = {"model": "MIN_PERCENT_OR_FLAT", "rate": _rate(b["rate_ppm"]), "flat": lib.paise_to_inr(b["cap_paise"])}
        else:
            rule = {"model": "PERCENT", "rate": _rate(b["rate_ppm"])}
        if not on("gst"):
            raise AdapterError("UNSUPPORTED", "%s: GST must apply to both sides" % s["schedule_id"])
        out.append({
            "schedule_id": "%s-%s" % (s["schedule_id"], side.lower()), "broker": s["broker"], "exchange": s["exchange"],
            "segment": "EQ_DELIVERY", "product": "CNC", "side": side, "effective_date": s["effective_from"], "effective_to": s["effective_to"],
            "source": "flagship-scenario-policy-%s" % revision, "source_refs": ["flagship-scenario-policy-%s" % revision],
            "brokerage_rule": rule,
            "stt_rate": _rate(comps["stt"]["rate_ppm"]) if on("stt") else "0",
            "exchange_txn_rate": _rate(comps["exchange_txn"]["rate_ppm"]) if on("exchange_txn") else "0",
            "ipft_rate": "0",                                  # policy.json has no IPFT component
            "sebi_fee_rate": _rate(comps["sebi_fee"]["rate_ppm"]) if on("sebi_fee") else "0",
            "stamp_duty_rate": _rate(comps["stamp_duty"]["rate_ppm"]) if on("stamp_duty") else "0",
            "dp_charge_flat": lib.paise_to_inr(comps["dp_charges"]["flat_paise"]) if on("dp_charges") else "0",
            "gst_config": {"rate": _rate(comps["gst"]["rate_ppm"]), "base_components": list(comps["gst"]["base"]),
                           "rounding": ROUNDING[comps["gst"]["rounding"]]},
            "rounding_rules": dict({n: ROUNDING[comps[n]["rounding"]] for n in POLICY_COMPONENTS if n != "gst"},
                                   ipft=ROUNDING["half_up_paise"], total=ROUNDING["half_up_paise"]),
            "notes": "Projected from scenario policy.json schedule %s (%s side). Invented fixture rates." % (s["schedule_id"], side)})
    return out


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    fees = sc.json("policy.json")["fees"]
    rd = lib.run_dir(NAME)
    fx = rd / "fixtures"
    fx.mkdir(exist_ok=True)
    schedules, mapping = [], {}
    for s in fees["schedules"]:
        for n in _native_schedules(s, fees["revision"]):
            schedules.append(n)
            mapping[n["schedule_id"]] = {"schedule_id": s["schedule_id"], "side": n["side"], "broker": s["broker"], "exchange": s["exchange"]}
    doc = {"schema_version": SCHEMA, "mode": "fixture", "generated_at_utc": sc.clock_start, "revision": fees["revision"], "schedules": schedules}
    (fx / "fee_schedules.v1.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    for name in SIDE_FILES:      # required at engine start-up; not consulted when calculating charges
        src = _src() / "fixtures" / name
        if not src.exists():
            raise AdapterError("NOT_BUILT", "component source copy missing (run the `build` op)")
        (fx / name).write_bytes(src.read_bytes())
    projection = {"scenario_manifest_hash": sc.manifest_hash, "fees_revision": fees["revision"],
                  "native_schedule_to_policy": mapping,
                  "fee_schedules_sha256": lib.file_sha256(fx / "fee_schedules.v1.json"),
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(fx.glob("*.json"))}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- native call

def _drive(payload: dict) -> dict:
    proj = _projection()
    rd = lib.run_dir(NAME)
    if not _python().exists():
        raise AdapterError("NOT_BUILT", "isolated Python environment missing (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "TTCE_FIXTURE_ROOT": str(rd / "fixtures"),
                         "TTCE_DB_PATH": str(rd / "state" / "tax_cost_engine.sqlite3"), "TTCE_INSTRUMENT_MASTER_FIXTURE": "",
                         "TTCE_LOG_LEVEL": "ERROR", "PYTHONNOUSERSITE": "1"})
    last = lib.drive([_python(), str(pathlib.Path(__file__).with_name("ttce_driver.py"))], env, payload, timeout=30)
    try:
        out = json.loads(last)
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "engine driver printed no JSON", {"stdout": last[-800:]})
    if not out.get("ok"):
        err = out.get("error") or {}
        code = err.get("error_code")
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), err.get("message") or "engine error",
                           {"native_code": code, "native_status": err.get("http_status"), "details": err.get("details")})
    res = out["result"]
    if res.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "engine schema_version %r, adapter is written for %s" % (res.get("schema_version"), SCHEMA))
    if res.get("fee_schedules_sha256") != proj["fee_schedules_sha256"]:
        raise AdapterError("CONTRACT_MISMATCH", "engine loaded a fee schedule file other than the projected one", {"engine": res.get("fee_schedules_sha256")})
    if res.get("storage_enabled") is not False:
        raise AdapterError("CONTRACT_MISMATCH", "engine persistence is enabled; the adapter runs it without persistence")
    return res


def estimate(req: dict) -> dict:
    broker, exchange, side, trade_date = req.get("broker"), req.get("exchange"), req.get("side"), req.get("trade_date")
    qty, price = req.get("quantity"), req.get("price_paise")
    if not isinstance(broker, str) or not broker or exchange not in ("NSE", "BSE") or side not in ("BUY", "SELL"):
        raise AdapterError("INVALID_INPUT", "broker, exchange (NSE|BSE) and side (BUY|SELL) are required")
    for name, v in (("quantity", qty), ("price_paise", price)):
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise AdapterError("INVALID_INPUT", "%s must be a positive integer (%s), got %r" % (name, "units" if name == "quantity" else "whole paise", v))
    if not isinstance(trade_date, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", trade_date):
        raise AdapterError("INVALID_INPUT", "trade_date (YYYY-MM-DD, Asia/Kolkata market date) is required; the adapter never defaults to today")
    try:
        datetime.date.fromisoformat(trade_date)
    except ValueError:
        raise AdapterError("INVALID_INPUT", "trade_date %r is not a calendar date" % trade_date)
    proj = _projection()
    key = canon.hash_value(req).split(":")[1][:16]
    stamp = trade_date + "T03:45:00Z"       # 09:15 IST on the trade date; a label only, schedule selection uses trade_date_ist
    trade = {"trade_id": "est-" + key, "order_id": "est-order-" + key, "account_ref": "estimate", "broker": broker, "exchange": exchange,
             "segment": "EQ_DELIVERY", "product": "CNC", "side": side, "instrument_id": "flagship:estimate", "symbol": "ESTIMATE",
             "quantity": str(qty), "price": lib.paise_to_inr(price), "trade_date_ist": trade_date,
             "executed_at_utc": stamp, "ingested_at_utc": stamp, "execution_mode": "fixture", "source": "flagship_order_preview"}
    res = _drive({"op": "calculate", "trade": trade})
    b = res["breakdown"]
    if b.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "breakdown schema_version %r, adapter is written for %s" % (b.get("schema_version"), SCHEMA), b)
    mapped = proj["native_schedule_to_policy"].get(b.get("schedule_id"))
    if mapped is None:
        raise AdapterError("CONTRACT_MISMATCH", "engine schedule %r is not in the projection" % b.get("schedule_id"), b)
    if (mapped["side"], mapped["broker"], mapped["exchange"]) != (side, broker.lower(), exchange):
        raise AdapterError("CONTRACT_MISMATCH", "engine selected schedule %s for a %s %s %s order" % (b["schedule_id"], broker, exchange, side), b)
    if not b.get("authoritative") or b.get("total_charges") is None or b.get("missing_components"):
        raise AdapterError("NATIVE_ERROR", "engine could not produce a complete total", {"missing_components": b.get("missing_components")})
    if lib.inr_to_paise(b["turnover"]) != qty * price:
        raise AdapterError("CONTRACT_MISMATCH", "engine turnover %s is not quantity x price" % b["turnover"], b)
    policy = next(s for s in lib.Scenario().json("policy.json")["fees"]["schedules"] if s["schedule_id"] == mapped["schedule_id"])
    components = []
    listed = set()
    for c in policy["components"]:
        if side in c["sides"]:
            components.append({"name": c["name"], "amount_micro_inr": lib.inr_to_micro_str(b[c["name"]])})
            listed.add(c["name"])
    for name in ("brokerage", "stt", "exchange_txn", "ipft", "sebi_fee", "stamp_duty", "dp_charges", "gst"):
        if name not in listed and lib.inr_to_paise(b[name]) != 0:      # a charge the policy does not list for this side must be zero
            raise AdapterError("CONTRACT_MISMATCH", "engine charged %s=%s, which the policy schedule does not apply on %s" % (name, b[name], side), b)
    total = lib.inr_to_paise(b["total_charges"])
    if total != sum(lib.inr_to_paise(b[n]) for n in listed):
        raise AdapterError("CONTRACT_MISMATCH", "engine total %s is not the sum of its components" % b["total_charges"], b)
    return {"total_paise": total, "components": components, "schedule_id": mapped["schedule_id"],
            "schedule_effective_date": b["schedule_effective_date"], "fee_schedules_sha256": "sha256:" + res["fee_schedules_sha256"],
            "fees_revision": proj["fees_revision"], "is_estimate": True, "turnover_paise": qty * price, "currency": "INR",
            "native": {"schedule_id": b["schedule_id"], "schedule_source": b["schedule_source"], "breakdown_id": b["breakdown_id"],
                       "gst_base": b["gst_base"], "gst_base_components": b["gst_base_components"], "authoritative": b["authoritative"],
                       "trade_date_ist": b["trade_date_ist"],
                       "lines": [{"component": ln["component"], "amount": ln["amount"], "rate_applied": ln["rate_applied"], "taxable_base": ln["taxable_base"],
                                  "rounding_rule": ln["rounding_rule"], "status": ln["status"]} for ln in b["lines"]]}}


def health(_req: dict) -> dict:
    res = _drive({"op": "health"})
    h = res["health"]
    h.get("source_register", {}).pop("as_of_ist", None)                  # wall clock
    h.get("source_register", {}).pop("max_verification_age_days", None)  # wall clock
    proj = _projection()
    ok = (h.get("status") == "ok" and h.get("execution_mode") == "fixture" and res["schedule_ids"] == sorted(proj["native_schedule_to_policy"])
          and h["storage"]["enabled"] is False)
    return {"status": "ok" if ok else "degraded", "native": h}


def capabilities(_req: dict) -> dict:
    res = _drive({"op": "health"})
    return {"reads": ["estimate"], "writes": [], "segments": ["CASH"], "products": ["DELIVERY"],
            "schedules": sorted({v["schedule_id"] for v in _projection()["native_schedule_to_policy"].values()}),
            "native": {"schedule_ids": res["schedule_ids"], "storage_enabled": res["storage_enabled"], "schema_version": res["schema_version"]}}


def selftest(_req: dict) -> dict:
    r = estimate({"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 1, "price_paise": 12345,
                  "trade_date": lib.Scenario().manifest["market_date"]})
    return {"total_paise": r["total_paise"], "schedule_id": r["schedule_id"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "estimate": estimate,
                    "selftest": selftest}, NATIVE, "adapter.trading-tax-cost-engine/v1")

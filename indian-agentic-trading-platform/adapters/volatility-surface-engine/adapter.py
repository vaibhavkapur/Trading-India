#!/usr/bin/env python3
"""Adapter: volatility-surface-engine (#23) — research-only implied-volatility surface with arbitrage and sparsity diagnostics."""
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

NAME = "volatility-surface-engine"
VERSION = "vse.india/v1"
NATIVE = [VERSION]
GIT_DEP = ("volatility-surface-engine @ git+https://github.com/vaibhavkapur/Trading-Derivatives.git"
           "@dac17f72fd2a6f8a6cc7e79eac04f8f4e782ef23#subdirectory=volatility-surface-engine")
PINS = ["numpy==2.0.2", "scipy==1.13.1", "pydantic==2.13.5", "pydantic_core==2.46.5", "annotated-types==0.7.0", "typing-inspection==0.4.2",
        "typing_extensions==4.16.0", "plotly==6.9.0", "narwhals==2.21.0", "packaging==26.3", GIT_DEP]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "INVALID_PRICE": "INVALID_INPUT", "MISSING_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE",
                "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "EXTRAPOLATION_REJECTED": "UNSUPPORTED",
                "SURFACE_NOT_FOUND": "NOT_FOUND", "DEADLINE_EXCEEDED": "UNAVAILABLE", "ARBITRAGE_VIOLATION": "CONFLICT"}
MODELS = ("svi", "pchip")
ENFORCE = {"enforce_freshness": True, "reject_on_arbitrage": False, "require_tick_alignment": False}
LIMITATIONS = [
    "Synthetic research chain: implied vols are solved by the component from bid/ask and do not reproduce the chain's iv_bps.",
    "All native floats are decimal strings; implied vols and IV spreads are fractions (0.17 = 17 %), prices are rupees per unit unless a field ends in _paise.",
    "Diagnostics, rejections, sparse flags and non-convergence are the component's own and are returned unfiltered.",
    "Research output only: nothing here is an order, a recommendation or an executable instruction.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src())
    py = lib.make_venv(NAME, (3, 9), PINS)   # network: PyPI pins + the git-pinned package; nothing is vendored
    return {"python": str(py), "source": str(_src()), "pins": PINS}


def _dec(s: str) -> str:
    return format(decimal.Decimal(s), "f")


def _drive(payload: dict, timeout: float = 240) -> dict:
    if not _py().exists() or not (_src() / "src").is_dir():
        raise AdapterError("NOT_BUILT", "volatility-surface-engine is not built (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "VSE_LOG_LEVEL": "CRITICAL"})
    cp = lib.run([_py(), pathlib.Path(__file__).with_name("driver.py")], env=env, stdin=json.dumps(payload).encode(), timeout=timeout)
    try:
        out = json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1], parse_float=_dec)
    except (ValueError, IndexError):
        raise AdapterError("NATIVE_ERROR", "driver printed no JSON", {"stdout": cp.stdout.decode("utf-8", "replace")[-800:]})
    if not out["ok"]:
        e = out["error"]
        raise AdapterError(NATIVE_CODES.get(e["error_code"], "NATIVE_ERROR"), e["message"],
                           {"native_code": e["error_code"], "http_status": e["http_status"], "details": e["details"]})
    if out.get("schema_version") != VERSION:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for %s)" % (out.get("schema_version"), VERSION))
    return out


def _chain() -> dict:
    chain = lib.Scenario().json("options_chain.json")
    if chain.get("schema_version") != "scenario.options_chain/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected options chain schema %r" % chain.get("schema_version"))
    return chain


def _snapshot_path() -> pathlib.Path:
    return lib.run_dir(NAME) / "input" / "snapshot.json"


def _rate(bps: int) -> str:
    return "%d.%04d" % (bps // 10000, bps % 10000)


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    chain = _chain()
    quotes, mapping, filtered, passed = [], {}, [], []
    for r in chain["contracts"]:
        if r["status"] != "live" or r["observed_at"] is None:
            filtered.append({"contract_id": r["contract_id"], "action": "omitted", "reason": "expired: no quote, and the snapshot carries quotes only"})
            continue
        quotes.append({"quote_id": r["contract_id"], "instrument_id": r["contract_id"], "expiry_date": r["expiry"],
                       "strike": lib.paise_to_inr(r["strike_paise"]), "right": r["right"], "bid": lib.paise_to_inr(r["bid_paise"]),
                       "ask": lib.paise_to_inr(r["ask_paise"]), "open_interest": r["oi"], "observation_time": r["observed_at"],
                       "ingestion_time": r["ingested_at"], "source": "fixture:market-data", "currency": "INR", "price_unit": "INR_per_unit"})
        mapping[r["contract_id"]] = {"contract_id": r["contract_id"], "expiry": r["expiry"]}
        if r.get("scenario_fault") in ("crossed_quote", "stale_quote"):
            passed.append({"contract_id": r["contract_id"], "action": "passed_through_unchanged",
                           "reason": "%s: left in the snapshot so the component rejects it under its own rules" % r["scenario_fault"]})
    ingested = sorted({q["ingestion_time"] for q in quotes})
    if len(ingested) != 1:
        raise AdapterError("CONTRACT_MISMATCH", "chain rows do not share one ingestion instant; the native snapshot has exactly one")
    as_of_ist = lib.parse_utc(chain["as_of"]) + datetime.timedelta(hours=5, minutes=30)
    snapshot = {"schema_version": VERSION, "snapshot_id": "%s-options-chain-%s" % (sc.manifest["scenario_id"], re.sub(r"[-:]", "", chain["as_of"])),
                "underlying": "NSE:NIFTY", "exchange": "NSE", "source": "fixture:market-data", "execution_mode": "fixture",
                "effective_date": as_of_ist.date().isoformat(), "as_of": chain["as_of"], "ingestion_time": ingested[0],
                "spot": lib.paise_to_inr(chain["spot_paise"]), "currency": "INR",
                "default_risk_free_rate": _rate(chain["risk_free_bps"]), "default_dividend_yield": _rate(chain["dividend_yield_bps"]),
                "expiries": [{"expiry_date": e} for e in sorted({q["expiry_date"] for q in quotes})], "quotes": quotes}
    path = _snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    rd = lib.run_dir(NAME)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "chain_as_of": chain["as_of"], "snapshot_id": snapshot["snapshot_id"],
                  "instrument_id_to_contract": mapping, "filtered": filtered + passed,
                  "forward": "not supplied: the component estimates it from put-call parity (or carry) and reports forward_source",
                  "dropped_chain_fields": ["iv_bps", "lot_size", "prev_oi", "bid_lots", "ask_lots", "tick_paise", "multiplier", "contract_version", "listed_on"],
                  "input_files": {str(path.relative_to(rd)): lib.file_sha256(path)}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists() or not _snapshot_path().exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _cid(native_id: str, proj: dict) -> str:
    m = proj["instrument_id_to_contract"].get(native_id)
    if m is None:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument %s is not part of the projected chain" % native_id)
    return m["contract_id"]


def _paise(inr):
    return None if inr is None else lib.inr_to_paise(inr)


def surface(req: dict) -> dict:
    """surface {model: "svi"|"pchip", expiries?: [...]} -> per-expiry fits, IV points, arbitrage and sparsity diagnostics, surface id."""
    extra = set(req) - {"model", "expiries"}
    if extra:
        raise AdapterError("INVALID_INPUT", "unexpected field(s): %s" % ", ".join(sorted(extra)))
    model = req.get("model")
    if model not in MODELS:
        raise AdapterError("INVALID_INPUT", 'model must be "svi" or "pchip"')
    proj = _projection()
    snapshot = json.loads(_snapshot_path().read_text("utf-8"))
    have = [e["expiry_date"] for e in snapshot["expiries"]]
    want = req.get("expiries")
    if want is not None:
        if not isinstance(want, list) or not want or len(set(want)) != len(want) or not all(isinstance(e, str) for e in want):
            raise AdapterError("INVALID_INPUT", "expiries must be a non-empty list of distinct YYYY-MM-DD dates")
        missing = [e for e in want if e not in have]
        if missing:
            raise AdapterError("NOT_FOUND", "expiry not in the projected chain: %s (have %s)" % (", ".join(missing), ", ".join(have)))
        snapshot["expiries"] = [e for e in snapshot["expiries"] if e["expiry_date"] in want]
        snapshot["quotes"] = [q for q in snapshot["quotes"] if q["expiry_date"] in want]
    out = _drive({"action": "build", "snapshot": snapshot, "model": model, "correlation_id": "iatp-" + canon.hash_value(req).split(":")[1][:12],
                  "enforce_freshness": ENFORCE["enforce_freshness"], "reject_on_arbitrage": ENFORCE["reject_on_arbitrage"]})
    n, settings = out["native"], out["settings"]
    if n.get("schema_version") != VERSION or n.get("snapshot_id") != snapshot["snapshot_id"]:
        raise AdapterError("CONTRACT_MISMATCH", "native result is not for the projected snapshot", {"snapshot_id": n.get("snapshot_id")})
    inputs = {s["expiry_date"]: s for s in n["surface_inputs"]}
    expiries = []
    for f in n["fits"]:
        s = inputs[f["expiry_date"]]
        u = f["uncertainty"]
        points = [{"contract_id": _cid(p["instrument_id"], proj), "strike_paise": lib.inr_to_paise(p["strike"]), "right": p["right"],
                   "bid_paise": lib.inr_to_paise(p["bid"]), "ask_paise": lib.inr_to_paise(p["ask"]), "mid_inr": p["mid"],
                   "implied_vol_fraction": p["implied_vol"], "bid_iv_fraction": p["bid_iv"], "ask_iv_fraction": p["ask_iv"],
                   "iv_spread_fraction": p["iv_spread"], "log_moneyness": p["log_moneyness"], "total_variance": p["total_variance"],
                   "vega": p["vega"], "fit_weight": p["weight"], "reprice_error_inr": p["reprice_error_inr"],
                   "is_otm_preferred": p["is_otm_preferred"], "observation_time": p["observation_time"]} for p in f["iv_points"]]
        expiries.append({"expiry": f["expiry_date"], "fit_id": f["fit_id"], "model": f["model"], "fallback_note": f["fallback_note"],
                         "params": f["params"], "converged": f["converged"], "nfev": f["nfev"],
                         "time_to_expiry_years": f["time_to_expiry_years"], "forward_inr": f["forward"], "forward_source": s["forward_source"],
                         "parity_pairs_used": s["parity_pairs_used"], "discount_factor": f["discount_factor"],
                         "rate": s["rate"], "dividend_yield": s["dividend_yield"],
                         "k_min": f["k_min"], "k_max": f["k_max"], "quote_count": f["quote_count"],
                         "weighted_rmse_iv": f["weighted_rmse_iv"], "unweighted_rmse_iv": f["unweighted_rmse_iv"], "max_abs_err_iv": f["max_abs_err_iv"],
                         "is_sparse": f["is_sparse"], "uncertainty_level": u["uncertainty_level"], "sparse_reasons": u["sparse_reasons"],
                         "uncertainty": {k: v for k, v in u.items() if k not in ("expiry_date", "time_to_expiry_years")},
                         "iv_points": points})
    diagnostics = [{"diagnostic_id": d["diagnostic_id"], "stage": d["stage"], "kind": d["kind"], "severity": d["severity"], "expiry": d["expiry_date"],
                    "strike_paise": _paise(d["strike"]), "log_moneyness": d["log_moneyness"], "magnitude": d["magnitude"], "threshold": d["threshold"],
                    "detail": d["detail"]} for d in n["arbitrage_diagnostics"]]
    rejections = [{"contract_id": _cid(r["instrument_id"], proj), "expiry": r["expiry_date"], "strike_paise": _paise(r["strike"]), "right": r["right"],
                   "native_error_code": r["error_code"], "reason": r["reason"], "detail": r["detail"]} for r in n["rejections"]]
    result = {"surface_id": n["surface_id"], "snapshot_id": n["snapshot_id"], "as_of": n["as_of"], "underlying": "NIFTY",
              "native_underlying": n["underlying"], "spot_paise": lib.inr_to_paise(n["spot"]), "model_requested": model,
              "expiries_requested": want,
              "enforce": dict(ENFORCE, max_quote_age_seconds=settings["max_quote_age_seconds"], min_slice_quotes=settings["min_slice_quotes"],
                              sparse_slice_threshold=settings["sparse_slice_threshold"], bootstrap_samples=settings["bootstrap_samples"],
                              random_seed=settings["random_seed"]),
              "expiries": expiries, "arbitrage_diagnostics": diagnostics,
              "sparse_diagnostics": [{"expiry": d["expiry_date"], **{k: v for k, v in d.items() if k not in ("expiry_date",)}} for d in n["sparse_diagnostics"]],
              "rejections": rejections, "rejection_counts": n["rejection_counts"],
              "is_arbitrage_free": n["is_arbitrage_free"], "has_arbitrage_violations": n["has_arbitrage_violations"],
              "has_sparse_expiries": n["has_sparse_expiries"], "total_input_quotes": n["total_input_quotes"],
              "accepted_quotes": n["accepted_quotes"], "rejected_quotes": n["rejected_quotes"],
              "overall_weighted_rmse_iv": n["overall_weighted_rmse_iv"], "min_butterfly_density": n["min_butterfly_density"],
              "min_call_convexity": n["min_call_convexity"], "min_calendar_variance_diff": n["min_calendar_variance_diff"],
              "warnings": n["warnings"], "assumptions": n["assumptions"],
              "plots": None, "plots_unavailable_reason": "the component's plot HTML loads plotly from a CDN; not produced offline",
              "native": {"schema_version": n["schema_version"], "runtime_metadata": n["runtime_metadata"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": settings["random_seed"],
                         "native_schema": VERSION, "result_hash": canon.hash_value(result), "temporal_splits": []},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    _projection()
    out = _drive({"action": "health"}, timeout=60)["native"]
    return {"status": "ok" if out.get("status") == "ok" and out.get("mode") == "fixture" else "degraded",
            "native": {"status": out.get("status"), "service": out.get("service"), "mode": out.get("mode")}}


def capabilities(_req: dict) -> dict:
    return {"reads": ["surface"], "writes": [], "research_only": True,
            "native": {"models": list(MODELS), "enforce": ENFORCE, "native_error_codes": sorted(NATIVE_CODES),
                       "arbitrage_kinds": ["raw_quote_monotonicity", "raw_quote_butterfly", "raw_quote_calendar", "butterfly_density",
                                           "butterfly_call_convexity", "calendar_variance", "put_call_parity"]}}


def selftest(_req: dict) -> dict:
    r = surface({"model": "pchip", "expiries": ["2026-12-15"]})["result"]
    return {"surface_id": r["surface_id"], "accepted_quotes": r["accepted_quotes"], "rejection_counts": r["rejection_counts"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "surface": surface}, NATIVE, "adapter.volatility-surface-engine/v1")

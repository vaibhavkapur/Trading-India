#!/usr/bin/env python3
"""Adapter: factor-investing-engine (#16) — point-in-time multi-factor ranking and a constrained long-only target portfolio.

Research only. A driver in an isolated venv writes the component's five native tables from the scenario history with the
component's own dataset writer, then runs the stock `factor_engine report` CLI. Target weights and "trades" are simulated
rebalance outputs of a backtest; nothing here is an order.
"""
from __future__ import annotations

import csv
import decimal
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "factor-investing-engine"
NATIVE = ["factor_engine report schema_version 1.0.0", "factor_engine input_schema_version 1.0.0", "factor_engine config_version 1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "SCHEMA_MISMATCH": "CONTRACT_MISMATCH", "CONFIG_INVALID": "INVALID_INPUT",
                "MISSING_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE", "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE",
                "LOOKAHEAD_VIOLATION": "NATIVE_ERROR", "INFEASIBLE_CONSTRAINTS": "INVALID_INPUT", "RECONCILIATION_BREAK": "NATIVE_ERROR",
                "DEADLINE_EXCEEDED": "UNAVAILABLE"}
BENCHMARK_ID = "SCENARIO_INDEX"
FEE_SCHEDULE = "fee-zerodha-nse-delivery"
REQUEST_FIELDS = {"signal_date", "top_n", "name_cap_bps", "sector_cap_bps", "turnover_cap_bps"}
COST_COLUMNS = ("brokerage_paise", "stt_paise", "exchange_txn_paise", "sebi_fee_paise", "stamp_duty_paise", "gst_paise", "slippage_paise", "total_cost_paise")
LIMITATIONS = [
    "Scenario data is synthetic (seeded prices and fundamentals); rankings, weights and backtest returns are not evidence of real profitability.",
    "Target weights and trades are simulated monthly-rebalance outputs filled at the next session's close; they are research output, never orders or advice.",
    "Costs use the fixture fee schedule from policy.json applied to the whole history plus the component's default modelled slippage; flat per-trade charges are not modelled.",
    "The scenario fundamentals carry no debt figure, so the low_leverage factor is missing for every name and the quality group rests on return on equity alone.",
    "Bars are not tick-aligned or dividend-adjusted; only the DEMOSTEEL split is back-adjusted. Listing dates are the first bar date.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _env() -> dict:
    return lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture",
                          "FACTOR_ENGINE_LOG_LEVEL": "ERROR", "POLARS_MAX_THREADS": "4"})


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src(), extra_ignore=(".mypy_cache", ".hypothesis"))
    reqs = [ln.strip() for ln in (src / "requirements-runtime.lock").read_text("utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    py = lib.make_venv(NAME, (3, 9), reqs)
    cp = lib.run([py, "-m", "factor_engine", "--version"], env=_env(), timeout=120)
    return {"source": str(src), "venv_python": str(py), "requirements": reqs, "engine_version": cp.stdout.decode().strip()}


def _driver(cmd: str, payload: dict, workdir: pathlib.Path, timeout: float) -> dict:
    if not _py().exists() or not (_src() / "src" / "factor_engine").is_dir():
        raise AdapterError("NOT_BUILT", "venv or component source missing (run the `build` op)")
    workdir.mkdir(parents=True, exist_ok=True)
    f = workdir / (cmd + ".json")
    f.write_text(json.dumps(payload, sort_keys=True))
    cp = lib.run([_py(), pathlib.Path(__file__).with_name("driver.py"), cmd, f], cwd=workdir, env=_env(), timeout=timeout, check=False)
    lines = [ln for ln in cp.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
    try:
        out = json.loads(lines[-1])
    except (IndexError, ValueError):
        raise AdapterError("NATIVE_ERROR", "driver printed no result (rc=%d)" % cp.returncode, {"stderr": cp.stderr.decode("utf-8", "replace")[-2000:]})
    if not out.get("ok"):
        _native_error(out.get("error") or {}, cp.returncode)
    return out


def _native_error(err: dict, rc):
    code = err.get("code")
    raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native factor engine refused: %s: %s" % (code, err.get("message")),
                       {"native_code": code, "message": err.get("message"), "details": err.get("details"), "rc": rc})


def _fraction(ppm: int) -> str:
    return format((decimal.Decimal(ppm) / 1000000).normalize(), "f")


def _cost_schedule(sc: "lib.Scenario", first_session: str) -> dict:
    fees = sc.json("policy.json")["fees"]
    sched = next(s for s in fees["schedules"] if s["schedule_id"] == FEE_SCHEDULE)
    comp = {c["name"]: c for c in sched["components"]}
    stt = comp["stt"]
    return {"schema_version": "1.0.0", "schedule_id": "%s@%s" % (FEE_SCHEDULE, fees["revision"]), "synthetic": True, "currency": "INR",
            "notes": "Projected from the flagship fixture policy.json (%s). Fixture rates, not statutory or broker rates. Applied from the first "
                     "scenario session; flat per-trade charges are not representable; slippage is the component default." % sched["schedule_id"],
            "entries": [{"effective_from": first_session, "effective_to": None, "brokerage": _fraction(comp["brokerage"]["rate_ppm"]),
                         "stt_buy": _fraction(stt["rate_ppm"] if "BUY" in stt["sides"] else 0), "stt_sell": _fraction(stt["rate_ppm"] if "SELL" in stt["sides"] else 0),
                         "exchange_txn": _fraction(comp["exchange_txn"]["rate_ppm"]), "sebi_fee": _fraction(comp["sebi_fee"]["rate_ppm"]),
                         "stamp_duty_buy": _fraction(comp["stamp_duty"]["rate_ppm"]), "gst_on_fees": _fraction(comp["gst"]["rate_ppm"]),
                         "slippage": "0.001"}]}


def project(_req: dict) -> dict:
    """Build the native dataset directory (five parquet tables, cost schedule, manifest) with the component's write_dataset."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    sessions = sc.json("calendar.json")["sessions"]
    with open(sc.path("generated/universe.csv"), newline="") as f:
        universe = list(csv.DictReader(f))
    splits = {a["symbol"]: {"ex_date": a["ex_date"], "numerator": a["ratio_old"], "denominator": a["ratio_new"]}
              for a in sc.json("instruments.json")["corporate_actions"] if a["kind"] == "split"}
    cost = _cost_schedule(sc, sessions[0])
    spec = {"scenario_dir": str(sc.dir), "scenario_id": sc.manifest["scenario_id"], "out_dir": str(rd / "dataset"), "exchange": "NSE",
            "benchmark_id": BENCHMARK_ID, "price_adjustments": splits, "cost_schedule": cost,
            "component_src": str(_src()), "health_config": str(rd / "health.toml"),
            "special_cases": {"restated_fundamentals": "SYN005 2026-06-30 revision 1 (published 40 days after revision 0)",
                              "delisted": "OLDDEMO last session 2026-11-19", "split_back_adjusted": sorted(splits)}}
    out = _driver("project", spec, rd / "work", timeout=300)
    projection = {"scenario_manifest_hash": sc.manifest_hash, "dataset_id": out["dataset_id"],
                  "instrument_id_by_symbol": {u["symbol"]: u["symbol"] for u in universe}, "isin_by_symbol": {u["symbol"]: u["isin"] for u in universe},
                  "benchmark_id": BENCHMARK_ID, "fee_schedule": FEE_SCHEDULE, "cost_schedule": cost, "price_adjustments": splits,
                  "tables": out["tables"], "content_sha256": out["content_sha256"], "first_session": out["first_session"], "last_session": out["last_session"],
                  "month_end_sessions": out["month_end_sessions"],
                  "field_mapping": {"book_equity_paise": "fundamentals.csv book_value_paise", "total_debt_paise": "null (no scenario source)",
                                    "ingested_at_utc": "published_at (no scenario ingest time)", "listing_date": "first bar date",
                                    "tick_size_paise": "1 (bars.csv closes are not tick-aligned)", "traded_value_paise": "close x volume",
                                    "benchmark level": "index.csv index_close_paise / 100"},
                  "input_files": {"dataset/" + k: v for k, v in out["files"].items()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _int(req: dict, key: str, lo: int, hi: int):
    if key not in req or req[key] is None:
        return None
    v = req[key]
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise AdapterError("INVALID_INPUT", "%s must be an integer in %d..%d" % (key, lo, hi))
    return v


def _bps_fraction(bps: int) -> str:
    return format((decimal.Decimal(bps) / 10000).normalize(), "f")


def _symbol(row: dict, proj: dict) -> str:
    sym = row["instrument_id"]
    if sym not in proj["instrument_id_by_symbol"]:
        raise AdapterError("CONTRACT_MISMATCH", "native instrument id %r is not in the projection" % sym)
    return sym


def factor_portfolio(req: dict) -> dict:
    """factor_portfolio {signal_date?, top_n?, name_cap_bps?, sector_cap_bps?, turnover_cap_bps?}"""
    unknown = set(req) - REQUEST_FIELDS
    if unknown:
        raise AdapterError("INVALID_INPUT", "unknown request fields: %s" % ", ".join(sorted(unknown)))
    proj = _projection()
    signal_date = req.get("signal_date", proj["month_end_sessions"][-1])
    if not isinstance(signal_date, str) or len(signal_date) != 10:
        raise AdapterError("INVALID_INPUT", "signal_date must be YYYY-MM-DD (a month-end session of the scenario history)")
    if signal_date not in proj["month_end_sessions"]:
        raise AdapterError("INVALID_INPUT", "signal_date %s is not a month-end session with a following execution session (last: %s)"
                           % (signal_date, proj["month_end_sessions"][-1]))
    overrides = {"data.benchmark_id": BENCHMARK_ID, "report.demo_signal_date": signal_date}
    top_n = _int(req, "top_n", 1, 1000)
    if top_n is not None:
        overrides["portfolio.top_n"] = top_n
        overrides["portfolio.buffer_rank"] = top_n * 3 // 2          # the component default keeps the same 1.5x retention buffer (20 -> 30)
    for key, native in (("name_cap_bps", "portfolio.name_cap"), ("sector_cap_bps", "portfolio.sector_cap"), ("turnover_cap_bps", "portfolio.turnover_cap")):
        v = _int(req, key, 1, 10000)
        if v is not None:
            overrides[native] = _bps_fraction(v)
    rd = lib.run_dir(NAME)
    data_hash = lib.canon.hash_value(proj["input_files"])
    job = rd / "jobs" / lib.canon.hash_value({"data": data_hash, "overrides": overrides}).split(":")[1][:24]
    out = _driver("run", {"job_dir": str(job), "component_src": str(_src()), "dataset_dir": str(rd / "dataset"), "overrides": overrides,
                          "signal_date": signal_date, "deadline_seconds": 300}, job, timeout=600)
    native = out["native"]
    if "extract" not in out:
        if native.get("error"):
            _native_error(native["error"], native["rc"])
        raise AdapterError("NATIVE_ERROR", "factor_engine report failed (rc=%s)" % native["rc"], {"rc": native["rc"], "stderr": native.get("stderr_tail")})
    x = json.loads(pathlib.Path(out["extract"]).read_text("utf-8"), parse_float=lambda s: s)   # native floats stay decimal strings
    rep, meta = x["report"], x["run_metadata"]
    if rep["schema_version"] != "1.0.0" or rep["contract_schema_version"] != "1.0.0":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report schema %r / %r" % (rep["schema_version"], rep["contract_schema_version"]))
    if rep["trading_mode"] != "fixture" or x["dataset"]["dataset_id"] != proj["dataset_id"] or x["dataset"]["synthetic"] is not True:
        raise AdapterError("CONTRACT_MISMATCH", "native report is not for the projected synthetic dataset in fixture mode")
    if meta["report_sha256"] != x["report_sha256_recomputed"]:
        raise AdapterError("CONTRACT_MISMATCH", "run_metadata.report_sha256 does not match report.json")
    if signal_date not in x["signal_dates"]:
        raise AdapterError("CONTRACT_MISMATCH", "the native run has no rebalance on %s" % signal_date)
    isin = proj["isin_by_symbol"]
    rankings = []
    for r in x["rankings"]:
        sym = _symbol(r, proj)
        rankings.append({"symbol": sym, "isin": isin[sym], "sector": r["sector"], "rank": r["rank"], "composite_score": r["composite"],
                         "group_scores": {k[len("score__"):]: v for k, v in sorted(r.items()) if k.startswith("score__")},
                         "factor_z": {k[len("z__"):]: v for k, v in sorted(r.items()) if k.startswith("z__")},
                         "factors_present": r["factors_present"], "imputed_groups": r["imputed_groups"], "unranked_reason": r["unranked_reason"]})
    weights = [{"symbol": _symbol(w, proj), "isin": isin[w["instrument_id"]], "sector": w["sector"], "weight_ppm": w["weight_ppm"]} for w in x["weights"]]
    execution_date = x["weights"][0]["execution_date"] if x["weights"] else None
    invested = sum(w["weight_ppm"] for w in weights)
    by_sector: dict = {}
    for w in weights:
        by_sector[w["sector"]] = by_sector.get(w["sector"], 0) + w["weight_ppm"]
    trades = [dict({"symbol": _symbol(t, proj), "isin": isin[t["instrument_id"]], "rebalance_id": t["rebalance_id"], "direction": t["side"],
                    "shares": t["quantity"], "price_paise": t["price_paise"], "notional_paise": t["notional_paise"], "simulated": True},
                   **{k: t[k] for k in COST_COLUMNS}) for t in x["trades"]]
    observations = [{"symbol": _symbol(o, proj), "factor_id": o["factor_id"], "factor_version": o["factor_version"], "value": o["value"], "unit": o["unit"],
                     "as_of_utc": o["as_of_utc"], "available_at_utc": o["available_at_utc"], "status": o["status"], "missing_reason": o["missing_reason"],
                     "observation_id": o["observation_id"]} for o in x["factor_observations"]]
    m3 = x["m3"]
    cons = m3["constraints"]
    portfolio = rep["config"]["portfolio"]
    result = {"signal_date": signal_date, "execution_date": execution_date,
              "parameters": {"top_n": portfolio["top_n"], "buffer_rank": portfolio["buffer_rank"], "weighting": portfolio["weighting"],
                             "name_cap_ppm": cons["name_cap_ppm"], "sector_cap_ppm": cons["sector_cap_ppm"], "turnover_cap_ppm": cons["turnover_cap_ppm"]},
              "rankings": rankings, "target_weights": weights, "cash_ppm": 1000000 - invested, "invested_ppm": invested,
              "sector_weights_ppm": dict(sorted(by_sector.items())), "trades": trades, "factor_observations": observations,
              "nav_summary": {"initial_capital_inr": rep["summary"]["initial_capital_inr"], "final_nav_inr": rep["summary"]["final_nav_inr"],
                              "period": rep["summary"]["period"], "rebalances": rep["summary"]["rebalances"],
                              "strategy_net_total_return": rep["summary"]["strategy_net_total_return"], "benchmark_total_return": rep["summary"]["benchmark_total_return"],
                              "first": x["nav"]["first"], "last": x["nav"]["last"], "at_signal_and_execution": x["nav"]["at_signal_and_execution"],
                              "strategy_net_of_costs": rep["performance"]["strategy_net_of_costs"], "benchmark": rep["performance"]["benchmark"],
                              "costs_and_turnover": rep["costs_and_turnover"]},
              "constraint_report": {"constraints": cons, "at_signal_date": m3["this_milestone_portfolio"], "unconstrained_baseline": m3["baseline_portfolio"],
                                    "across_all_rebalances": m3["across_all_rebalances"]},
              "native_checks": {"scenario_checks": [{"id": c["id"], "passed": c["passed"]} for c in rep["scenario_checks"]],
                                "failure_scenarios": [{"scenario": f["scenario"], "expected_code": f["expected_code"], "observed_code": f["observed_code"], "passed": f["passed"]}
                                                      for f in rep["failure_scenarios"]],
                                "failed": native["summary"]["failed_checks"], "state": native["summary"]["state"]},
              "units": {"weight_ppm": "integer parts per million of NAV; target weights + cash = 1,000,000", "*_paise": "integer paise",
                        "scores, factor values, returns": "decimal strings as printed by the component", "shares": "units"},
              "native": {"report_id": rep["report_id"], "report_sha256": meta["report_sha256"], "config_sha256": rep["config_sha256"], "dataset_id": proj["dataset_id"],
                         "engine_version": rep["engine_version"], "disclaimer": rep["disclaimer"], "config": rep["config"]}}
    splits = [{"fold": f["fold"], "train": {"from": f["train_window"]["start"], "to": f["train_window"]["end"]}, "validation": None,
               "test": {"from": f["test_window"]["start"], "to": f["test_window"]["end"]}} for f in x["walk_forward"]["folds"]]
    result["walk_forward"] = {"folds": [dict(sp, baseline_test=f["test"]["baseline"], variants_compared=f["variants_compared"])
                                        for sp, f in zip(splits, x["walk_forward"]["folds"])],
                              "note": "evaluation windows of the single baseline configuration; no variant selection is run by this adapter",
                              "limitations": x["walk_forward"]["limitations"]}
    result["point_in_time"] = {"rule": "a fundamentals row is used only if published_at_utc <= 15:30 IST of the signal date; the latest released revision per fiscal quarter wins",
                               "at_signal_date": x["pit"]}
    stable_meta = {k: meta[k] for k in ("command", "environment", "failed_checks", "report_sha256", "table_rows", "workload")}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": None, "native_schema": "factor_engine report 1.0.0",
                         "result_hash": lib.canon.hash_value(result), "temporal_splits": splits, "report_sha256": meta["report_sha256"],
                         "scenario_manifest_hash": proj["scenario_manifest_hash"], "native_run_metadata": stable_meta,
                         "wall_clock_fields_omitted": ["run_metadata.run_id", "run_metadata.started_at", "run_metadata.duration_seconds", "run_metadata.metrics (timers)"],
                         "native_rc": native["rc"]},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    """Real native call: the stock `factor_engine health` CLI against the projected dataset (its own fixture before projection)."""
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "venv missing (run the `build` op)")
    rd = lib.run_dir(NAME)
    projected = (rd / "dataset" / "manifest.json").exists()
    dataset = rd / "dataset" if projected else _src() / "fixtures" / "synthetic_v1"
    cp = lib.run([_py(), "-m", "factor_engine", "health", "--config", rd / "health.toml" if projected else _src() / "config" / "baseline.toml", "--fixtures-dir", dataset,
                  "--output-dir", rd / "health-out"], cwd=rd, env=dict(_env(), FACTOR_ENGINE_LOG_LEVEL="ERROR"), timeout=120, check=False)
    if cp.returncode != 0:
        text = cp.stderr.decode("utf-8", "replace")
        start = text.rfind('{\n  "error"')
        err = json.loads(text[start:])["error"] if start >= 0 else {"code": None, "message": text[-500:]}
        return {"status": "degraded", "native": {"rc": cp.returncode, "error": err, "projected": projected}}
    body = json.loads(cp.stdout.decode("utf-8"), parse_float=lambda s: s)
    return {"status": "ok" if body.get("status") == "ok" else "degraded",
            "native": {"status": body.get("status"), "dataset_id": body.get("dataset_id"), "capabilities": body.get("capabilities"),
                       "network_access": body.get("network_access"), "projected": projected}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["factor_portfolio"], "writes": [], "signal_dates": {"first_month_end": proj["month_end_sessions"][0], "last": proj["month_end_sessions"][-1]},
            "universe_symbols": len(proj["instrument_id_by_symbol"]),
            "native": {"entry_point": "python -m factor_engine report", "dataset_id": proj["dataset_id"], "schemas": NATIVE}}


def selftest(_req: dict) -> dict:
    r = factor_portfolio({})
    return {"signal_date": r["result"]["signal_date"], "holdings": len(r["result"]["target_weights"]), "cash_ppm": r["result"]["cash_ppm"],
            "report_sha256": r["manifest"]["report_sha256"], "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "factor_portfolio": factor_portfolio, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.factor-investing-engine/v1")

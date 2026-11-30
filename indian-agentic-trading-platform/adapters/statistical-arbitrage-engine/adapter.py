#!/usr/bin/env python3
"""Adapter: statistical-arbitrage-engine (#15) — walk-forward cointegrated-pairs research with borrow feasibility.

Research only. A driver in an isolated venv writes the component's parquet fixture from the scenario CSVs and calls the
library walk-forward pipeline. "Trades" are in-memory paper simulations inside the component; nothing is an order.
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

NAME = "statistical-arbitrage-engine"
SCHEMA = "1.0.0"
NATIVE = ["stat_arb schema_version 1.0.0"]
# No lockfile in the component: these are the exact versions of its own working environment.
REQUIREMENTS = ["numpy==2.0.2", "scipy==1.13.1", "pandas==2.3.3", "patsy==1.0.3", "statsmodels==0.14.6", "polars==1.36.1", "duckdb==1.4.5"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "SCHEMA_VERSION_MISMATCH": "CONTRACT_MISMATCH", "CONFIG_INVALID": "INVALID_INPUT",
                "MISSING_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE", "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE",
                "LOOKAHEAD_VIOLATION": "NATIVE_ERROR", "MISSING_BORROW_ASSUMPTION": "NATIVE_ERROR", "RECONCILIATION_FAILED": "NATIVE_ERROR",
                "INSUFFICIENT_OBSERVATIONS": "INVALID_INPUT", "UNSAFE_WRITE_BLOCKED": "DENIED"}
DEFAULT_SEED = 20261128                       # the component's own default seed (drives only the block bootstrap)
DEFAULT_WF = {"train": 180, "validation": 0, "test": 60}
FEE_SCHEDULE = "fee-zerodha-nse-delivery"
REQUEST_FIELDS = {"symbols", "borrow_policy", "seed", "walk_forward"}
MONEY = ("gross_pnl_inr", "total_costs_inr", "net_pnl_inr")
LIMITATIONS = [
    "Scenario data is synthetic (a seeded factor-model random walk); any P&L here is not evidence of real profitability.",
    "Pairs are selected by statistical tests on synthetic prices; with random-walk data a selected pair is a false discovery by construction.",
    "Borrow availability and fees are the single 2026-11-26 scenario snapshot applied to every fold (the scenario has no borrow history): the borrow assumption looks ahead and is not point-in-time.",
    "Costs are proportional rates from the fixture fee schedule in policy.json plus the component's default 5 bps slippage; flat per-trade charges are not modelled and delivery rates are applied to a short-selling strategy.",
    "Paper trades are an in-memory simulation at daily closes with no order book, no fills and no margin model; hypothetical short legs are unverified.",
    "Research output only: it is never an order, a signal to trade or an approval.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src(), extra_ignore=(".mypy_cache",))
    py = lib.make_venv(NAME, (3, 9), REQUIREMENTS)
    cp = lib.run([py, "-c", "import sys, numpy, scipy, statsmodels, polars, duckdb; print(sys.version.split()[0], numpy.__version__, "
                      "scipy.__version__, statsmodels.__version__, polars.__version__, duckdb.__version__)"], timeout=120)
    names = ["python", "numpy", "scipy", "statsmodels", "polars", "duckdb"]
    return {"source": str(src), "venv_python": str(py), "versions": dict(zip(names, cp.stdout.decode().split())), "requirements": REQUIREMENTS}


def _driver(cmd: str, payload: dict, workdir: pathlib.Path, timeout: float) -> dict:
    if not _py().exists() or not (_src() / "src" / "stat_arb").is_dir():
        raise AdapterError("NOT_BUILT", "venv or component source missing (run the `build` op)")
    workdir.mkdir(parents=True, exist_ok=True)
    f = workdir / (cmd + ".json")
    f.write_text(json.dumps(payload, sort_keys=True))
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture",
                         "POLARS_MAX_THREADS": "1", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "PYTHONHASHSEED": "0"})
    cp = lib.run([_py(), pathlib.Path(__file__).with_name("driver.py"), cmd, f], cwd=workdir, env=env, timeout=timeout, check=False)
    lines = [ln for ln in cp.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
    try:
        out = json.loads(lines[-1])
    except (IndexError, ValueError):
        raise AdapterError("NATIVE_ERROR", "driver printed no result (rc=%d)" % cp.returncode, {"stderr": cp.stderr.decode("utf-8", "replace")[-2000:]})
    if not out.get("ok"):
        err = out.get("error") or {}
        code = err.get("code")
        raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native pipeline failed: %s: %s" % (code, err.get("message")),
                           {"native_code": code, "message": err.get("message"), "details": err.get("details"), "rc": cp.returncode})
    return out


def _rows(sc: "lib.Scenario", rel: str) -> list:
    with open(sc.path(rel), newline="") as f:
        return list(csv.DictReader(f))


def _inr(paise: int) -> str:
    return lib.paise_to_inr(paise)


def _bps(ppm: int) -> str:
    return format(decimal.Decimal(ppm) / 100, "f")


def _costs(sc: "lib.Scenario") -> dict:
    """Native TradingCostConfig from one policy.json fee schedule (ppm -> bps). Flat components have no native field."""
    fees = sc.json("policy.json")["fees"]
    sched = next(s for s in fees["schedules"] if s["schedule_id"] == FEE_SCHEDULE)
    comp = {c["name"]: c for c in sched["components"]}
    stt = comp["stt"]
    return {"effective_date": sched["effective_from"], "brokerage_bps": _bps(comp["brokerage"]["rate_ppm"]),
            "stt_buy_bps": _bps(stt["rate_ppm"] if "BUY" in stt["sides"] else 0), "stt_sell_bps": _bps(stt["rate_ppm"] if "SELL" in stt["sides"] else 0),
            "exchange_txn_bps": _bps(comp["exchange_txn"]["rate_ppm"]), "sebi_fee_bps": _bps(comp["sebi_fee"]["rate_ppm"]),
            "stamp_duty_buy_bps": _bps(comp["stamp_duty"]["rate_ppm"]), "gst_rate": format(decimal.Decimal(comp["gst"]["rate_ppm"]) / 1000000, "f")}


def project(_req: dict) -> dict:
    """Write the native fixture directory (instruments/bars/borrow parquet + manifest) from the scenario CSVs."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    universe = _rows(sc, "generated/universe.csv")
    sessions = sc.json("calendar.json")["sessions"]
    listings = {l["symbol"]: l for l in sc.listings() if l["exchange"] == "NSE"}
    splits = {a["symbol"]: a for a in sc.json("instruments.json")["corporate_actions"] if a["kind"] == "split"}
    ids = {u["symbol"]: "%s_EQ:%s" % (u["exchange"], u["isin"]) for u in universe}
    first_bar, bars = {}, []
    for r in _rows(sc, "generated/bars.csv"):
        sym, day = r["symbol"], r["session"]
        first_bar.setdefault(sym, day)
        close = int(r["close_paise"])
        adj = decimal.Decimal(close) / 100
        a = splits.get(sym)
        if a and day < a["ex_date"]:                       # back-adjust the pre-split history onto the post-split share basis
            adj = adj * a["ratio_old"] / a["ratio_new"]
        stamp = day + "T10:00:00+00:00"
        bars.append({"instrument_id": ids[sym], "trade_date": day, "open_inr": _inr(int(r["open_paise"])), "high_inr": _inr(int(r["high_paise"])),
                     "low_inr": _inr(int(r["low_paise"])), "close_inr": _inr(close), "adj_close_inr": format(adj, "f"),
                     "volume": int(r["volume_shares"]), "turnover_inr": _inr(close * int(r["volume_shares"])), "is_suspended": False,
                     "source": "scenario:generated/bars.csv", "observation_time_utc": stamp, "ingestion_time_utc": stamp,
                     "session_label_ist": "NSE_REGULAR_0915_1530_IST"})
    start = sessions[0]
    instruments, assumed_tick = [], []
    for u in universe:
        sym = u["symbol"]
        l = listings.get(sym)
        if l is None:
            assumed_tick.append(sym)
        instruments.append({"instrument_id": ids[sym], "isin": u["isin"], "exchange": u["exchange"], "segment": u["exchange"] + "_EQ",
                            "trading_symbol": sym, "sector": u["sector"], "tick_size_inr": _inr(l["tick_paise"] if l else 5),
                            "lot_size": l["lot_size"] if l else 1, "listing_date": first_bar[sym], "delisting_date": u["last_session"] or None,
                            "effective_date": start, "source": "scenario:generated/universe.csv",
                            "observation_time_utc": start + "T03:00:00+00:00", "ingestion_time_utc": start + "T03:00:00+00:00"})
    borrow, borrow_status = [], {u["symbol"]: {"status": "no_row", "fee_bps_per_year": None} for u in universe}
    for r in _rows(sc, "generated/borrow.csv"):
        available = r["borrow_available"] == "true"
        fee = r["borrow_fee_bps_per_year"] or None
        borrow_status[r["symbol"]] = {"status": "available" if available else "unavailable", "fee_bps_per_year": int(fee) if fee else None,
                                      "scenario_as_of": r["as_of"]}
        # An unavailable row with a null fee would be read natively as a *missing* assumption (and so become tradable as a
        # hypothetical short under flag_hypothetical). "0" is a sentinel that reaches the native BORROW_UNAVAILABLE branch;
        # the pair is blocked there, so the sentinel never prices anything.
        borrow.append({"instrument_id": ids[r["symbol"]], "effective_date": start, "slbm_eligible": None, "borrow_available": available,
                       "borrow_fee_bps_annual": fee if fee else (None if available else "0"), "max_short_qty": None, "recall_risk": "UNKNOWN",
                       "source": "scenario:generated/borrow.csv", "observation_time_utc": start + "T03:15:00+00:00",
                       "ingestion_time_utc": start + "T03:15:00+00:00"})
    spec = {"out_dir": str(rd / "fixture"), "schema_version": SCHEMA, "source": "scenario:" + sc.manifest["scenario_id"],
            "date_range": {"start_date": min(first_bar.values()), "end_date": bars[-1]["trade_date"] if bars else None,
                           "trading_days": len({b["trade_date"] for b in bars})},
            "instruments": instruments, "bars": bars, "borrow": borrow}
    out = _driver("project", spec, rd / "work", timeout=300)
    (rd / "work" / "project.json").unlink()                 # 79k bar rows; the parquet files are the projection
    projection = {"scenario_manifest_hash": sc.manifest_hash, "instrument_id_by_symbol": ids, "borrow_by_symbol": borrow_status,
                  "sectors": {u["symbol"]: u["sector"] for u in universe},
                  "borrow_effective_date": {"native": start, "note": "the scenario borrow snapshot (as_of 2026-11-26) is applied from the first session so that every fold sees it; not point-in-time"},
                  "unavailable_fee_sentinel": "borrow_available=false rows carry native borrow_fee_bps_annual \"0\" (null would be treated as missing, not unavailable)",
                  "split_adjustment": {s: {"ex_date": a["ex_date"], "adj_close": "close * %d / %d before the ex-date" % (a["ratio_old"], a["ratio_new"])} for s, a in splits.items()},
                  "assumed_tick_and_lot": {"tick_size_inr": "0.05", "lot_size": 1, "symbols": len(assumed_tick),
                                           "note": "universe.csv has no tick or lot; the pipeline does not use them"},
                  "turnover": "turnover_inr = close * volume", "date_range": spec["date_range"], "costs": _costs(sc), "fee_schedule": FEE_SCHEDULE,
                  "fixture_files": out["files"],
                  "input_files": dict({"fixture/" + k: v["sha256"] for k, v in out["files"].items()}, **{"fixture/manifest.json": out["manifest_sha256"]})}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _posint(v, name: str, allow_zero: bool = False) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < (0 if allow_zero else 1):
        raise AdapterError("INVALID_INPUT", "%s must be a %s integer (trading sessions)" % (name, "non-negative" if allow_zero else "positive"))
    return v


def _paise(doc: dict, keys) -> dict:
    return {k[:-4] + "_paise": lib.inr_to_paise(doc[k]) for k in keys}


def _legs(pair_id: str, proj: dict) -> list:
    y, _, x = pair_id.partition("__")
    out = []
    for role, sym in (("Y", y), ("X", x)):
        if sym not in proj["borrow_by_symbol"]:
            raise AdapterError("CONTRACT_MISMATCH", "native pair %s names a symbol outside the projection" % pair_id)
        b = proj["borrow_by_symbol"][sym]
        out.append({"leg": role, "symbol": sym, "borrow_status": b["status"], "borrow_fee_bps_per_year": b["fee_bps_per_year"]})
    return out


def pairs(req: dict) -> dict:
    """pairs {symbols?: [...], borrow_policy: "strict_block"|"flag_hypothetical", seed?, walk_forward?: {train, validation, test}}"""
    unknown = set(req) - REQUEST_FIELDS
    if unknown:
        raise AdapterError("INVALID_INPUT", "unknown request fields: %s" % ", ".join(sorted(unknown)))
    policy = req.get("borrow_policy")
    if policy not in ("strict_block", "flag_hypothetical"):
        raise AdapterError("INVALID_INPUT", 'borrow_policy is required: "strict_block" or "flag_hypothetical"')
    seed = req.get("seed", DEFAULT_SEED)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2 ** 32:
        raise AdapterError("INVALID_INPUT", "seed must be an integer in 0..2^32-1")
    wf_req = req.get("walk_forward", DEFAULT_WF)
    if not isinstance(wf_req, dict) or set(wf_req) - {"train", "validation", "test"} or not {"train", "test"} <= set(wf_req):
        raise AdapterError("INVALID_INPUT", "walk_forward must be {train, validation?, test} in trading sessions")
    if wf_req.get("validation") not in (None, 0):
        raise AdapterError("UNSUPPORTED", "the component has no validation window: folds are train, a one-session purge, then test; pass validation 0 or omit it")
    wf = {"train": _posint(wf_req["train"], "walk_forward.train"), "test": _posint(wf_req["test"], "walk_forward.test"), "purge": 1}
    wf["step"] = wf["test"]                                  # consecutive, non-overlapping test windows
    proj = _projection()
    symbols = req.get("symbols")
    ids = None
    if symbols is not None:
        if not isinstance(symbols, list) or len(symbols) < 2 or len(set(symbols)) != len(symbols) or not all(isinstance(s, str) for s in symbols):
            raise AdapterError("INVALID_INPUT", "symbols must be a list of at least two distinct symbols")
        missing = [s for s in symbols if s not in proj["instrument_id_by_symbol"]]
        if missing:
            raise AdapterError("NOT_FOUND", "symbols not in the scenario universe: %s" % ", ".join(missing))
        symbols = sorted(symbols)
        ids = [proj["instrument_id_by_symbol"][s] for s in symbols]
    rd = lib.run_dir(NAME)
    params = {"borrow_policy": policy, "seed": seed, "walk_forward": wf, "costs": proj["costs"], "instrument_ids": ids}
    data_hash = lib.canon.hash_value({"fixture": proj["input_files"], "symbols": symbols})
    job = rd / "jobs" / lib.canon.hash_value({"data": data_hash, "params": params}).split(":")[1][:24]
    _driver("run", dict(params, fixture_dir=str(rd / "fixture"), job_dir=str(job)), job, timeout=900)
    doc = json.loads((job / "result.json").read_text("utf-8"), parse_float=lambda s: s)   # native floats stay decimal strings
    report = doc["report"]
    if doc.get("schema_version") != SCHEMA or report.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native schema_version %r (adapter is written for %s)" % (report.get("schema_version"), SCHEMA))
    if report.get("execution_mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "native report execution_mode is %r" % report.get("execution_mode"))
    trades_by_fold: dict = {}
    trades = []
    for t in doc["trades"]:
        fold_index = int(t["trade_id"].split("_")[1][1:])
        costs = t["costs"]
        rec = {"trade_id": t["trade_id"], "fold_index": fold_index, "pair_id": t["pair_id"], "legs": _legs(t["pair_id"], proj),
               "spread_direction": {1: "long_Y_short_X", -1: "short_Y_long_X"}[t["direction"]],
               "entry_date": t["entry_date"], "exit_date": t["exit_date"], "holding_days": t["holding_days"],
               "y_shares": t["y_qty"], "x_shares": t["x_qty"],
               "y_entry_paise": lib.inr_to_paise(t["y_entry_inr"]), "x_entry_paise": lib.inr_to_paise(t["x_entry_inr"]),
               "y_exit_paise": lib.inr_to_paise(t["y_exit_inr"]), "x_exit_paise": lib.inr_to_paise(t["x_exit_inr"]),
               "gross_notional_paise": lib.inr_to_paise(t["gross_notional_inr"]), "gross_pnl_paise": lib.inr_to_paise(t["gross_pnl_inr"]),
               "net_pnl_paise": lib.inr_to_paise(t["net_pnl_inr"]),
               "costs": {k[:-4] + "_paise": lib.inr_to_paise(v) for k, v in costs.items() if k.endswith("_inr")},
               "exit_reason": t["exit_reason"], "feasibility": t["feasibility"], "is_hypothetical": t["is_hypothetical"], "warnings": t["warnings"],
               "paper_simulation": True}
        trades.append(rec)
        trades_by_fold.setdefault(fold_index, []).append(rec)
    folds, splits = [], []
    for f in report["folds"]:
        blocked = []
        for pair_id, text in sorted(f["infeasible_pairs"].items()):
            code, _, reason = text.partition(": ")
            blocked.append({"pair_id": pair_id, "native_code": code, "reason": reason, "legs": _legs(pair_id, proj)})
        fold_trades = trades_by_fold.get(f["fold_index"], [])
        hypothetical = sorted({t["pair_id"] for t in fold_trades if t["is_hypothetical"]})
        fits = {x["pair_id"]: x for x in doc["selected_fits_by_fold"].get(str(f["fold_index"]), [])}
        split = {"fold_id": f["fold_id"], "train": {"from": f["train_start"], "to": f["train_end"]}, "validation": None,
                 "test": {"from": f["test_start"], "to": f["test_end"]}}
        splits.append(split)
        folds.append(dict(split, fold_index=f["fold_index"], universe_size=f["universe_size"], candidate_pairs_tested=f["candidate_pairs_tested"],
                          candidate_pairs=[{"pair_id": p, "legs": _legs(p, proj),
                                            "hedge_ratio_beta": fits[p]["hedge_ratio"]["beta"] if p in fits else None,
                                            "adjusted_pvalue": fits[p]["adjusted_pvalue"] if p in fits else None,
                                            "half_life_days": fits[p]["half_life_days"] if p in fits else None}
                                           for p in f["selected_pairs"]],
                          feasible_pairs=f["feasible_pairs"], blocked_pairs=blocked,
                          hypothetical_pairs=[{"pair_id": p, "native_code": "HYPOTHETICAL_SHORT_UNVERIFIED", "legs": _legs(p, proj)} for p in hypothetical],
                          trades_executed=f["trades_executed"], contains_hypothetical_shorts=f["contains_hypothetical_shorts"],
                          net_return_pct=f["net_return_pct"], gross_return_pct=f["gross_return_pct"], annualized_sharpe_net=f["annualized_sharpe_net"],
                          max_drawdown_pct=f["max_drawdown_pct"], warnings=f["warnings"], **_paise(f, MONEY)))
    result = {"borrow_policy": policy, "seed": seed, "symbols": symbols, "universe": "all scenario universe names" if symbols is None else "requested symbols only",
              "walk_forward": {"train_sessions": wf["train"], "validation_sessions": None, "test_sessions": wf["test"], "step_sessions": wf["step"], "purge_sessions": wf["purge"]},
              "folds": folds, "trades": trades,
              "aggregate": dict({"total_trades": report["total_trades"], "contains_hypothetical_shorts": report["contains_hypothetical_shorts"],
                                 "net_return_pct": report["aggregate_net_return_pct"], "sharpe_net": report["aggregate_sharpe_net"],
                                 "max_drawdown_pct": report["aggregate_max_drawdown_pct"]},
                                **{k[len("aggregate_"):-4] + "_paise": lib.inr_to_paise(report[k])
                                   for k in ("aggregate_gross_pnl_inr", "aggregate_total_costs_inr", "aggregate_net_pnl_inr")}),
              "baselines": report["baselines"], "bootstrap_intervals": report["bootstrap_intervals"],
              "cost_model": {"fee_schedule": proj["fee_schedule"], "rates": report["config"]["costs"], "borrow": "per-name annual bps from borrow.csv; 450 bps default for hypothetical legs (component default)"},
              "units": {"*_paise": "integer paise converted exactly from the component's 2-place rupee strings", "*_pct, sharpe, beta, pvalue": "decimal strings as printed by the component",
                        "y_shares/x_shares": "shares (units)"},
              "native": {"schema_version": report["schema_version"], "disclaimer": report["disclaimer"], "assumptions": report["assumptions"],
                         "counts": report["observability"]["counts"], "freshness": report["observability"]["freshness"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": seed, "native_schema": "stat_arb " + SCHEMA,
                         "result_hash": lib.canon.hash_value(result), "temporal_splits": splits,
                         "scenario_manifest_hash": proj["scenario_manifest_hash"], "fixture_files": doc["fixture_files"],
                         "excluded_from_result": ["generated_at_utc", "report_id", "observability.correlation_id", "observability.started_at_utc", "observability.timings_ms"]},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    """Real native call: the stock `stat_arb health` CLI against the projected fixture (or its own fixture before projection)."""
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "venv missing (run the `build` op)")
    projected = (lib.run_dir(NAME) / "fixture" / "manifest.json").exists()
    fixture = lib.run_dir(NAME) / "fixture" if projected else _src() / "fixtures" / "synthetic_v1"
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture"})
    cp = lib.run([_py(), "-m", "stat_arb", "health", "--fixture-dir", fixture], cwd=lib.run_dir(NAME), env=env, timeout=120, check=False)
    try:
        body = json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "stat_arb health printed no JSON (rc=%d)" % cp.returncode, {"stderr": cp.stderr.decode("utf-8", "replace")[-1500:]})
    d = body.get("details", {})
    if d.get("schema_version") != SCHEMA:
        raise AdapterError("CONTRACT_MISMATCH", "native schema_version %r" % d.get("schema_version"))
    return {"status": "ok" if cp.returncode == 0 and body.get("status") == "healthy" else "degraded",
            "native": {"status": body.get("status"), "version": d.get("version"), "schema_version": d.get("schema_version"),
                       "fixture_ready": d.get("fixture_ready"), "date_range": d.get("date_range"), "projected": projected}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["pairs"], "writes": [], "borrow_policies": ["strict_block", "flag_hypothetical"], "universe_symbols": len(proj["instrument_id_by_symbol"]),
            "native": {"library": "stat_arb.services.robustness.run_walk_forward_pipeline", "schema_version": SCHEMA,
                       "unused": ["report --duckdb-path ledger", "generate-fixtures", "ReadOnlyBrokerStub"]}}


def selftest(_req: dict) -> dict:
    r = pairs({"symbols": ["SYN010", "SYN018", "SYN026", "SYN042"], "borrow_policy": "strict_block"})
    return {"folds": len(r["result"]["folds"]), "first_test_from": r["result"]["folds"][0]["test"]["from"], "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "pairs": pairs, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.statistical-arbitrage-engine/v1")

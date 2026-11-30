"""Driver for statistical-arbitrage-engine. Runs inside the isolated venv (never in the adapter process).

    driver.py project <spec.json>   write the native fixture directory (3 parquet files + manifest.json)
    driver.py run     <job.json>    call the library walk-forward pipeline and write result.json

Both print one JSON line on stdout: {"ok": true, ...} or {"ok": false, "error": {code, message, details}}.
The fixture uses the component's all-string parquet schema (dates, decimals and timestamps are String columns).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def project(spec: dict) -> dict:
    import polars as pl

    out = Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    sv = spec["schema_version"]
    S, I, B = pl.Utf8, pl.Int64, pl.Boolean
    inst_schema = {"schema_version": S, "instrument_id": S, "isin": S, "exchange": S, "segment": S, "trading_symbol": S, "sector": S,
                   "tick_size_inr": S, "lot_size": I, "listing_date": S, "delisting_date": S, "effective_date": S, "source": S,
                   "observation_time_utc": S, "ingestion_time_utc": S}
    bar_schema = {"schema_version": S, "instrument_id": S, "trade_date": S, "open_inr": S, "high_inr": S, "low_inr": S, "close_inr": S,
                  "adj_close_inr": S, "volume": I, "turnover_inr": S, "is_suspended": B, "source": S, "observation_time_utc": S,
                  "ingestion_time_utc": S, "session_label_ist": S}
    borrow_schema = {"schema_version": S, "instrument_id": S, "effective_date": S, "slbm_eligible": B, "borrow_available": B,
                     "borrow_fee_bps_annual": S, "max_short_qty": I, "recall_risk": S, "source": S, "observation_time_utc": S,
                     "ingestion_time_utc": S}
    files = {}
    for name, rows, schema in (("instruments.parquet", spec["instruments"], inst_schema), ("bars.parquet", spec["bars"], bar_schema),
                               ("borrow.parquet", spec["borrow"], borrow_schema)):
        frame = pl.DataFrame([{k: r.get(k) for k in schema} | {"schema_version": sv} for r in rows], schema=schema, orient="row")
        frame.write_parquet(out / name, compression="zstd", statistics=False)
        files[name] = {"rows": frame.height, "sha256": _sha(out / name)}
    manifest = {"schema_version": sv, "source": spec["source"], "mode": "fixture", "seed": None, "date_range": spec["date_range"], "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return {"files": files, "manifest_sha256": _sha(out / "manifest.json")}


def _subset(job: dict) -> Path:
    """Job fixture directory: the projected fixture, optionally restricted to the requested instruments."""
    import polars as pl

    src, ids = Path(job["fixture_dir"]), job.get("instrument_ids")
    if not ids:
        return src
    dst = Path(job["job_dir"]) / "fixture"
    dst.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("instruments.parquet", "bars.parquet", "borrow.parquet"):
        frame = pl.read_parquet(src / name).filter(pl.col("instrument_id").is_in(ids))
        frame.write_parquet(dst / name, compression="zstd", statistics=False)
        files[name] = {"rows": frame.height, "sha256": _sha(dst / name)}
    manifest = json.loads((src / "manifest.json").read_text())
    manifest["files"] = files
    (dst / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return dst


def run(job: dict) -> dict:
    from decimal import Decimal

    from stat_arb import SCHEMA_VERSION
    from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
    from stat_arb.config import (BacktestConfig, BorrowPolicy, CointegrationConfig, ExecutionMode, RunConfig, TradingCostConfig,
                                 UniverseFilterConfig, WalkForwardConfig)
    from stat_arb.services.robustness import collect_all_trades, run_walk_forward_pipeline

    fixture = _subset(job)
    wf, costs = job["walk_forward"], job["costs"]
    cfg = RunConfig(
        mode=ExecutionMode.FIXTURE, seed=job["seed"],
        universe=UniverseFilterConfig(), cointegration=CointegrationConfig(),
        costs=TradingCostConfig(**{k: (v if k == "effective_date" else Decimal(v)) for k, v in costs.items()}),
        backtest=BacktestConfig(borrow_policy=BorrowPolicy(job["borrow_policy"])),
        walk_forward=WalkForwardConfig(train_window_days=wf["train"], test_window_days=wf["test"], step_days=wf["step"], purge_days=wf["purge"]),
    )
    adapter = DuckDBFixtureAdapter(fixture)
    try:
        result = run_walk_forward_pipeline(adapter, adapter, adapter, cfg)
    finally:
        adapter.close()
    fits = {str(i): [f.to_dict() for f in fs if f.selected] for i, fs in sorted(result.fits_by_fold.items())}
    doc = {"schema_version": SCHEMA_VERSION, "report": result.report.to_dict(), "trades": [t.to_dict() for t in collect_all_trades(result)],
           "selected_fits_by_fold": fits,
           "fixture_files": json.loads((fixture / "manifest.json").read_text())["files"]}
    out = Path(job["job_dir"]) / "result.json"
    out.write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")
    return {"result": str(out)}


def main() -> int:
    cmd, path = sys.argv[1], Path(sys.argv[2])
    payload = json.loads(path.read_text())
    try:
        out = {"project": project, "run": run}[cmd](payload)
        print(json.dumps({"ok": True, **out}, sort_keys=True))
        return 0
    except Exception as exc:  # the component's typed error is preserved; anything else is reported as a crash
        to_dict = getattr(exc, "to_dict", None)
        if callable(to_dict):
            print(json.dumps({"ok": False, "error": to_dict()}, sort_keys=True, default=str))
            return 1
        import traceback
        print(json.dumps({"ok": False, "error": {"code": "DRIVER_CRASH", "message": "%s: %s" % (type(exc).__name__, exc),
                                                 "details": {"trace": traceback.format_exc()[-2000:]}}}, sort_keys=True))
        return 3


if __name__ == "__main__":
    sys.exit(main())

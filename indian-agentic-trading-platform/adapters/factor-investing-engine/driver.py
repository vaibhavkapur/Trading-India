"""Driver for factor-investing-engine. Runs inside the isolated venv (never in the adapter process).

    driver.py project <spec.json>   build the five native tables from the scenario CSVs and write them with the
                                    component's own dataset writer (factor_engine.adapters.fixture_generator.write_dataset)
    driver.py run     <job.json>    write the job config (component baseline.toml + overrides), run the stock
                                    `python -m factor_engine report` CLI as a subprocess, then read its parquet outputs

Prints one JSON line on stdout. Native floats are emitted as JSON numbers here; the adapter reads them as strings.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path


def _rows(path: Path) -> list:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def project(spec: dict) -> dict:
    import polars as pl

    from factor_engine.adapters.fixture_generator import write_dataset
    from factor_engine.domain.schemas import TABLE_SCHEMAS

    sc = Path(spec["scenario_dir"])
    out = Path(spec["out_dir"])
    adjust = spec["price_adjustments"]            # symbol -> {ex_date, numerator, denominator} applied before the ex-date
    bars = _rows(sc / "generated" / "bars.csv")
    first_bar: dict = {}
    prices = {"instrument_id": [], "trade_date": [], "close_paise": [], "volume": [], "traded_value_paise": []}
    for r in bars:
        sym, day = r["symbol"], r["session"]
        first_bar.setdefault(sym, day)
        close, volume = int(r["close_paise"]), int(r["volume_shares"])
        value = close * volume
        a = adjust.get(sym)
        if a and day < a["ex_date"]:              # back-adjust onto the post-action share basis, half-up to a whole paisa
            close = (2 * close * a["numerator"] + a["denominator"]) // (2 * a["denominator"])
            volume = volume * a["denominator"] // a["numerator"]
        prices["instrument_id"].append(sym)
        prices["trade_date"].append(date.fromisoformat(day))
        prices["close_paise"].append(close)
        prices["volume"].append(volume)
        prices["traded_value_paise"].append(value)
    universe = _rows(sc / "generated" / "universe.csv")
    instruments = [{"instrument_id": u["symbol"], "exchange": u["exchange"], "symbol": u["symbol"], "isin": u["isin"], "series": u["series"],
                    "sector": u["sector"], "listing_date": date.fromisoformat(first_bar[u["symbol"]]), "tick_size_paise": 1, "lot_size": 1,
                    "currency": "INR"} for u in universe]
    sessions = sorted({r["session"] for r in bars})
    exchange = spec["exchange"]
    fundamentals = []
    for r in _rows(sc / "generated" / "fundamentals.csv"):
        published = datetime.strptime(r["published_at"], "%Y-%m-%dT%H:%M:%SZ")      # naive UTC, as the native schema wants
        fundamentals.append({"instrument_id": r["symbol"], "fiscal_period_end": date.fromisoformat(r["period_end"]), "period_type": "Q",
                             "revision": int(r["revision"]), "published_at_utc": published, "ingested_at_utc": published,
                             "net_profit_paise": int(r["net_profit_paise"]), "book_equity_paise": int(r["book_value_paise"]),
                             "total_debt_paise": None, "shares_outstanding": int(r["shares_outstanding"]), "currency": "INR",
                             "unit": "paise", "source": "scenario:generated/fundamentals.csv"})
    index = _rows(sc / "generated" / "index.csv")
    tables = {
        "instruments": pl.DataFrame(instruments, schema=TABLE_SCHEMAS["instruments"], orient="row"),
        "sessions": pl.DataFrame({"exchange": [exchange] * len(sessions), "trade_date": [date.fromisoformat(s) for s in sessions]},
                                 schema=TABLE_SCHEMAS["sessions"]),
        "prices": pl.DataFrame(prices, schema=TABLE_SCHEMAS["prices"]),
        "fundamentals": pl.DataFrame(fundamentals, schema=TABLE_SCHEMAS["fundamentals"], orient="row"),
        "benchmarks": pl.DataFrame({"benchmark_id": [spec["benchmark_id"]] * len(index),
                                    "trade_date": [date.fromisoformat(r["session"]) for r in index],
                                    "level": [int(r["index_close_paise"]) / 100 for r in index]}, schema=TABLE_SCHEMAS["benchmarks"]),
    }
    manifest = write_dataset(out, tables, special_cases=spec["special_cases"], seed=None)
    # Replace the writer's default cost schedule with the one projected from policy.json and re-pin its hash.
    cost_file = out / manifest["cost_schedule"]["file"]
    cost_file.write_text(json.dumps(spec["cost_schedule"], indent=2, sort_keys=True) + "\n")
    manifest["cost_schedule"]["file_sha256"] = hashlib.sha256(cost_file.read_bytes()).hexdigest()
    manifest["benchmarks"] = {spec["benchmark_id"]: "Scenario synthetic index (generated/index.csv). Not affiliated with any licensed index."}
    manifest["data_rights"] = "Projected from the synthetic flagship scenario %s. Contains no exchange, broker or vendor data." % spec["scenario_id"]
    manifest["generator"]["python"] = manifest["generator"]["numpy"] = manifest["generator"]["polars"] = "n/a (projected, not generated)"
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    # A config the stock `health` command can load against this dataset: the component baseline with the benchmark renamed.
    config = _load_baseline(Path(spec["component_src"]))
    config["data"]["benchmark_id"] = spec["benchmark_id"]
    Path(spec["health_config"]).write_text(_toml(config))
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir()) if p.is_file()}
    month_ends = [sessions[i] for i in range(len(sessions) - 1) if sessions[i + 1][:7] != sessions[i][:7]]
    return {"dataset_id": manifest["dataset_id"], "files": files, "tables": {k: v["rows"] for k, v in manifest["tables"].items()},
            "content_sha256": {k: v["content_sha256"] for k, v in manifest["tables"].items()},
            "first_session": sessions[0], "last_session": sessions[-1], "month_end_sessions": month_ends}


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError("unsupported TOML value %r" % (v,))


def _toml(doc: dict) -> str:
    out = ["%s = %s" % (k, _toml_value(v)) for k, v in doc.items() if not isinstance(v, dict)]

    def table(prefix: str, body: dict) -> None:
        out.append("\n[%s]" % prefix)
        out.extend("%s = %s" % (k, _toml_value(v)) for k, v in body.items() if not isinstance(v, dict))
        for k, v in body.items():
            if isinstance(v, dict):
                table(prefix + "." + k, v)
    for k, v in doc.items():
        if isinstance(v, dict):
            table(k, v)
    return "\n".join(out) + "\n"


def _load_baseline(component_src: Path) -> dict:
    try:
        import tomllib as toml
    except ImportError:
        import tomli as toml
    config = toml.loads((component_src / "config" / "baseline.toml").read_text())
    config.pop("sensitivity", None)               # sensitivity variants are the component's demo set; jobs run the baseline only
    return config


def _clean(v):
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def _records(frame) -> list:
    return [{k: _clean(v) for k, v in row.items()} for row in frame.iter_rows(named=True)]


def run(job: dict) -> dict:
    job_dir = Path(job["job_dir"])
    out_dir = job_dir / "out"
    config = _load_baseline(Path(job["component_src"]))
    for dotted, value in job["overrides"].items():
        section, key = dotted.split(".")
        config[section][key] = value
    (job_dir / "config.toml").write_text(_toml(config))
    cmd = [sys.executable, "-m", "factor_engine", "report", "--config", str(job_dir / "config.toml"), "--fixtures-dir", job["dataset_dir"],
           "--output-dir", str(out_dir), "--deadline-seconds", str(job["deadline_seconds"])]
    cp = subprocess.run(cmd, capture_output=True, env=dict(os.environ), cwd=str(job_dir))
    native = {"rc": cp.returncode, "summary": None, "error": None}
    try:
        native["summary"] = json.loads(cp.stdout.decode()) if cp.stdout.strip() else None
    except ValueError:
        native["summary"] = None
    if cp.returncode not in (0, 2) or native["summary"] is None:
        text = cp.stderr.decode("utf-8", "replace")
        start = text.rfind('{\n  "error"')
        try:
            native["error"] = json.loads(text[start:])["error"] if start >= 0 else None
        except ValueError:
            native["error"] = None
        native["stderr_tail"] = text[-1500:] if native["error"] is None else None
        return {"native": native}

    import polars as pl

    day = date.fromisoformat(job["signal_date"])
    report = json.loads((out_dir / "report.json").read_text())
    metadata = json.loads((out_dir / "run_metadata.json").read_text())
    read = lambda name: pl.read_parquet(out_dir / name)  # noqa: E731
    rankings = read("rankings.parquet").filter(pl.col("signal_date") == day).sort(["rank", "instrument_id"], nulls_last=True)
    weights = read("weights.parquet").filter(pl.col("signal_date") == day).sort("instrument_id")
    trades = read("trades.parquet").filter(pl.col("signal_date") == day).sort("instrument_id")
    obs = read("factor_observations.parquet").filter(pl.col("as_of_utc").dt.date() == day).sort(["instrument_id", "factor_id"])
    nav = read("nav.parquet").sort("trade_date")
    all_weights = read("weights.parquet")
    execution = weights["execution_date"][0] if weights.height else None
    nav_rows = _records(nav.filter(pl.col("trade_date").is_in([d for d in (day, execution) if d is not None])))
    extract = {
        "signal_dates": sorted({d.isoformat() for d in all_weights["signal_date"].to_list()}),
        "rankings": _records(rankings), "weights": _records(weights), "trades": _records(trades), "factor_observations": _records(obs),
        "nav": {"first": _records(nav.head(1))[0], "last": _records(nav.tail(1))[0], "at_signal_and_execution": nav_rows, "rows": nav.height},
        "report": {k: report[k] for k in ("schema_version", "contract_schema_version", "engine_version", "report_id", "config_sha256", "summary",
                                          "performance", "costs_and_turnover", "scenario_checks", "failure_scenarios", "disclaimer",
                                          "trading_mode", "config", "data_quality")},
        "m3": report["milestones"]["M3_constrained_portfolio_turnover_control"],
        "walk_forward": report["walk_forward"],
        "pit": report["milestones"]["M1_factor_formulas_lags_eligibility"]["fundamentals_withheld_by_point_in_time_rule"],
        "dataset": {k: report["dataset"][k] for k in ("dataset_id", "synthetic")},
        "run_metadata": metadata,
        "report_sha256_recomputed": hashlib.sha256((out_dir / "report.json").read_bytes()).hexdigest(),
    }
    (job_dir / "extract.json").write_text(json.dumps(extract, sort_keys=True, default=str))
    return {"native": native, "extract": str(job_dir / "extract.json")}


def main() -> int:
    cmd, path = sys.argv[1], Path(sys.argv[2])
    payload = json.loads(path.read_text())
    try:
        out = {"project": project, "run": run}[cmd](payload)
        print(json.dumps({"ok": True, **out}, sort_keys=True, default=str))
        return 0
    except Exception as exc:
        to_dict = getattr(exc, "to_dict", None)
        if callable(to_dict):
            print(json.dumps({"ok": False, "error": to_dict()}, sort_keys=True, default=str))
            return 1
        import traceback
        print(json.dumps({"ok": False, "error": {"code": "DRIVER_CRASH", "message": "%s: %s" % (type(exc).__name__, exc),
                                                 "details": {"trace": traceback.format_exc()[-2500:]}}}, sort_keys=True))
        return 3


if __name__ == "__main__":
    sys.exit(main())

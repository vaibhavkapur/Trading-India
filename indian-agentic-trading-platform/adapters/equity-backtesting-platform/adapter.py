#!/usr/bin/env python3
"""Adapter: equity-backtesting-platform (#14) — point-in-time daily-bar backtests over the scenario's equity history.

Simulation only. The dataset is projected from the shared scenario (bars, calendar, corporate actions, one broker's
fixture fee schedule); each call assembles the requested universe into a fresh native dataset directory and runs the
stock CLI. No result here is an order or a recommendation.
"""
from __future__ import annotations

import csv
import datetime
import decimal
import json
import pathlib
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "equity-backtesting-platform"
NATIVE_SCHEMA = "1.0.0"
NATIVE = ["equity_backtest schema_version 1.0.0 (run manifest, metrics, report, dataset files)", "equity_backtest engine 0.1.0 fill_model_version 1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "SCHEMA_VERSION_MISMATCH": "CONTRACT_MISMATCH", "CONFIG_INVALID": "INVALID_INPUT",
                "MISSING_CAPABILITY": "UNSUPPORTED", "STALE_INPUT": "STALE", "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE",
                "LOOKAHEAD_VIOLATION": "NATIVE_ERROR", "RECONCILIATION_FAILED": "NATIVE_ERROR", "VERIFICATION_FAILED": "NATIVE_ERROR",
                "INTERNAL": "NATIVE_ERROR"}
STRATEGIES = ("equal_weight_hold", "momentum_rotation")
BAR_HEADER = "instrument_id,session_date,revision,open,high,low,close,volume,as_of,available_at,ingested_at,source,schema_version"
# scenario fee component -> native rate component (the native schedule has exactly these five plus GST)
FEE_COMPONENTS = {"brokerage": "brokerage", "stt": "stt", "exchange_txn": "exchange_txn", "sebi_fee": "sebi", "stamp_duty": "stamp_duty"}
DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
WALL_CLOCK_FIELDS = ["runtime.json (timings, environment, written_at, correlation_id)", "status/run.json (started_at, finished_at, correlation_id)",
                     "run stdout: run_dir, report (paths)"]
LIMITATIONS = [
    "Simulated backtest on synthetic scenario history: daily bars, market orders filled at the next session's open, one long-only portfolio. "
    "It is not a forecast, not advice and never an order.",
    "A single path over one window with the strategy's default parameters: no out-of-sample split, no walk-forward, no parameter search; "
    "past simulated performance says nothing about the future.",
    "Charges use one broker's fixture fee schedule from the scenario policy, applied to the whole history; those rates are invented examples, "
    "not statutory or broker rates, and the flat depository charge and per-component rounding of the scenario schedule are not representable natively.",
    "No slippage model and no volume participation cap are configured (component defaults), so the seed does not change the result; "
    "the reported slippage is only the component's rounding of each fill price to the listing's tick against the order.",
    "Bars are treated as available at the session close; the scenario carries no publication lag or restatement.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _master() -> pathlib.Path:
    return lib.run_dir(NAME) / "dataset"


def _env() -> dict:
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "EBP_LOG_LEVEL": "ERROR", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
                         "POLARS_SKIP_CPU_CHECK": "1"})
    env["TRADING_MODE"] = "fixture"   # the component refuses every other mode
    return env


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src(), extra_ignore=("data", "runs", ".pytest_tmp", ".venv-agent"))
    reqs = []
    for line in (src / "requirements.lock").read_text("utf-8").splitlines():
        line = line.strip()
        if line.startswith("# Development"):
            break
        if line and not line.startswith("#"):
            reqs.append(line)
    py = lib.make_venv(NAME, (3, 9), reqs, ["--only-binary=:all:"])
    cp = lib.run([py, "-m", "equity_backtest", "--version"], env=_env(), timeout=120)
    return {"python": str(py), "requirements": reqs, "version": cp.stdout.decode().strip()}


def _cli(args: list, what: str, cwd: pathlib.Path, timeout: float = 300) -> dict:
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "component environment missing (run the `build` op)")
    cp = lib.run([_py(), "-m", "equity_backtest", "--log-level", "ERROR", *args], env=_env(), cwd=cwd, timeout=timeout, check=False)
    if cp.returncode != 0:
        err = {}
        for line in reversed(cp.stderr.decode("utf-8", "replace").splitlines()):
            try:
                cand = json.loads(line)
            except ValueError:
                continue
            if isinstance(cand, dict) and isinstance(cand.get("error"), dict):
                err = cand["error"]
                break
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), "%s: %s" % (what, err.get("message") or "native command failed"),
                           {"native_code": err.get("code"), "exit_status": cp.returncode,
                            "details": json.loads(json.dumps(err.get("details"), default=str), parse_float=str) if err else None,
                            "stderr": None if err else cp.stderr.decode("utf-8", "replace")[-800:]})
    try:
        return json.loads(cp.stdout.decode("utf-8"), parse_float=str)
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "%s printed non-JSON output" % what, {"stdout": cp.stdout.decode("utf-8", "replace")[:400]})


# ----------------------------------------------------------------------------- projection

def _bps(ppm: int) -> str:
    return format((decimal.Decimal(ppm) / 100).normalize(), "f")


def _native_schedule(s: dict, effective_from: str) -> tuple:
    """Scenario fee schedule (rates in ppm of traded value, paise caps) -> native fee schedule. Returns (native, mapping notes)."""
    comps = {c["name"]: c for c in s["components"]}
    native, notes, dropped = {}, {}, []
    for scen, nat in FEE_COMPONENTS.items():
        c = comps.get(scen)
        if c is None or "rate_ppm" not in c:
            raise AdapterError("CONTRACT_MISMATCH", "scenario fee schedule %s has no proportional component %r" % (s["schedule_id"], scen))
        native[nat] = {"rate_bps": _bps(c["rate_ppm"]), "sides": list(c["sides"]),
                       "cap": None if c.get("cap_paise") is None else lib.paise_to_inr(c["cap_paise"])}
        notes[nat] = {"scenario_component": scen, "rate_ppm": c["rate_ppm"], "rate_bps": native[nat]["rate_bps"], "scenario_rounding": c["rounding"],
                      "native_rounding": "half_up to 0.01 INR", "rounding_differs": c["rounding"] != "half_up_paise"}
    gst = comps.get("gst") or {}
    base = []
    for b in gst.get("base") or []:
        if b in FEE_COMPONENTS:
            base.append(FEE_COMPONENTS[b])
        else:
            dropped.append("gst base component %s" % b)
    for name, c in comps.items():
        if name not in FEE_COMPONENTS and name != "gst":
            dropped.append("%s (%s)" % (name, "flat %d paise on %s" % (c["flat_paise"], "/".join(c["sides"])) if "flat_paise" in c else "unsupported"))
    out = {"schema_version": NATIVE_SCHEMA, "schedule_id": s["schedule_id"], "broker": s["broker"], "exchange": s["exchange"], "segment": "EQ",
           "product": s["product"], "effective_from": effective_from, "effective_to": s.get("effective_to"),
           "source": "flagship scenario policy.json fees (fixture, invented rates); scenario effective_from %s applied from %s by assumption"
                     % (s["effective_from"], effective_from),
           "verified": False, "rounding": {"quantum": "0.01", "mode": "half_up"}, "components": native,
           "gst": {"rate_pct": format((decimal.Decimal(gst.get("rate_ppm", 0)) / 10000).normalize(), "f"), "base": base}}
    return out, {"components": notes, "gst_rate_pct": out["gst"]["rate_pct"], "gst_base": base, "not_representable": sorted(dropped),
                 "scenario_effective_from": s["effective_from"], "applied_from": effective_from}


def _close_utc(session: str, cal: dict) -> str:
    h, m, s = (int(x) for x in cal["session_close_ist"].split(":"))
    t = datetime.datetime.strptime(session, "%Y-%m-%d").replace(hour=h, minute=m, second=s, tzinfo=datetime.timezone.utc) - datetime.timedelta(hours=5, minutes=30)
    return lib.format_utc(t)


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    ds = _master()
    if ds.exists():
        shutil.rmtree(ds)
    (ds / "bars").mkdir(parents=True)
    cal = sc.json("calendar.json")
    inst = sc.json("instruments.json")
    policy = sc.json("policy.json")
    ns = inst["namespace"]
    sessions = cal["sessions"]
    ticks = {}
    for snap in inst["snapshots"]:
        for l in snap["listings"]:
            ticks[l["listing_id"]] = (l["tick_paise"], l["lot_size"])
    # bars: one native-format file per symbol
    universe, files, first_bar, last_bar, counts = {}, {}, {}, {}, {}
    with open(sc.path("generated/universe.csv"), newline="") as fh:
        for row in csv.DictReader(fh):
            lid = "%s:%s:CASH:%s:%s" % (ns, row["exchange"], row["series"], row["symbol"])
            universe[row["symbol"]] = dict(row, listing_id=lid)
            files[row["symbol"]] = open(ds / "bars" / (row["symbol"] + ".csv"), "w", newline="")
    close_at = {s: _close_utc(s, cal) for s in sessions}
    try:
        with open(sc.path("generated/bars.csv"), newline="") as fh:
            for row in csv.DictReader(fh):
                sym = row["symbol"]
                u = universe.get(sym)
                if u is None or row["isin"] != u["isin"] or row["session"] not in close_at:
                    raise AdapterError("CONTRACT_MISMATCH", "bar for %s on %s does not match the scenario universe or calendar" % (sym, row["session"]))
                at = close_at[row["session"]]
                files[sym].write(",".join([u["listing_id"], row["session"], "0", lib.paise_to_inr(int(row["open_paise"])),
                                           lib.paise_to_inr(int(row["high_paise"])), lib.paise_to_inr(int(row["low_paise"])),
                                           lib.paise_to_inr(int(row["close_paise"])), row["volume_shares"], at, at, "", "flagship-scenario", NATIVE_SCHEMA]) + "\n")
                first_bar.setdefault(sym, row["session"])
                last_bar[sym] = row["session"]
                counts[sym] = counts.get(sym, 0) + 1
    finally:
        for f in files.values():
            f.close()
    data_last = max(last_bar.values())
    data_first = min(first_bar.values())
    instruments, actions, mapping = [], [], {}
    for sym, u in sorted(universe.items()):
        delisted = None
        if u["last_session"]:
            later = [s for s in sessions if s > u["last_session"]]
            if not later:
                raise AdapterError("CONTRACT_MISMATCH", "no session after the last session of %s" % sym)
            delisted = later[0]      # native delisted_on = first date the instrument no longer trades
        tick, lot = ticks.get(u["listing_id"], (None, None))
        instruments.append({"schema_version": NATIVE_SCHEMA, "instrument_id": u["listing_id"], "exchange": u["exchange"], "segment": "EQ", "symbol": sym,
                            "series": u["series"], "isin": u["isin"], "tick_size": lib.paise_to_inr(tick if tick is not None else 1),
                            "lot_size": lot if lot is not None else 1, "listed_from": first_bar[sym], "delisted_on": delisted, "source": "flagship-scenario"})
        mapping[sym] = {"listing_id": u["listing_id"], "isin": u["isin"], "sector": u["sector"], "first_bar": first_bar[sym], "last_bar": last_bar[sym],
                        "bars": counts[sym], "delisted_on": delisted, "tick_from_scenario": tick is not None}
    by_isin = {u["isin"]: u for u in universe.values()}
    for a in inst.get("corporate_actions") or []:
        u = by_isin.get(a["isin"])
        if u is None:
            raise AdapterError("CONTRACT_MISMATCH", "corporate action %s names an ISIN outside the universe" % a["action_id"])
        base = {"schema_version": NATIVE_SCHEMA, "action_id": a["action_id"], "instrument_id": u["listing_id"], "available_at": a["announced_at"],
                "ratio_num": None, "ratio_den": None, "cash_amount": None, "pay_date": None, "terminal_value": None, "reason": None,
                "source": "flagship-scenario"}
        if a["kind"] == "split":
            base.update(action_type="SPLIT", ex_date=a["ex_date"], ratio_num=a["ratio_new"], ratio_den=a["ratio_old"])
        elif a["kind"] == "bonus":
            base.update(action_type="BONUS", ex_date=a["ex_date"], ratio_num=a["ratio_new"], ratio_den=a["ratio_old"])
        elif a["kind"] == "cash_dividend":
            base.update(action_type="DIVIDEND", ex_date=a["ex_date"], cash_amount=lib.paise_to_inr(a["amount_paise_per_share"]))
        elif a["kind"] == "delisting":
            sym = u["symbol"]
            if a["last_session"] != u["last_session"]:
                raise AdapterError("CONTRACT_MISMATCH", "delisting %s disagrees with the universe last session" % a["action_id"])
            base.update(action_type="DELISTING", ex_date=mapping[sym]["delisted_on"], reason="scenario delisting; terminal value not stated in the scenario")
        else:
            raise AdapterError("CONTRACT_MISMATCH", "corporate action kind %r has no native action type" % a["kind"])
        actions.append(base)
    fee_files, fee_map = {}, {}
    for broker in sc.manifest["brokers"]:
        native, notes = [], {}
        for s in policy["fees"]["schedules"]:
            if s["broker"] == broker and s["segment"] == "CASH":
                n, m = _native_schedule(s, data_first)
                native.append(n)
                notes[s["schedule_id"]] = m
        if native:
            (ds / ("fee_schedules.%s.json" % broker)).write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "fee_schedules": native}, indent=1, sort_keys=True) + "\n")
            fee_files[broker] = "fee_schedules.%s.json" % broker
            fee_map[broker] = notes
    (ds / "calendar.json").write_text(json.dumps(
        {"schema_version": NATIVE_SCHEMA, "calendar_id": "IATP-" + sc.manifest["scenario_id"], "version": cal["revision"],
         "exchange": "NSE/BSE cash equity (flagship scenario, synthetic)", "source": "flagship scenario calendar.json", "timezone": cal["timezone"],
         "valid_from": sessions[0], "valid_to": sessions[-1], "open_time": cal["session_open_ist"][:5], "close_time": cal["session_close_ist"][:5],
         "holidays": [{"date": d, "name": "Synthetic scenario holiday"} for d in sorted(cal["synthetic_holidays"]) if sessions[0] <= d <= sessions[-1]],
         "special_sessions": []}, indent=1, sort_keys=True) + "\n")
    (ds / "instruments.all.json").write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "instruments": instruments}, indent=1, sort_keys=True) + "\n")
    (ds / "corporate_actions.all.json").write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "corporate_actions": actions}, indent=1, sort_keys=True) + "\n")
    (ds / "benchmark.json").write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "benchmark_id": "IATP-SCENARIO-INDEX", "name": "Scenario synthetic index",
                                                   "kind": "price_index", "source": "flagship scenario generated/index.csv"}, indent=1, sort_keys=True) + "\n")
    with open(sc.path("generated/index.csv"), newline="") as fh, open(ds / "benchmark.csv", "w") as out:
        out.write("session_date,level,as_of,available_at\n")
        for row in csv.DictReader(fh):
            out.write("%s,%s,%s,%s\n" % (row["session"], lib.paise_to_inr(int(row["index_close_paise"])), close_at[row["session"]], close_at[row["session"]]))
    default_broker = sc.manifest["brokers"][0]
    projection = {"scenario_manifest_hash": sc.manifest_hash, "symbols": mapping, "first_session": data_first, "last_session": data_last,
                  "calendar_last_session": sessions[-1], "fee_brokers": sorted(fee_files), "default_fee_broker": default_broker, "fee_schedule_mapping": fee_map,
                  "corporate_actions": [{"action_id": a["action_id"], "listing_id": a["instrument_id"], "action_type": a["action_type"], "ex_date": a["ex_date"]}
                                        for a in actions],
                  "input_files": {}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    # validate the whole universe with the real loader and record the component's own content hash
    tmp = _assemble(sorted(mapping), default_broker, projection)
    try:
        v = _cli(["validate", tmp / "ds"], "validate", tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    dsv, covv = v.get("dataset") or {}, v.get("coverage") or {}
    if v.get("valid") is not True or covv.get("missing_bars") != 0 or dsv.get("bars") != sum(counts.values()):
        raise AdapterError("NATIVE_ERROR", "the component did not accept the projected dataset in full", {"valid": v.get("valid"), "coverage": covv})
    projection["native_validation"] = {"content_hash": dsv.get("content_hash"), "bars": dsv.get("bars"), "instruments": dsv.get("instruments"),
                                       "corporate_actions": dsv.get("corporate_actions"), "fee_schedules": dsv.get("fee_schedules"),
                                       "delisted_instruments": dsv.get("delisted_instruments"), "first_session": dsv.get("first_session"),
                                       "last_session": dsv.get("last_session")}
    projection["input_files"] = {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(ds.rglob("*")) if p.is_file()}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _assemble(symbols: list, broker: str, proj: dict) -> pathlib.Path:
    """Native dataset directory for one universe: instruments, bars and actions of the chosen symbols, one broker's fee schedules."""
    rd = lib.run_dir(NAME)
    ds = _master()
    (rd / "work").mkdir(exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="run-", dir=str(rd / "work")))
    out = tmp / "ds"
    out.mkdir()
    ids = {proj["symbols"][s]["listing_id"] for s in symbols}
    instruments = [i for i in json.loads((ds / "instruments.all.json").read_text())["instruments"] if i["instrument_id"] in ids]
    actions = [a for a in json.loads((ds / "corporate_actions.all.json").read_text())["corporate_actions"] if a["instrument_id"] in ids]
    (out / "instruments.json").write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "instruments": instruments}, indent=1, sort_keys=True) + "\n")
    (out / "corporate_actions.json").write_text(json.dumps({"schema_version": NATIVE_SCHEMA, "corporate_actions": actions}, indent=1, sort_keys=True) + "\n")
    with open(out / "bars.csv", "w") as fh:
        fh.write(BAR_HEADER + "\n")
        for s in symbols:
            with open(ds / "bars" / (s + ".csv")) as src:
                shutil.copyfileobj(src, fh)
    for name, target in (("calendar.json", "calendar.json"), ("benchmark.json", "benchmark.json"), ("benchmark.csv", "benchmark.csv"),
                         ("fee_schedules.%s.json" % broker, "fee_schedules.json")):
        shutil.copyfile(ds / name, out / target)
    (out / "manifest.json").write_text(json.dumps(
        {"schema_version": NATIVE_SCHEMA, "dataset_id": "iatp-%s-%d-symbols-%s" % (lib.scenario_id(), len(symbols), broker), "source": "flagship-scenario",
         "metadata": {"scenario_manifest_hash": proj["scenario_manifest_hash"], "fee_broker": broker},
         "files": ["bars.csv", "benchmark.csv", "benchmark.json", "calendar.json", "corporate_actions.json", "fee_schedules.json", "instruments.json"]},
        indent=1, sort_keys=True) + "\n")
    return tmp


# ----------------------------------------------------------------------------- backtest

def _micro(e4) -> str:
    """Native integer of 0.0001 INR -> platform micro_inr string."""
    if e4 is None:
        return None
    if isinstance(e4, bool) or not isinstance(e4, int):
        raise AdapterError("CONTRACT_MISMATCH", "native *_e4 value is not an integer: %r" % (e4,))
    return "%s%d.%04d" % ("-" if e4 < 0 else "", abs(e4) // 10000, abs(e4) % 10000)


def _bad(msg: str, native=None) -> AdapterError:
    return AdapterError("INVALID_INPUT", msg, native)


def _date(req: dict, key: str) -> str:
    v = req.get(key)
    try:
        datetime.datetime.strptime(v if isinstance(v, str) and DATE.match(v) else "", "%Y-%m-%d")
    except ValueError:
        raise _bad("%s must be a market date YYYY-MM-DD, got %r" % (key, v))
    return v


def backtest(req: dict) -> dict:
    extra = sorted(set(req) - {"strategy_id", "symbols", "start", "end", "seed", "initial_cash_paise", "fee_broker"})
    if extra:
        raise _bad("unsupported request field(s): %s" % ", ".join(extra))
    strategy = req.get("strategy_id")
    if not isinstance(strategy, str) or not strategy:
        raise _bad("strategy_id is required")
    if strategy not in STRATEGIES:
        raise AdapterError("UNSUPPORTED", "unknown strategy_id %r; the component registers only: %s" % (strategy, ", ".join(STRATEGIES)),
                           {"registered": list(STRATEGIES)})
    start, end = _date(req, "start"), _date(req, "end")
    cash = req.get("initial_cash_paise")
    if isinstance(cash, bool) or not isinstance(cash, int) or cash <= 0:
        raise _bad("initial_cash_paise must be a positive integer")
    proj = _projection()
    seed = req.get("seed", lib.Scenario().manifest["seed"])
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise _bad("seed must be a non-negative integer")
    broker = req.get("fee_broker", proj["default_fee_broker"])
    if broker not in proj["fee_brokers"]:
        raise _bad("fee_broker must be one of %s" % ", ".join(proj["fee_brokers"]))
    symbols = req.get("symbols")
    if symbols is None:
        symbols = sorted(proj["symbols"])
    if not isinstance(symbols, list) or not symbols or not all(isinstance(s, str) for s in symbols) or len(set(symbols)) != len(symbols):
        raise _bad("symbols must be a non-empty list of distinct scenario symbols")
    unknown = [s for s in symbols if s not in proj["symbols"]]
    if unknown:
        raise AdapterError("NOT_FOUND", "symbol(s) not in the scenario equity history: %s" % ", ".join(unknown))
    symbols = sorted(symbols)
    if start > end:
        raise _bad("start is after end")
    # The component would keep stepping through calendar sessions that have no bars; the window is never extended past the data.
    if end > proj["last_session"]:
        raise _bad("end %s is after the last available session %s; the window is not extended or silently truncated" % (end, proj["last_session"]),
                   {"last_available_session": proj["last_session"], "requested_end": end})
    if start < proj["first_session"]:
        raise _bad("start %s is before the first available session %s" % (start, proj["first_session"]),
                   {"first_available_session": proj["first_session"], "requested_start": start})
    rd = lib.run_dir(NAME)
    for rel, sha in proj["input_files"].items():
        if rel.endswith(".json") and lib.file_sha256(rd / rel) != sha:
            raise AdapterError("CONFLICT", "projected input %s changed since `project`; re-run project" % rel)
    tmp = _assemble(symbols, broker, proj)
    try:
        config = {"dataset": str(tmp / "ds"),
                  "backtest": {"schema_version": NATIVE_SCHEMA, "mode": "fixture", "start_date": start, "end_date": end,
                               "initial_cash": lib.paise_to_inr(cash), "seed": seed, "strategy": {"name": strategy, "params": {}},
                               "costs": {"model": "fee_schedule", "product": "DELIVERY"}, "delisting": {"unknown_terminal_value": "freeze"}}}
        (tmp / "run.json").write_text(json.dumps(config, indent=1, sort_keys=True) + "\n")
        out = _cli(["run", "--config", tmp / "run.json", "--out", tmp / "runs"], "run", tmp)
        run_dir = pathlib.Path(out["run_dir"])
        manifest = json.loads((run_dir / "manifest.json").read_text("utf-8"), parse_float=str)
        metrics_doc = json.loads((run_dir / "metrics.json").read_text("utf-8"), parse_float=str)
        report = json.loads((run_dir / "report.json").read_text("utf-8"), parse_float=str)
        cp = lib.run([_py(), pathlib.Path(__file__).resolve().parent / "ebp_tables.py", run_dir], env=_env(), cwd=tmp, timeout=120)
        tables = json.loads(cp.stdout.decode("utf-8"), parse_float=str)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if manifest.get("schema_version") != NATIVE_SCHEMA or metrics_doc.get("schema_version") != NATIVE_SCHEMA or manifest.get("mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native run schema/mode: %r / %r" % (manifest.get("schema_version"), manifest.get("mode")))
    if manifest.get("result_hash") != out.get("result_hash") or manifest.get("run_id") != out.get("run_id"):
        raise AdapterError("CONTRACT_MISMATCH", "native run manifest and run summary disagree")
    known = {m["listing_id"]: s for s, m in proj["symbols"].items() if s in symbols}

    def lid(native_id):
        if native_id not in known:
            raise AdapterError("CONTRACT_MISMATCH", "native instrument id %r is outside the requested universe" % native_id)
        return native_id

    m = metrics_doc["metrics"]
    rec = metrics_doc.get("reconciliation") or {}
    if rec.get("reconciled") is not True:
        raise AdapterError("NATIVE_ERROR", "native run did not reconcile its ledger", rec)
    if not tables["equity"] or len(tables["equity"]) != m["sessions"] or tables["equity"][0]["session_date"] < start \
            or tables["equity"][-1]["session_date"] > end:
        raise AdapterError("CONTRACT_MISMATCH", "native equity curve does not lie inside the requested window")
    fills = [{"fill_id": f["fill_id"], "order_id": f["order_id"], "listing_id": lid(f["instrument_id"]), "symbol": known[f["instrument_id"]],
              "side": f["side"], "quantity": f["qty"], "price_micro_inr": _micro(f["price_e4"]), "notional_micro_inr": _micro(f["notional_e4"]),
              "slippage_micro_inr": _micro(f["slippage_e4"]), "session_date": f["session_date"], "fill_policy": f["fill_policy"],
              "fee_schedule_id": f["fee_schedule_id"],
              "charges_micro_inr": {k: _micro(f["charge_%s_e4" % k]) for k in ("brokerage", "stt", "exchange_txn", "sebi", "stamp_duty", "gst")},
              "charge_total_micro_inr": _micro(f["charge_total_e4"])} for f in tables["fills"]]
    equity = [{"session_date": e["session_date"], "equity_micro_inr": _micro(e["equity_e4"]), "cash_micro_inr": _micro(e["cash_e4"]),
               "positions_value_micro_inr": _micro(e["positions_value_e4"]), "frozen_value_micro_inr": _micro(e["frozen_value_e4"]),
               "receivable_micro_inr": _micro(e["receivable_e4"]), "stale_marks": e["stale_marks"]} for e in tables["equity"]]
    actions = [{"action_id": a["action_id"], "listing_id": lid(a["instrument_id"]), "action_type": a["action_type"], "session_date": a["session_date"],
                "quantity_before": a["qty_before"], "quantity_after": a["qty_after"], "ratio": a["ratio"], "pay_date": a["pay_date"],
                "cash_micro_inr": _micro(a["cash_e4"])} for a in tables["corporate_actions"]]
    delistings = [{"action_id": d["action_id"], "listing_id": lid(d["instrument_id"]), "session_date": d["session_date"], "quantity": d["qty"],
                   "terminal_value_micro_inr": _micro(d["terminal_value_e4"]), "last_mark_micro_inr": _micro(d["last_mark_e4"]),
                   "carried_value_micro_inr": _micro(d["carried_value_e4"]), "resolution": d["resolution"], "proceeds_micro_inr": _micro(d["proceeds_e4"]),
                   "realized_pnl_micro_inr": _micro(d["realized_pnl_e4"]), "reason": d["reason"]} for d in tables["delistings"]]
    bench = metrics_doc.get("benchmark") or {}
    ds_meta = manifest["dataset"]
    result = {
        "strategy_id": strategy, "strategy_params": manifest["strategy"]["params"], "symbols": symbols, "listing_ids": sorted(known),
        "window": {"start": start, "end": end, "first_session": equity[0]["session_date"], "last_session": equity[-1]["session_date"],
                   "sessions": m["sessions"], "data_first_session": ds_meta["first_session"], "data_last_session": ds_meta["last_session"]},
        "initial_cash_paise": cash, "seed": manifest["seed"], "fee_broker": broker,
        "metrics": {"total_return": m["total_return"], "cagr": m.get("cagr"), "annualised_volatility": m.get("annualised_volatility"),
                    "sharpe": m.get("sharpe"), "sortino": m.get("sortino"), "best_session_return": m.get("best_session_return"),
                    "worst_session_return": m.get("worst_session_return"), "turnover": m.get("turnover"),
                    "returns_unit": "fraction (0.01 = 1 percent), decimal string as printed by the component",
                    "initial_cash_micro_inr": _micro(m["initial_cash_e4"]), "final_equity_micro_inr": _micro(m["final_equity_e4"]),
                    "final_equity_excluding_unresolved_micro_inr": _micro(m["final_equity_excluding_unresolved_e4"]),
                    "net_pnl_micro_inr": _micro(m["net_pnl_e4"]), "realized_pnl_micro_inr": _micro(m["realized_pnl_e4"]),
                    "unrealized_pnl_micro_inr": _micro(m["unrealized_pnl_e4"]), "dividends_micro_inr": _micro(m["dividends_e4"]),
                    "unresolved_delisted_value_micro_inr": _micro(m["unresolved_delisted_value_e4"])},
        "drawdown": {"max_drawdown": m["max_drawdown"], "peak": m.get("max_drawdown_peak"), "trough": m.get("max_drawdown_trough")},
        "costs": {"charges_micro_inr": _micro(m["charges_e4"]), "by_component_micro_inr": {k: _micro(v) for k, v in m["charges_by_component_e4"].items()},
                  "slippage_micro_inr": _micro(m["slippage_e4"]), "traded_value_micro_inr": _micro(m["traded_value_e4"]),
                  "model": manifest["cost_model"]["model"], "product": manifest["cost_model"]["product"],
                  "schedules_used": manifest["cost_model"]["schedules_used"], "schedules_verified": manifest["cost_model"]["schedules_verified"]},
        "trade_count": m["fills"], "orders": m["orders"], "orders_by_status": m["orders_by_status"], "signals": m["signals"],
        "rejected_signals": m["rejected_signals"], "fills": fills, "equity_curve": equity, "corporate_actions": actions, "delistings": delistings,
        "rejections": [{"listing_id": lid(r["instrument_id"]), "session_date": r["session_date"], "reason": r["reason"],
                        "data_age_sessions": r["data_age_sessions"]} for r in tables["rejections"]],
        "final_positions": {lid(k): v for k, v in (metrics_doc.get("final_positions") or {}).items()},
        "benchmark": {k: bench.get(k) for k in ("available", "benchmark_id", "basis", "strategy_return", "benchmark_return", "excess_return",
                                               "benchmark_max_drawdown", "beta", "correlation", "tracking_error", "information_ratio", "paired_returns",
                                               "reason")},
        "diagnostics": {k: v for k, v in (metrics_doc.get("diagnostics") or {}).items() if k != "data_coverage"},
        "data_coverage": {k: v for k, v in ((metrics_doc.get("diagnostics") or {}).get("data_coverage") or {}).items() if k != "gaps"},
        "caveats": [{"code": c.get("code"), "text": c.get("text")} for c in report.get("caveats") or []],
        "reconciliation": {"reconciled": rec.get("reconciled"), "pnl_identity_holds": rec.get("pnl_identity_holds"), "cash_micro_inr": _micro(rec.get("cash_e4")),
                           "charges_micro_inr": _micro(rec.get("charges_e4")), "fills": rec.get("fills"), "ledger_entries": rec.get("ledger_entries")},
        "simulated": True,
        "native": {"run_id": manifest["run_id"], "result_hash": manifest["result_hash"], "config_hash": manifest["config_hash"],
                   "dataset_id": ds_meta["dataset_id"], "dataset_content_hash": ds_meta["content_hash"], "calendar_version": ds_meta["calendar_version"],
                   "engine_version": manifest["engine_version"], "fill_model_version": manifest["fill_model_version"],
                   "strategy_class": manifest["strategy"]["class"], "strategy_source_sha256": manifest["strategy"]["source_sha256"],
                   "table_rows": manifest["table_rows"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": ds_meta["content_hash"], "seed": manifest["seed"], "native_schema": NATIVE_SCHEMA,
                         "result_hash": canon.hash_value(result), "native_run_id": manifest["run_id"], "native_result_hash": manifest["result_hash"],
                         "temporal_splits": [{"name": "backtest_window", "role": "in_sample_single_path", "start": equity[0]["session_date"],
                                              "end": equity[-1]["session_date"], "sessions": m["sessions"]},
                                             {"name": "out_of_sample", "role": "none", "start": None, "end": None, "sessions": 0}],
                         "point_in_time": "decisions use only bars and corporate actions published by the decision instant (native point-in-time view)",
                         "projection_hash": canon.hash_value(proj["input_files"]), "wall_clock_fields_excluded": WALL_CLOCK_FIELDS},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    cp = lib.run([_py(), "-m", "equity_backtest", "--version"], env=_env(), timeout=60, check=False)
    files_ok = all((lib.run_dir(NAME) / rel).exists() for rel in proj["input_files"])
    ok = cp.returncode == 0 and files_ok
    return {"status": "ok" if ok else "degraded",
            "native": {"version": cp.stdout.decode("utf-8", "replace").strip(), "first_session": proj["first_session"], "last_session": proj["last_session"],
                       "symbols": len(proj["symbols"]), "dataset_content_hash": (proj.get("native_validation") or {}).get("content_hash")}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["backtest"], "writes": [],
            "native": {"strategies": list(STRATEGIES), "fee_brokers": proj["fee_brokers"], "default_fee_broker": proj["default_fee_broker"],
                       "first_session": proj["first_session"], "last_session": proj["last_session"], "symbols": sorted(proj["symbols"]),
                       "fill_policy": "next_open", "order_types": ["MARKET"], "bar_frequency": "daily", "delisting_unknown_terminal_value": "freeze",
                       "walk_forward_exposed": False}}


def selftest(_req: dict) -> dict:
    proj = _projection()
    r = backtest({"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-02", "end": proj["last_session"], "initial_cash_paise": 100000000})
    return {"native_run_id": r["result"]["native"]["run_id"], "trade_count": r["result"]["trade_count"], "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest, "backtest": backtest},
             NATIVE, "adapter.equity-backtesting-platform/v1")

#!/usr/bin/env python3
"""Adapter: market-regime-detection (#18) — walk-forward bear/range/bull/unknown labels for the scenario index.

Research only. One native cash panel (index close + member closes per session) is built from the scenario daily
history; the component replays it walk-forward and labels each session. A label is a description, never an order trigger.
"""
from __future__ import annotations

import csv
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402

NAME = "market-regime-detection"
NATIVE = ["cash-panel.v1", "config.v1", "regime-report.v1", "feature.v1", "probability.v1", "rolling-kmeans.v1", "drift.v1"]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "permission_denied": "DENIED", "unsupported_capability": "UNSUPPORTED",
                "source_unavailable": "UNAVAILABLE", "output_unavailable": "UNAVAILABLE"}
LABELS = ("bear", "range", "bull", "unknown")
REQUEST_FIELDS = {"as_of", "lookback_sessions", "faults"}
CLOSE_UTC = "T10:00:00Z"        # 15:30 IST
LIMITATIONS = [
    "Scenario data is synthetic; these labels are not evidence of real market regimes or of real profitability.",
    "Scores are soft centroid memberships of a rolling k-means model, not calibrated probabilities.",
    "Daily closes only, fixed membership, decision at 15:35 IST; the scenario has no index open, so the component's paper index-proxy returns have no marks and are not reported as performance.",
    "A regime label is descriptive research output: it is not an order trigger and nothing here creates, sizes or times an order.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    files = sorted((src / "src" / "india_regime").glob("*.py"))
    return {"source": str(src), "interpreter": lib.find_python((3, 9)), "dependencies": "standard library only (requirements.lock is empty)",
            "package_sha256": {p.name: lib.file_sha256(p) for p in files}}


def _native(args: list, timeout: float = 120.0):
    """Run the stock CLI. Returns (rc, stdout bytes, log dict from the single stderr JSON line)."""
    if not (_src() / "src" / "india_regime" / "__main__.py").exists():
        raise AdapterError("NOT_BUILT", "component source is not copied yet (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture"})
    cp = lib.run([lib.find_python((3, 9)), "-m", "india_regime", *args], cwd=lib.run_dir(NAME), env=env, timeout=timeout, check=False)
    log = None
    for line in reversed(cp.stderr.decode("utf-8", "replace").splitlines()):
        try:
            log = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(log, dict) or "status" not in log:
        raise AdapterError("NATIVE_ERROR", "india_regime printed no status line (rc=%d)" % cp.returncode,
                           {"stderr": cp.stderr.decode("utf-8", "replace")[-1500:]})
    return cp.returncode, cp.stdout, log


def _fail(rc: int, log: dict):
    code = log.get("error_code")
    raise AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "native run failed: %s (%s)" % (code, log.get("diagnostic")),
                       {"native_code": code, "diagnostic": log.get("diagnostic"), "status": log.get("status"), "rc": rc})


def _rows(sc: "lib.Scenario", rel: str) -> list:
    with open(sc.path(rel), newline="") as f:
        return list(csv.DictReader(f))


def project(_req: dict) -> dict:
    """Build one cash-panel.v1 from index.csv and the member closes in bars.csv on the scenario session calendar."""
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    universe = _rows(sc, "generated/universe.csv")
    excluded = {u["symbol"]: "delisted before the end of the history (last_session %s); the component needs fixed membership" % u["last_session"]
                for u in universe if u["last_session"]}
    members = {u["symbol"]: "%s:SYN-%s" % (u["exchange"], u["symbol"]) for u in universe if not u["last_session"]}
    # Splits make raw closes discontinuous; closes are rescaled to one continuous integer series per member
    # (before the ex-date x ratio_old, from the ex-date x ratio_new). Only price ratios enter the component.
    splits = {a["symbol"]: a for a in sc.json("instruments.json")["corporate_actions"] if a["kind"] == "split" and a["symbol"] in members}
    closes: dict = {}
    for r in _rows(sc, "generated/bars.csv"):
        if r["symbol"] not in members:
            continue
        px = int(r["close_paise"])
        a = splits.get(r["symbol"])
        if a:
            px *= a["ratio_new"] if r["session"] >= a["ex_date"] else a["ratio_old"]
        closes.setdefault(r["session"], {})[members[r["symbol"]]] = px
    index = {r["session"]: int(r["index_close_paise"]) for r in _rows(sc, "generated/index.csv")}
    calendar = sc.json("calendar.json")["sessions"]
    bars = []
    for s in calendar:
        if s not in index and s not in closes:
            continue                                   # no daily data yet for this session (the market date itself)
        stamp = s + CLOSE_UTC
        bars.append({"session": s, "observed_at": stamp, "ingested_at": stamp, "index_open": None, "index_close": index.get(s),
                     "cash_closes": dict(sorted(closes.get(s, {}).items()))})
    panel = {"schema_version": "cash-panel.v1", "source": "synthetic-india-cash", "mode": "fixture",
             "members": sorted(members.values()), "calendar": calendar, "bars": bars}
    f = rd / "panel.json"
    f.write_text(json.dumps(panel, sort_keys=True, separators=(",", ":")) + "\n")
    projection = {"scenario_manifest_hash": sc.manifest_hash, "member_id_by_symbol": dict(sorted(members.items())), "excluded_symbols": excluded,
                  "index": {"source": "generated/index.csv index_close_paise", "index_open": "null (the scenario has no index open)"},
                  "split_rescaling": {s: {"ex_date": a["ex_date"], "multiplier_before": a["ratio_old"], "multiplier_from_ex_date": a["ratio_new"]}
                                      for s, a in sorted(splits.items())},
                  "timestamps": "observed_at = ingested_at = session close 10:00:00Z (the scenario daily history has no ingest time)",
                  "calendar": {"source": "calendar.json sessions", "sessions": len(calendar), "bars": len(bars), "first": calendar[0], "last": calendar[-1]},
                  "input_files": {"panel.json": lib.file_sha256(f)}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _apply_faults(faults, panel: dict) -> list:
    """Optional fault injection on the projected panel (research/test aid, always echoed in the result):
    [{kind: "drop_index", session}] nulls the index close of one session; [{kind: "drop_bar", session}] removes its bar."""
    if not isinstance(faults, list):
        raise AdapterError("INVALID_INPUT", "faults must be a list")
    by_session = {b["session"]: b for b in panel["bars"]}
    done = []
    for f in faults:
        if not isinstance(f, dict) or set(f) != {"kind", "session"} or f["kind"] not in ("drop_index", "drop_bar"):
            raise AdapterError("INVALID_INPUT", 'each fault must be {kind: "drop_index"|"drop_bar", session}')
        bar = by_session.get(f["session"])
        if bar is None:
            raise AdapterError("NOT_FOUND", "fault targets session %r, which has no bar in the projected panel" % (f["session"],))
        if f["kind"] == "drop_index":
            bar["index_close"] = None
        else:
            panel["bars"].remove(bar)
            del by_session[f["session"]]
        done.append({"kind": f["kind"], "session": f["session"]})
    return done


def regime(req: dict) -> dict:
    """regime {as_of?, lookback_sessions?, faults?}: one estimate per scheduled session with a 15:35 IST decision <= as_of."""
    unknown = set(req) - REQUEST_FIELDS
    if unknown:
        raise AdapterError("INVALID_INPUT", "unknown request fields: %s" % ", ".join(sorted(unknown)))
    sc = lib.Scenario()
    proj = _projection()
    as_of = req.get("as_of", sc.clock_start)
    lib.parse_utc(as_of)                                 # shape check only; the component enforces whole seconds
    rd = lib.run_dir(NAME)
    config = json.loads((_src() / "config" / "default.v1.json").read_text("utf-8"), parse_float=lambda s: s)
    lookback = req.get("lookback_sessions", config["lookback"])
    if isinstance(lookback, bool) or not isinstance(lookback, int):
        raise AdapterError("INVALID_INPUT", "lookback_sessions must be an integer (the component accepts 2..60)")
    panel_text = (rd / "panel.json").read_text("utf-8")
    injected = []
    if req.get("faults") is not None:
        panel = json.loads(panel_text)
        injected = _apply_faults(req["faults"], panel)
        panel_text = json.dumps(panel, sort_keys=True, separators=(",", ":")) + "\n"
    # the native config file: the component's own defaults with only the feature lookback overridden
    config_text = (_src() / "config" / "default.v1.json").read_text("utf-8")
    native_config = json.loads(config_text)
    native_config["lookback"] = lookback
    config_text = json.dumps(native_config, indent=1, sort_keys=True) + "\n"
    inputs = {"panel_sha256": lib.canon.hash_bytes(panel_text.encode()), "config_sha256": lib.canon.hash_bytes(config_text.encode()), "as_of": as_of}
    data_hash = lib.canon.hash_value(inputs)
    job = rd / "jobs" / data_hash.split(":")[1][:24]
    job.mkdir(parents=True, exist_ok=True)
    (job / "panel.json").write_text(panel_text)
    (job / "config.json").write_text(config_text)
    out = job / "report.json"
    if out.exists():
        out.unlink()
    rc, _stdout, log = _native(["run", "--panel", str(job / "panel.json"), "--config", str(job / "config.json"), "--output", str(out), "--as-of", as_of])
    if rc != 0 or log.get("status") != "success":
        _fail(rc, log)
    report = json.loads(out.read_text("utf-8"), parse_float=lambda s: s)     # native floats are kept as the decimal strings the component printed
    if report.get("schema_version") != "regime-report.v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report schema %r" % report.get("schema_version"))
    if sorted(report["members"]) != sorted(proj["member_id_by_symbol"].values()):
        raise AdapterError("CONTRACT_MISMATCH", "native report members are not the projected member ids")
    model_ids = {m["id"] for m in report["models"]}
    status = {f["id"]: f["status"] for f in report["features"]}
    sessions = []
    for e in report["estimates"]:
        if e.get("schema_version") != "probability.v1" or e["label"] not in LABELS:
            raise AdapterError("CONTRACT_MISMATCH", "unexpected native estimate", e)
        if e["model_id"] is not None and e["model_id"] not in model_ids:
            raise AdapterError("CONTRACT_MISMATCH", "estimate references an unknown model id", e)
        sessions.append({"session": e["session"], "available_at": e["available_at"], "label": e["label"], "reason": e["reason"],
                         "probabilities": e["probabilities"], "model_id": e["model_id"], "baseline_label": e["baseline"],
                         "feature_status": status.get(e["feature_id"]), "estimate_id": e["id"]})
    ev = report["evaluation"]
    result = {"as_of": as_of, "index": "scenario synthetic index (generated/index.csv)", "labels": list(LABELS),
              "config": report["config"], "members": len(report["members"]), "sessions": sessions,
              "models": [{"model_id": m["id"], "model_schema": m["schema_version"], "trained_from": m["trained_from"],
                          "trained_through": m["trained_through"], "training_count": m["training_count"], "training_digest": m["training_digest"]}
                         for m in report["models"]],
              "drift_events": report["drift_events"], "diagnostics": report["diagnostics"],
              "evaluation": {"holdout_sessions": ev["holdout_sessions"], "model": ev["model"], "threshold_baseline": ev["threshold"],
                             "temporal_stability": ev["temporal_stability"]},
              "feature_names": report["feature_order"], "injected_faults": injected,
              "units": {"probabilities": "decimal strings exactly as the component printed them (soft memberships summing to 1)",
                        "available_at": "UTC decision time, 15:35 IST of the session"},
              "not_an_order_trigger": True,
              "native": {"run_id": report["run_id"], "snapshot_id": report["snapshot_id"], "report_schema": report["schema_version"],
                         "assumptions": report["assumptions"]}}
    temporal = [{"model_id": m["id"], "train": {"from": m["trained_from"], "to": m["trained_through"], "sessions": m["training_count"]}}
                for m in report["models"]]
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": None, "native_schema": "regime-report.v1",
                         "result_hash": lib.canon.hash_value(result), "temporal_splits": temporal, "native_run_id": report["run_id"],
                         "native_snapshot_id": report["snapshot_id"], "scenario_manifest_hash": proj["scenario_manifest_hash"],
                         "excluded_from_result": ["environment (python/system/machine of the run)", "features[].values", "evaluation.paper (no index open in the scenario)"],
                         **inputs},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    """Real native call: the component's own generated fixture run (stdout summary only)."""
    rc, stdout, log = _native(["run"])
    summary = json.loads(stdout) if rc == 0 else {}
    ok = rc == 0 and log.get("status") == "success" and str(summary.get("run_id", "")).startswith("run-")
    return {"status": "ok" if ok else "degraded",
            "native": {"rc": rc, "status": log.get("status"), "run_id": summary.get("run_id"), "models": summary.get("models"),
                       "holdout_sessions": summary.get("holdout_sessions"), "projected": (lib.run_dir(NAME) / "projection.json").exists()}}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    return {"reads": ["regime"], "writes": [], "labels": list(LABELS), "members": len(proj["member_id_by_symbol"]),
            "native": {"capability": "cash_daily", "actions_used": ["run --panel"], "schemas": NATIVE}}


def selftest(_req: dict) -> dict:
    r = regime({})
    last = r["result"]["sessions"][-1]
    return {"sessions": len(r["result"]["sessions"]), "last_session": last["session"], "last_label": last["label"], "last_reason": last["reason"],
            "models": len(r["result"]["models"]), "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "regime": regime, "health": health, "capabilities": capabilities,
                    "selftest": selftest}, NATIVE, "adapter.market-regime-detection/v1")

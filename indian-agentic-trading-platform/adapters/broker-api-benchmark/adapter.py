#!/usr/bin/env python3
"""Adapter: broker-api-benchmark (#3) — scripted fixture benchmark of the component's own broker mocks.

The component measures its built-in simulated broker endpoints in virtual time. Nothing here measures a
real broker or another flagship component; every result carries that limitation.
"""
from __future__ import annotations

import decimal
import json
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "broker-api-benchmark"
NATIVE = ["run_config/v1", "probe_plan/v1", "fault_script/v1", "instrument_master/v1", "auth_sessions/v1",
          "benchmark_report/v1", "run_metadata/v1", "percentile_summary/v1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_SCHEMA": "CONTRACT_MISMATCH", "PERMISSION_DENIED": "DENIED",
                "SOURCE_UNAVAILABLE": "UNAVAILABLE", "MISSING_CAPABILITY": "UNSUPPORTED", "UNSUPPORTED_CAPABILITY": "UNSUPPORTED",
                "RATE_BUDGET_EXCEEDED": "INVALID_INPUT", "RUN_EXISTS": "CONFLICT"}
LISTING = "fixture:NSE:CASH:EQ:FIXCO"
NATIVE_INSTRUMENT = "FIXTURE-NSE-CASH-EQ-FIXCO"
DEFAULT_SCENARIO = "baseline"
MIN_SAMPLES = 30
LIMITATIONS = [
    "Measures the component's scripted mock broker endpoints in simulated (virtual) time; it is not a measurement of any real broker, "
    "of a network path, or of any other flagship component.",
    "Latency, freshness and recovery numbers are scripted profiles plus seeded jitter from the named fault script; they must not be used "
    "as evidence about a live venue or broker API.",
    "One instrument per run; the instrument identity is metadata only and does not change the numbers.",
    "Only aggregates are exported (percentile summaries with order-statistic confidence intervals); raw samples are not persisted.",
]
REST_METRICS = ("rtt", "ttfb", "connect", "tls", "dns", "quote_age", "schedule_lag")
STREAM_METRICS = ("tick_age", "tick_gap", "ws_connect", "ws_recovery", "ws_blackout")
# health view: (name, kind, plan, metric, quantile)
HEALTH_METRICS = [("latency_rtt_p50_ns", "rest", "rest-full", "rtt", "p50"), ("latency_rtt_p95_ns", "rest", "rest-full", "rtt", "p95"),
                  ("latency_rtt_p99_ns", "rest", "rest-full", "rtt", "p99"),
                  ("freshness_quote_age_p50_ns", "rest", "rest-full", "quote_age", "p50"),
                  ("freshness_quote_age_p95_ns", "rest", "rest-full", "quote_age", "p95"),
                  ("freshness_tick_age_p95_ns", "stream", "ws-ticks", "tick_age", "p95"),
                  ("recovery_ws_recovery_p50_ns", "stream", "ws-ticks", "ws_recovery", "p50"),
                  ("recovery_ws_blackout_p95_ns", "stream", "ws-ticks", "ws_blackout", "p95")]


def _bin() -> pathlib.Path:
    return lib.build_dir(NAME) / "bin" / "brokerbench"


def _env() -> dict:
    # The benchmark is fixture-only; the child is pinned to fixture even when the flagship itself runs in paper mode.
    env = lib.clean_env()
    env["TRADING_MODE"] = "fixture"
    return env


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, lib.build_dir(NAME) / "src")
    lib.go_build(src, "./cmd/brokerbench", _bin(), flags=["-trimpath"])
    return {"binary": str(_bin()), "sha256": lib.file_sha256(_bin())}


def _native_error(cp, what: str) -> AdapterError:
    stderr = cp.stderr.decode("utf-8", "replace").strip()
    code, field, message = None, None, stderr[-600:]
    for line in reversed(stderr.splitlines()):
        if line.startswith("error: "):
            parts = line[len("error: "):].split(": ", 2)
            code = parts[0]
            if len(parts) == 3:
                field, message = parts[1], parts[2]
            elif len(parts) == 2:
                message = parts[1]
            break
    return AdapterError(NATIVE_CODES.get(code, "NATIVE_ERROR"), "%s: %s" % (what, message),
                        {"native_code": code, "field": field, "exit_status": cp.returncode, "stderr": stderr[-1200:]})


def _json_cmd(args: list, what: str, timeout: float = 60) -> dict:
    cp = lib.run([_bin(), *args], env=_env(), timeout=timeout, check=False)
    if cp.returncode != 0:
        raise _native_error(cp, what)
    try:
        return json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "%s printed non-JSON output" % what, {"stdout": cp.stdout.decode("utf-8", "replace")[:500]})


def _instrument_master(sc: "lib.Scenario") -> dict:
    listing = next((l for l in sc.listings() if l["listing_id"] == LISTING), None)
    if listing is None:
        raise AdapterError("UNAVAILABLE", "scenario has no listing %s" % LISTING)
    tok = {t["broker"]: t["token"] for t in listing["broker_tokens"]}
    seg = "%s_EQ" % listing["exchange"]
    keys = {
        "zerodha": {"exchange_tradingsymbol": tok["zerodha"]},
        "groww": {"exchange": listing["exchange"], "segment": listing["segment"], "trading_symbol": listing["symbol"]},
        "upstox": {"instrument_key": tok["upstox"], "response_key": "%s:%s" % (seg, listing["symbol"])},
        "dhan": {"exchange_segment": seg, "security_id": tok["dhan"]},
    }
    return {"schema_version": "instrument_master/v1",
            "source": "projection of flagship scenario %s listing %s; synthetic, not exchange data" % (sc.manifest["scenario_id"], LISTING),
            "generated_at": sc.manifest["market_date"] + "T00:00:00Z",
            "instruments": [{"instrument_id": NATIVE_INSTRUMENT, "exchange": listing["exchange"], "segment": listing["segment"],
                             "symbol": listing["symbol"], "tick_size_paise": listing["tick_paise"], "synthetic": True,
                             "effective_from": listing["valid_from"],
                             "broker_keys": {b: keys[b] for b in sorted(sc.manifest["brokers"])}}]}


def _run_config(sc: "lib.Scenario", scenario: str, template: dict) -> dict:
    """Native shipped probe plans (they are preflighted against the per-broker rate budgets) over the scenario's brokers,
    FIXCO listing, seed and virtual clock start."""
    return {"schema_version": "run_config/v1", "run_id": "iatp-" + scenario, "mode": "fixture", "seed": sc.manifest["seed"],
            "brokers": sorted(sc.manifest["brokers"]), "instrument_id": NATIVE_INSTRUMENT,
            "instrument_master_file": "instrument-master.json", "auth_sessions_file": "auth-sessions.json",
            "stagger": template["stagger"], "auth_halt_after": template.get("auth_halt_after", 3),
            "max_budget_utilization": template.get("max_budget_utilization", 0.5), "clock": template.get("clock", {}),
            "fixture": {"transport": "simulated", "scenario_file": "scenarios/%s.json" % scenario, "start_at": sc.clock_start},
            "plans": template["plans"]}


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    rd = lib.run_dir(NAME)
    src = lib.build_dir(NAME) / "src"
    if not (src / "fixtures" / "scenarios").is_dir():
        raise AdapterError("NOT_BUILT", "component source not copied yet (run the `build` op)")
    inp = rd / "input"
    if inp.exists():
        shutil.rmtree(inp)
    (inp / "scenarios").mkdir(parents=True)
    (inp / "instrument-master.json").write_text(json.dumps(_instrument_master(sc), indent=1, sort_keys=True) + "\n")
    start = sc.manifest["market_date"]
    sessions = {"schema_version": "auth_sessions/v1",
                "source": "projection of flagship scenario grants; describes fixture sessions, holds no token",
                "sessions": [{"broker": b, "session_id": "fixture-session-" + b, "issued_at": start + "T00:00:00Z",
                              "expires_at": start + "T23:59:59Z", "scopes": ["market_data:read"]} for b in sorted(sc.manifest["brokers"])]}
    (inp / "auth-sessions.json").write_text(json.dumps(sessions, indent=1, sort_keys=True) + "\n")
    scenarios = {}
    for f in sorted((src / "fixtures" / "scenarios").glob("*.json")):
        script = json.loads(f.read_text("utf-8"))
        if script.get("schema_version") != "fault_script/v1":
            raise AdapterError("CONTRACT_MISMATCH", "unexpected fault script schema %r in %s" % (script.get("schema_version"), f.name))
        run_template = src / "fixtures" / "runs" / f.name
        if not run_template.exists() or not set(sc.manifest["brokers"]) <= set(script["brokers"]):
            continue
        shutil.copyfile(f, inp / "scenarios" / f.name)
        cfg = _run_config(sc, script["id"], json.loads(run_template.read_text("utf-8")))
        (inp / ("run-%s.json" % script["id"])).write_text(json.dumps(cfg, indent=1, sort_keys=True) + "\n")
        v = _json_cmd(["validate", "--config", inp / ("run-%s.json" % script["id"])], "validate %s" % script["id"])
        if not v.get("valid"):
            raise AdapterError("NATIVE_ERROR", "projected run config for %s did not validate" % script["id"], v)
        scenarios[script["id"]] = {"description": script.get("description"), "config_sha256": v["config_sha256"], "run_id": v["run_id"],
                                   "plans": [p["id"] for p in v["plans"]]}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "listing_id": LISTING, "native_instrument_id": NATIVE_INSTRUMENT,
                  "brokers": sorted(sc.manifest["brokers"]), "start_at": sc.clock_start, "seed": sc.manifest["seed"],
                  "benchmark_scenarios": scenarios,
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(inp.rglob("*")) if p.is_file()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _dec(x) -> str:
    """Native float (a ratio) -> shortest exact decimal string."""
    return format(decimal.Decimal(repr(x)), "f") if isinstance(x, float) else str(x)


def _ns(v):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise AdapterError("CONTRACT_MISMATCH", "native *_ns value is not an integer: %r" % (v,))
    return v


def _metric(m: dict) -> dict:
    if m.get("schema_version") != "percentile_summary/v1" or m.get("unit") != "ns":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected metric summary %r/%r" % (m.get("schema_version"), m.get("unit")))
    out = {"metric": m["metric"], "unit": "ns", "count": m["count"], "min_ns": _ns(m.get("min_ns")), "max_ns": _ns(m.get("max_ns")),
           "mean_ns": _ns(m.get("mean_ns")), "excluded_negative": m.get("excluded_negative"),
           "excluded_out_of_range": m.get("excluded_out_of_range"), "confidence_level": _dec(m.get("confidence_level"))}
    for q in ("p50", "p95", "p99"):
        e = m.get(q)
        out[q] = None if e is None else {"value_ns": _ns(e.get("value_ns")), "ci_low_ns": _ns(e.get("ci_low_ns")),
                                         "ci_high_ns": _ns(e.get("ci_high_ns")), "reliable": bool(e.get("reliable")),
                                         "caveat": e.get("caveat")}
    return out


def _measure(scenario: str, brokers=None) -> tuple:
    proj = _projection()
    if scenario not in proj["benchmark_scenarios"]:
        raise AdapterError("NOT_FOUND", "unknown benchmark scenario %r; available: %s" % (scenario, ", ".join(sorted(proj["benchmark_scenarios"]))))
    rd = lib.run_dir(NAME)
    inp = rd / "input"
    cfg_path = inp / ("run-%s.json" % scenario)
    used = ["input/instrument-master.json", "input/auth-sessions.json", "input/scenarios/%s.json" % scenario, "input/run-%s.json" % scenario]
    for rel in used:
        if not (rd / rel).exists() or lib.file_sha256(rd / rel) != proj["input_files"].get(rel):
            raise AdapterError("CONFLICT", "projected input %s changed since `project`; re-run project" % rel)
    (rd / "runs").mkdir(exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="run-", dir=str(rd / "runs")))
    try:
        if brokers is not None:
            cfg = json.loads(cfg_path.read_text("utf-8"))
            cfg["brokers"] = brokers
            for k in ("instrument_master_file", "auth_sessions_file"):
                cfg[k] = str(inp / cfg[k])
            cfg["fixture"]["scenario_file"] = str(inp / cfg["fixture"]["scenario_file"])
            cfg_path = tmp / "run.json"
            cfg_path.write_text(json.dumps(cfg, indent=1, sort_keys=True) + "\n")
        out = _json_cmd(["run", "--config", cfg_path, "--out", tmp / "out", "--overwrite", "--log-level", "error"], "run %s" % scenario, 120)
        summary = json.loads(pathlib.Path(out["summary"]).read_text("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    meta = summary.get("metadata") or {}
    if summary.get("schema_version") != "benchmark_report/v1" or meta.get("schema_version") != "run_metadata/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report schema %r / %r" % (summary.get("schema_version"), meta.get("schema_version")))
    if meta.get("mode") != "fixture" or meta.get("transport") != "simulated":
        raise AdapterError("CONTRACT_MISMATCH", "native run was not a simulated fixture run", {"mode": meta.get("mode"), "transport": meta.get("transport")})
    if (meta.get("instrument") or {}).get("instrument_id") != proj["native_instrument_id"]:
        raise AdapterError("CONTRACT_MISMATCH", "native run instrument is not the projected listing", meta.get("instrument"))
    data_hash = canon.hash_value({rel: proj["input_files"][rel] for rel in used})
    return summary, proj, data_hash


def _brokers_view(summary: dict) -> list:
    per = {}
    for b in summary["metadata"]["brokers"]:
        per[b["broker"]] = {"broker": b["broker"], "credential_source": b.get("credential_source"), "rest": [], "streams": [],
                            "latency": {}, "freshness": {}, "recovery": {}}
    for plan in summary.get("rest") or []:
        pid = plan["plan"]["id"]
        for b in plan["brokers"]:
            metrics = {m["metric"]: _metric(m) for m in b.get("metrics") or []}
            st = b.get("source_ts") or {}
            er = b.get("error_rate") or {}
            entry = {"plan": pid, "endpoint": b.get("endpoint"), "endpoint_verified": b.get("endpoint_verified"),
                     "coverage": {k: v for k, v in (b.get("coverage") or {}).items()}, "coverage_ratio": _dec(b.get("coverage_ratio")),
                     "status_counts": b.get("status_counts") or {}, "error_count": er.get("count"), "error_total": er.get("total"),
                     "error_rate": None if er.get("rate") is None else _dec(er.get("rate")),
                     "rate_limited": b.get("rate_limited"), "auth_errors": b.get("auth_errors"), "halted": b.get("halted"),
                     "source_ts": {"kind": st.get("kind"), "resolution_ns": _ns(st.get("resolution_ns")), "present": st.get("present"),
                                   "missing": st.get("missing"), "invalid": st.get("invalid")},
                     "metrics": [metrics[k] for k in REST_METRICS if k in metrics]}
            v = per[b["broker"]]
            v["rest"].append(entry)
            for k in ("rtt", "ttfb"):
                if k in metrics:
                    v["latency"]["%s/%s" % (pid, k)] = metrics[k]
            if "quote_age" in metrics:
                v["freshness"]["%s/quote_age" % pid] = metrics["quote_age"]
    for plan in summary.get("streams") or []:
        pid = plan["plan"]["id"]
        for b in plan["brokers"]:
            metrics = {m["metric"]: _metric(m) for m in b.get("metrics") or []}
            outages = [{"cause": o.get("cause"), "detected_ns": _ns(o.get("detected_ns")), "last_tick_ns": _ns(o.get("last_tick_ns")),
                        "recovered_ns": _ns(o.get("recovered_ns")), "attempts": o.get("attempts"), "recovery_ns": _ns(o.get("recovery_ns")),
                        "blackout_ns": _ns(o.get("blackout_ns"))} for o in b.get("outages") or []]
            entry = {"plan": pid, "connect_attempts": b.get("connect_attempts"), "connect_status_counts": b.get("connect_status_counts") or {},
                     "ticks": b.get("ticks"), "ticks_with_source_ts": b.get("ticks_with_source_ts"),
                     "ticks_without_source_ts": b.get("ticks_without_source_ts"), "missed_ticks": b.get("missed_ticks"),
                     "outages": outages, "unrecovered_outages": b.get("unrecovered_outages"), "halted": b.get("halted"),
                     "metrics": [metrics[k] for k in STREAM_METRICS if k in metrics]}
            v = per[b["broker"]]
            v["streams"].append(entry)
            if "tick_age" in metrics:
                v["freshness"]["%s/tick_age" % pid] = metrics["tick_age"]
            for k in ("ws_recovery", "ws_blackout"):
                if k in metrics:
                    v["recovery"]["%s/%s" % (pid, k)] = metrics[k]
            v["recovery"]["%s/outages" % pid] = {"count": len(outages), "unrecovered": b.get("unrecovered_outages")}
    return [per[k] for k in sorted(per)]


def _check_request(req: dict, allowed: tuple) -> None:
    extra = sorted(set(req) - set(allowed))
    if extra:
        raise AdapterError("INVALID_INPUT", "unsupported request field(s): %s (allowed: %s)" % (", ".join(extra), ", ".join(allowed)))


def _scenario_arg(req: dict) -> str:
    scenario = req.get("scenario", DEFAULT_SCENARIO)
    if scenario is None:
        scenario = DEFAULT_SCENARIO
    if not isinstance(scenario, str) or not scenario:
        raise AdapterError("INVALID_INPUT", "scenario must be the id of a projected fault script")
    return scenario


def measure(req: dict) -> dict:
    """measure {scenario?: fault-script id (default baseline), brokers?: [..]} -> per-broker latency/freshness/recovery, integers of ns."""
    _check_request(req, ("scenario", "brokers"))
    scenario = _scenario_arg(req)
    brokers = req.get("brokers")
    if brokers is not None and (not isinstance(brokers, list) or not brokers or not all(isinstance(b, str) for b in brokers)):
        raise AdapterError("INVALID_INPUT", "brokers must be a non-empty list of broker ids")
    summary, proj, data_hash = _measure(scenario, brokers)
    meta = summary["metadata"]
    result = {"benchmark_scenario": scenario, "run_id": meta["run_id"], "complete": meta["complete"], "mode": meta["mode"],
              "transport": meta["transport"], "seed": meta["seed"], "config_sha256": meta["config_sha256"],
              "started_at": meta["started_at"], "finished_at": meta["finished_at"], "inside_cash_session": meta.get("inside_cash_session"),
              "instrument": {"listing_id": proj["listing_id"], "native_instrument_id": meta["instrument"]["instrument_id"]},
              "plans": [{"id": p["id"], "endpoint": p["endpoint"], "rate_max_requests": p["rate"]["max_requests"], "rate_per": p["rate"]["per"],
                         "window_duration": p["window"]["duration"], "window_warmup": p["window"].get("warmup")} for p in meta["plans"]],
              "brokers": _brokers_view(summary),
              "caveats": [{"code": c.get("code"), "scope": c.get("scope"), "message": c.get("message")} for c in summary.get("caveats") or []],
              "comparisons": [{"plan": p["plan"]["id"], "metric": c["metric"], "a": c["a"], "b": c["b"], "pairs": c["pairs"],
                               "median_diff_ns": _ns(c.get("median_diff_ns")), "ci_low_ns": _ns(c.get("ci_low_ns")),
                               "ci_high_ns": _ns(c.get("ci_high_ns")), "conclusion": c.get("conclusion")}
                              for p in summary.get("rest") or [] for c in p.get("comparisons") or []],
              "native": {"schema_version": summary["schema_version"], "tool_version": (meta.get("tool") or {}).get("version"),
                         "clock_source": (meta.get("clock") or {}).get("monotonic_source")}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": meta["seed"], "native_schema": summary["schema_version"],
                         "result_hash": canon.hash_value(result), "temporal_splits": [],
                         "config_sha256": meta["config_sha256"], "wall_clock_fields_excluded": []},
            "limitations": LIMITATIONS, "research_only": True}


def broker_health(req: dict) -> dict:
    """Compact per-broker health for the router. A metric with too few samples or reliable=false is `unknown` (value null)."""
    _check_request(req, ("scenario", "min_samples"))
    scenario = _scenario_arg(req)
    min_samples = req.get("min_samples", MIN_SAMPLES)
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise AdapterError("INVALID_INPUT", "min_samples must be a positive integer")
    summary, proj, data_hash = _measure(scenario)
    meta = summary["metadata"]
    index = {}
    for kind in ("rest", "streams"):
        for plan in summary.get(kind) or []:
            for b in plan["brokers"]:
                for m in b.get("metrics") or []:
                    index[(b["broker"], plan["plan"]["id"], m["metric"])] = _metric(m)
    halted = {}
    for kind in ("rest", "streams"):
        for plan in summary.get(kind) or []:
            for b in plan["brokers"]:
                halted[b["broker"]] = halted.get(b["broker"], False) or bool(b.get("halted"))
    brokers = []
    for b in sorted(x["broker"] for x in meta["brokers"]):
        metrics, counts = [], []
        for name, _kind, plan, metric, q in HEALTH_METRICS:
            m = index.get((b, plan, metric))
            count = m["count"] if m else 0
            est = (m or {}).get(q)
            reason = None
            if m is None or est is None or est["value_ns"] is None:
                reason = "not_measured"
            elif count < min_samples:
                reason = "too_few_samples"
            elif not est["reliable"]:
                reason = est.get("caveat") or "unreliable"
            if metric == "rtt" and q == "p50":
                counts.append(count)
            metrics.append({"name": name, "plan": plan, "metric": metric, "quantile": q, "state": "unknown" if reason else "measured",
                            "value_ns": None if reason else est["value_ns"], "unknown_reason": reason, "sample_count": count,
                            "reliable": bool(est and est["reliable"]),
                            "observed_value_ns": est["value_ns"] if est else None})
        brokers.append({"broker": b, "source": "fixture_benchmark", "sample_count": counts[0] if counts else 0,
                        "measured_at": meta["finished_at"], "halted": halted.get(b, False), "metrics": metrics,
                        "unknown_metrics": [m["name"] for m in metrics if m["state"] == "unknown"]})
    result = {"source": "fixture_benchmark", "benchmark_scenario": scenario, "measured_at": meta["finished_at"], "window_started_at": meta["started_at"],
              "min_samples": min_samples, "seed": meta["seed"], "config_sha256": meta["config_sha256"], "brokers": brokers,
              "scoring_rule": "unknown is never a favourable score: a consumer must not rank a broker better because a metric is unknown",
              "caveat_codes": sorted({c.get("code") for c in summary.get("caveats") or [] if c.get("code")})}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": data_hash, "seed": meta["seed"], "native_schema": summary["schema_version"],
                         "result_hash": canon.hash_value(result), "temporal_splits": [], "config_sha256": meta["config_sha256"],
                         "wall_clock_fields_excluded": []},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    cp = lib.run([_bin(), "version"], env=_env(), timeout=20, check=False)
    if cp.returncode != 0:
        raise _native_error(cp, "version")
    proj = _projection()
    return {"status": "ok" if proj["benchmark_scenarios"] else "degraded",
            "native": {"version": cp.stdout.decode("utf-8", "replace").strip(), "benchmark_scenarios": sorted(proj["benchmark_scenarios"])}}


def capabilities(_req: dict) -> dict:
    caps = _json_cmd(["capabilities"], "capabilities")
    if caps.get("schema_version") != "capability_matrix/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected capability schema %r" % caps.get("schema_version"))
    brokers = [{"broker": b.get("broker"), "operations": sorted(e.get("operation") for e in b.get("endpoints") or []),
                "unverified_endpoints": sorted(e.get("operation") for e in b.get("endpoints") or []
                                               if (e.get("verification") or {}).get("status") != "verified")}
               for b in caps.get("brokers") or []]
    return {"reads": ["measure", "broker_health"], "writes": [], "benchmark_scenarios": sorted(_projection()["benchmark_scenarios"]),
            "native": {"schema_version": caps["schema_version"], "brokers": brokers}}


def selftest(_req: dict) -> dict:
    r = measure({})
    return {"benchmark_scenario": r["result"]["benchmark_scenario"], "brokers": [b["broker"] for b in r["result"]["brokers"]],
            "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "measure": measure, "broker_health": broker_health}, NATIVE, "adapter.broker-api-benchmark/v1")

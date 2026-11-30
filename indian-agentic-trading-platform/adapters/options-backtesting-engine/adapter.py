#!/usr/bin/env python3
"""Adapter: options-backtesting-engine (#22) — research-only fill-and-settle replay of multi-leg option intents."""
from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "options-backtesting-engine"
NATIVE = ["options-backtesting-engine schema_version 1", "engine_version 1.0.0"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "MISSING_CAPABILITY": "UNSUPPORTED", "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE"}
PINS = ["duckdb==1.4.5"]
CONTRACT_ID = re.compile(r"^NIFTY-(\d{4})(\d{2})(\d{2})-(\d{1,7})-(CE|PE)$")
EXPIRY_CLOSE = "T10:00:00Z"                    # 15:30 Asia/Kolkata
FIXING = {"expiry": "2026-11-25", "id": "synthetic-settlement-fixing-20261125", "spot_paise": 2518000}
REPORT_AT = "2026-11-25T10:05:00Z"            # the synthetic fixing's ingestion instant: a hypothetical report time
CAPITAL_PAISE, SHORT_MARGIN_PER_UNIT_PAISE, MAX_QUOTE_AGE_SECONDS, EXIT_OFFSET_SECONDS = 10_000_000_000, 300_000, 60, 7200
LIMITATIONS = [
    "One-instant replay over a single synthetic chain snapshot; not a historical backtest and not evidence of strategy performance.",
    "Settled P&L exists only for the 2026-11-25 expiry and only because of a synthetic settlement fixing authored by the adapter; unsettled expiries have null net P&L.",
    "Fills take displayed top-of-book depth at the ask (buys) or bid (sells), zero fees; quantities are contract units = lots x the contract's lot size.",
    "Research output only: nothing here is an order, a recommendation or an executable instruction.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src())
    py = lib.make_venv(NAME, (3, 9), PINS)
    return {"python": str(py), "source": str(_src()), "pins": PINS}


def _chain() -> dict:
    chain = lib.Scenario().json("options_chain.json")
    if chain.get("schema_version") != "scenario.options_chain/v1":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected options chain schema %r" % chain.get("schema_version"))
    return chain


def _market_path() -> pathlib.Path:
    return lib.run_dir(NAME) / "input" / "market.json"


def _run_native(config: dict, tag: str) -> dict:
    if not _py().exists() or not (_src() / "src").is_dir():
        raise AdapterError("NOT_BUILT", "options-backtesting-engine is not built (run the `build` op)")
    rd = lib.run_dir(NAME)
    work = rd / "runs" / tag
    work.mkdir(parents=True, exist_ok=True)
    (work / "config.json").write_text(json.dumps(config, indent=1, sort_keys=True) + "\n")
    out = work / "report.json"
    if out.exists():
        out.unlink()
    # the component accepts exactly TRADING_MODE=fixture; lib.main has already refused anything but fixture/paper
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "TRADING_MODE": "fixture"})
    cp = lib.run([_py(), "-m", "options_backtest", "--market", _market_path(), "--config", work / "config.json", "--output", out,
                  "--cache", rd / "cache"], env=env, timeout=120, check=False)
    try:
        status = json.loads(cp.stderr.decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise AdapterError("NATIVE_ERROR", "options_backtest printed no status line (rc=%d)" % cp.returncode,
                           {"stderr": cp.stderr.decode("utf-8", "replace")[-800:]})
    if status.get("status") != "success" or cp.returncode != 0:
        raise AdapterError(NATIVE_CODES.get(status.get("code"), "NATIVE_ERROR"), status.get("detail") or "native run failed",
                           {"native_code": status.get("code"), "native_status": status.get("status"), "exit_code": cp.returncode})
    report = json.loads(out.read_text("utf-8"), parse_float=str)
    if (report.get("schema_version"), report.get("engine_version"), report.get("price_and_cash_unit")) != (1, "1.0.0", "INR_paise") \
            or report.get("run_id") != status.get("run_id"):
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report markers",
                           {k: report.get(k) for k in ("schema_version", "engine_version", "price_and_cash_unit")})
    return report


def _config(intent: dict, policy: str, exit_: str) -> dict:
    return {"schema_version": 1, "capital": CAPITAL_PAISE, "max_quote_age_seconds": MAX_QUOTE_AGE_SECONDS, "report_at": REPORT_AT,
            "settlement": {"index": "cash", "stock": "physical"},
            "rules": [{"effective_at": "2026-01-01T00:00:00Z", "per_fill": 0, "per_unit": 0, "short_margin_per_unit": SHORT_MARGIN_PER_UNIT_PAISE}],
            "min_training_coverage_percent": 0,
            "strategies": [{"id": "%s-%s" % (policy, exit_), "walk_forward_candidate": True, "policy": policy, "exit": exit_,
                            "adverse_ticks": 0, "depth_percent": 100}],
            "intents": [intent]}


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    chain = _chain()
    contracts, quotes, mapping, filtered = [], [], {}, []
    for r in chain["contracts"]:
        vid = "%s.%s" % (r["contract_id"], r["contract_version"])
        listed = r["listed_on"] + "T00:00:00Z"
        contracts.append({"id": vid, "contract_id": r["contract_id"], "underlying": r["underlying"], "segment": "index", "right": r["right"],
                          "strike": r["strike_paise"], "lot": r["lot_size"], "tick": r["tick_paise"], "effective_at": listed,
                          "expiry": r["expiry"] + EXPIRY_CLOSE, "observed_at": listed, "ingested_at": listed})
        mapping[vid] = {"contract_id": r["contract_id"], "lot_size": r["lot_size"], "expiry": r["expiry"]}
        if r["status"] != "live" or r["observed_at"] is None:
            filtered.append({"contract_id": r["contract_id"], "action": "contract_version_without_quote", "reason": "expired: the chain has no quote"})
            continue
        bid, ask, tick = r["bid_paise"], r["ask_paise"], r["tick_paise"]
        problem = None
        if bid is None or ask is None:
            problem = "one-sided quote"
        elif bid > ask:
            problem = "crossed quote (bid %d > ask %d): any crossed row aborts the native load" % (bid, ask)
        elif bid == ask:
            problem = "locked quote: any locked row aborts the native load"
        elif bid % tick or ask % tick:
            problem = "off-tick price: any off-tick row aborts the native load"
        if problem:
            filtered.append({"contract_id": r["contract_id"], "action": "contract_version_without_quote", "reason": problem})
            continue
        quotes.append({"id": vid + ".q", "version_id": vid, "observed_at": r["observed_at"], "ingested_at": r["ingested_at"],
                       "bid": bid, "ask": ask, "bid_lots": r["bid_lots"], "ask_lots": r["ask_lots"]})
    close = FIXING["expiry"] + EXPIRY_CLOSE
    fixings = [{"id": FIXING["id"], "underlying": chain["underlying"], "expiry": close, "observed_at": close, "ingested_at": REPORT_AT,
                "spot": FIXING["spot_paise"]}]
    market = {"schema_version": 1, "source": "synthetic", "mode": "fixture",
              "capabilities": ["contract_versions", "top_of_book", "expiry_fixings"], "contracts": contracts, "quotes": quotes, "fixings": fixings}
    path = _market_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(market, indent=1, sort_keys=True) + "\n")
    rd = lib.run_dir(NAME)
    live_expiries = sorted({r["expiry"] for r in chain["contracts"] if r["status"] == "live"})
    projection = {"scenario_manifest_hash": sc.manifest_hash, "chain_as_of": chain["as_of"], "version_id_to_contract": mapping,
                  "filtered": filtered,
                  "settlement_fixings": [{"expiry": FIXING["expiry"], "fixing_id": FIXING["id"], "spot_paise": FIXING["spot_paise"], "synthetic": True,
                                          "note": "authored by the adapter so that a settled P&L exists; not market data and not derived from the chain"}],
                  "expiries_without_fixing": [e for e in live_expiries if e != FIXING["expiry"]],
                  "adapter_assumptions": {"decision_at": chain["as_of"], "report_at": REPORT_AT, "capital_paise": CAPITAL_PAISE,
                                          "short_margin_per_unit_paise": SHORT_MARGIN_PER_UNIT_PAISE, "per_fill_fee_paise": 0, "per_unit_fee_paise": 0,
                                          "max_quote_age_seconds": MAX_QUOTE_AGE_SECONDS, "exit_at_offset_seconds": EXIT_OFFSET_SECONDS,
                                          "adverse_ticks": 0, "depth_percent": 100, "contract_effective_at": "listed_on at 00:00:00Z"},
                  "dropped_chain_fields": ["iv_bps", "oi", "prev_oi", "multiplier", "spot_paise", "risk_free_bps", "dividend_yield_bps"],
                  "input_files": {str(path.relative_to(rd)): lib.file_sha256(path)}}
    # prove the projected market loads natively (a single crossed/locked/off-tick row would fail here)
    probe = next(q for q in quotes)
    cid = mapping[probe["version_id"]]["contract_id"]
    report = _run_native(_config(_intent(0, [{"contract_id": cid, "side": "buy", "lots": 1}], chain), "atomic", "expiry"), "project-probe")
    projection["native_load"] = {"status": "success", "market_snapshot": report["market_snapshot"], "input_records": report["input_records"]}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists() or not _market_path().exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _intent(index: int, legs: list, chain: dict) -> dict:
    """One native MultiLegIntent. The intent expiry is that of its first leg; a leg in another expiry is rejected natively."""
    by_id = {r["contract_id"]: r for r in chain["contracts"]}
    first = legs[0]["contract_id"]
    if first in by_id:
        expiry = by_id[first]["expiry"]
    else:
        m = CONTRACT_ID.match(first)
        if not m:
            raise AdapterError("INVALID_INPUT", "contract_id %r is not of the form NIFTY-YYYYMMDD-STRIKE-CE|PE" % first)
        expiry = "%s-%s-%s" % m.group(1, 2, 3)
    exit_at = lib.format_utc(lib.parse_utc(chain["as_of"]) + datetime.timedelta(seconds=EXIT_OFFSET_SECONDS))
    return {"id": "intent-%d" % index, "decision_at": chain["as_of"], "exit_at": exit_at, "expiry": expiry + EXPIRY_CLOSE, "legs": legs}


def _trial(index: int, legs: list, report: dict, proj: dict) -> dict:
    (strategy_id, trials), = report["trials"].items()
    t = trials[0]
    vmap = proj["version_id_to_contract"]

    def contract(version_id: str) -> dict:
        m = vmap.get(version_id)
        if m is None:
            raise AdapterError("CONTRACT_MISMATCH", "native contract version %s is not part of the projected chain" % version_id)
        return m

    by_contract = {m["contract_id"]: m for m in vmap.values()}
    fills, entry_by_leg = [], {}
    for f in t["fills"]:
        m = contract(f["version_id"])
        stage, n = f["id"].split("/")[-2:]
        if f["units"] != f["lots"] * m["lot_size"]:
            raise AdapterError("CONTRACT_MISMATCH", "native fill units disagree with the chain lot size", f)
        fills.append({"fill_id": f["id"], "stage": stage, "contract_id": m["contract_id"], "side": f["side"], "lots": f["lots"],
                      "lot_size_units": m["lot_size"], "units": f["units"], "price_paise": f["price"], "fee_paise": f["fee"],
                      "cash_paise": f["cash"], "margin_paise": f["margin"], "quote_age_seconds": f["quote_age_seconds"], "at": f["at"]})
        if stage == "entry":
            entry_by_leg[int(n)] = f
    issues = [{"stage": i["stage"], "contract_id": i.get("contract_id", i.get("selector")), "code": i["code"]} for i in t["issues"]]
    out_legs = []
    for n, leg in enumerate(legs):
        m = by_contract.get(leg["contract_id"])
        lot = m["lot_size"] if m else None
        f = entry_by_leg.get(n)
        filled_lots = f["lots"] if f else 0
        out_legs.append({"contract_id": leg["contract_id"], "side": leg["side"], "lot_size_units": lot,
                         "requested_lots": leg["lots"], "filled_lots": filled_lots,
                         "requested_units": leg["lots"] * lot if lot else None, "filled_units": f["units"] if f else 0,
                         "residual_unfilled_units": (leg["lots"] - filled_lots) * lot if lot else None,
                         "entry_price_paise": f["price"] if f else None,
                         "issue_codes": [i["code"] for i in issues if i["stage"] == "entry" and i["contract_id"] == leg["contract_id"]]})
    if sum(l["filled_lots"] for l in out_legs) != t["filled_lots"] or sum(l["requested_lots"] for l in out_legs) != t["requested_lots"]:
        raise AdapterError("CONTRACT_MISMATCH", "per-leg lots derived from native fills do not add up to the native totals")
    residual = [l["residual_unfilled_units"] for l in out_legs]
    ratios = {l["filled_lots"] * out_legs[0]["requested_lots"] == out_legs[0]["filled_lots"] * l["requested_lots"] for l in out_legs}
    settlements = [{"contract_id": contract(s["version_id"])["contract_id"], "fixing_id": s["fixing_id"], "method": s["method"],
                    "cash_paise": s["cash"], "economic_value_paise": s["economic_value"], "available_at": s["available_at"],
                    "synthetic_fixing": s["fixing_id"] == FIXING["id"]} for s in t["settlements"]]
    return {"index": index, "intent_id": t["id"].split("/")[0], "expiry": t["expiry"][:10], "decision_at": t["decision_at"],
            "entry": t["entry"], "requested_lots": t["requested_lots"], "filled_lots": t["filled_lots"],
            "requested_legs": t["requested_legs"], "quoted_legs": t["quoted_legs"], "legs": out_legs,
            "residual_exposure": {"derived_by": "adapter, from native fills (the component has no residual field)",
                                  "any_unfilled": any(r for r in residual if r), "legs_filled_in_unequal_proportion": len(ratios) > 1,
                                  "unfilled_units_by_leg": [{"contract_id": l["contract_id"], "side": l["side"], "units": l["residual_unfilled_units"]}
                                                            for l in out_legs],
                                  "filled_signed_units_by_leg": [{"contract_id": l["contract_id"],
                                                                  "signed_units": l["filled_units"] * (1 if l["side"] == "buy" else -1)}
                                                                 for l in out_legs]},
            "issues": issues, "fills": fills, "settlements": settlements,
            "open_contracts": [contract(v)["contract_id"] for v in t["open_versions"]],
            "entry_margin_paise": t["entry_margin"], "fees_paise": t["fees"], "known_cash_change_paise": t["known_cash_change"],
            "net_pnl_paise": t["net_pnl"],
            "native": {"run_id": report["run_id"], "trial_id": t["id"], "strategy_id": strategy_id, "market_snapshot": report["market_snapshot"],
                       "broker_checks": report["broker_checks"]}}


def backtest(req: dict) -> dict:
    """backtest {intents: [{legs: [{contract_id, side, lots}]}], policy, exit} -> per-intent fills, issues, residuals, settled P&L or null."""
    extra = set(req) - {"intents", "policy", "exit"}
    if extra:
        raise AdapterError("INVALID_INPUT", "unexpected field(s): %s" % ", ".join(sorted(extra)))
    intents, policy, exit_ = req.get("intents"), req.get("policy"), req.get("exit")
    if not isinstance(policy, str) or not isinstance(exit_, str):
        raise AdapterError("INVALID_INPUT", 'policy ("atomic"|"partial") and exit ("expiry"|"early") are required')
    if not isinstance(intents, list) or not intents or len(intents) > 16:
        raise AdapterError("INVALID_INPUT", "intents must be a list of 1..16 {legs: [{contract_id, side, lots}]}")
    proj = _projection()
    chain = _chain()
    out = []
    for index, intent in enumerate(intents):
        legs = intent.get("legs") if isinstance(intent, dict) and set(intent) == {"legs"} else None
        if not isinstance(legs, list) or not legs or not all(isinstance(l, dict) and set(l) == {"contract_id", "side", "lots"}
                                                              and isinstance(l["contract_id"], str) for l in legs):
            raise AdapterError("INVALID_INPUT", "intent %d: each intent is {legs: [{contract_id, side, lots}]}; lots are lots, converted with the contract lot size" % index)
        native_intent = _intent(index, legs, chain)
        config = _config(native_intent, policy, exit_)
        report = _run_native(config, canon.hash_value(config).split(":")[1][:24])
        out.append(_trial(index, legs, report, proj))
    result = {"decision_at": chain["as_of"], "report_at": REPORT_AT, "policy": policy, "exit": exit_, "intents": out,
              "quantity_basis": "lots are converted to contract units with each contract's own lot_size_units; both are stated per leg and per fill",
              "settlement_fixings": proj["settlement_fixings"], "expiries_without_fixing": proj["expiries_without_fixing"],
              "assumptions": proj["adapter_assumptions"]}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": NATIVE[0], "result_hash": canon.hash_value(result),
                         "temporal_splits": [{"decision_at": chain["as_of"], "report_at": REPORT_AT, "note": "single episode per intent; no train/test split"}]},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    if proj["input_files"] != {"input/market.json": lib.file_sha256(_market_path())}:
        raise AdapterError("CONFLICT", "projected market file does not match projection.json; re-run `project`")
    return {"status": "ok" if proj["native_load"]["status"] == "success" else "degraded", "native": proj["native_load"]}


def capabilities(_req: dict) -> dict:
    return {"reads": ["backtest"], "writes": [], "research_only": True,
            "native": {"policies": ["atomic", "partial"], "exits": ["expiry", "early"],
                       "issue_codes": ["NO_ELIGIBLE_CONTRACT", "MISSING_QUOTE", "STALE_INPUT", "INCOMPLETE_SPREAD", "UNKNOWN_DEPTH", "NO_LIQUIDITY",
                                       "INSUFFICIENT_DEPTH", "INSUFFICIENT_MARGIN", "CONTRACT_VERSION_CHANGED", "MISSING_FIXING", "OPEN_POSITION"],
                       "native_error_codes": sorted(NATIVE_CODES)}}


def selftest(_req: dict) -> dict:
    r = backtest({"intents": [{"legs": [{"contract_id": "NIFTY-20261125-25000-CE", "side": "buy", "lots": 1}]}], "policy": "atomic", "exit": "expiry"})
    t = r["result"]["intents"][0]
    return {"entry": t["entry"], "net_pnl_paise": t["net_pnl_paise"], "filled_units": t["legs"][0]["filled_units"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest,
                    "backtest": backtest}, NATIVE, "adapter.options-backtesting-engine/v1")

#!/usr/bin/env python3
"""Adapter: portfolio-intelligence-agent (#11) — ISIN-consolidated holdings, overlap, P&L and coverage across accounts.

The component needs Python >= 3.12; adapter.py (system Python) writes a native fixture directory per call and runs
pia_driver.py inside the component's isolated 3.12 environment. Read-only analysis: no order, no shock, no server.
"""
from __future__ import annotations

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

NAME = "portfolio-intelligence-agent"
NATIVE = ["pia.portfolio_report.v1", "pia.exposure_breakdown.v1", "pia.valuation.v1", "pia.account_snapshot.v1", "pia.quote_bundle.v1",
          "pia.instrument_master.v1"]
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "SCHEMA_VERSION_MISMATCH": "CONTRACT_MISMATCH", "INVALID_ISIN": "INVALID_INPUT",
                "UNKNOWN_INSTRUMENT": "NOT_FOUND", "DUPLICATE_HOLDING_ID": "CONFLICT", "STALE_INPUT": "STALE", "STALE_QUOTE": "STALE",
                "UNSUPPORTED_CAPABILITY": "UNSUPPORTED", "WRITE_OPERATION_DENIED": "DENIED", "BROKER_UNAVAILABLE": "UNAVAILABLE",
                "BROKER_TIMEOUT": "UNAVAILABLE", "PERMISSION_DENIED": "DENIED", "INVALID_CREDENTIALS": "DENIED", "HOST_NOT_ALLOWLISTED": "DENIED",
                "EXPLANATION_UNGROUNDED": "NATIVE_ERROR"}
REQUIREMENTS = ["pydantic==2.14.4", "pydantic_core==2.50.5", "annotated-types==0.8.0", "typing-inspection==0.4.5", "typing_extensions==4.16.0",
                "polars==1.44.2", "polars-runtime-32==1.44.2", "httpx==0.29.0", "httpcore==1.0.9", "h11==0.16.0", "anyio==4.16.0",
                "idna==3.20", "certifi==2026.11.20"]
QUOTE_STALE_SECONDS = 900       # component defaults, passed explicitly so the result can state them
SNAPSHOT_STALE_SECONDS = 3600
SCENARIO = "flagship"
WALL_CLOCK_FIELDS = ["report.generated_at", "report.generated_at_ist", "report.observability.processing_duration_ms",
                     "report.explanation.generated_at", "report.explanation.generated_at_ist",
                     "report.report_id / correlation_id (pinned by the driver to iatp-flagship)"]
LIMITATIONS = [
    "Read-only consolidation of the supplied snapshots and prices; no order, rebalance or what-if is produced.",
    "One price per ISIN: the component values every lot of a security at its NSE quote when one is supplied (the BSE quote is used only when "
    "there is no NSE quote), so BSE-held quantity is not valued at the BSE price.",
    "Cost basis is the quantity-weighted average of the per-holding average costs supplied; tax lots, realised P&L and corporate actions are not modelled. "
    "The per-share weighted average is rounded by the component to paise; the total cost basis is exact.",
    "A holding without a cost basis has null P&L and is excluded from the P&L totals, which are then partial (never zero-filled).",
    "Cash-segment positions in a snapshot are not analysed (the component models derivative positions only); they are listed in coverage.missing.",
    "Research output only: not investment advice and never an order.",
]
ISIN = re.compile(r"^IN[A-Z0-9]{9}[0-9]$")


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _env(fixture_dir: pathlib.Path) -> dict:
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PIA_FIXTURE_DIR": str(fixture_dir), "PIA_DEFAULT_SCENARIO": SCENARIO,
                         "PIA_QUOTE_STALE_SECONDS": QUOTE_STALE_SECONDS, "PIA_SNAPSHOT_STALE_SECONDS": SNAPSHOT_STALE_SECONDS,
                         "PIA_EXPLANATION_PROVIDER": "deterministic", "PIA_LIVE_CONSENT_GRANTED": "false",
                         "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "POLARS_SKIP_CPU_CHECK": "1"})
    env["TRADING_MODE"] = "fixture"   # the component's only offline mode (its other mode is live_read_only)
    return env


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src())
    py = lib.make_venv(NAME, (3, 12), REQUIREMENTS, ["--only-binary=:all:"])
    cp = lib.run([py, "-c", "import sys, portfolio_intel, pydantic, polars; print('%d.%d' % sys.version_info[:2], pydantic.VERSION, polars.__version__)"],
                 env=_env(lib.run_dir(NAME)), timeout=120)
    return {"python": str(py), "versions": cp.stdout.decode().strip(), "requirements": REQUIREMENTS,
            "not_installed": ["fastapi", "uvicorn (the component's HTTP server cannot start in this environment)"]}


def _driver(args: list, fixture_dir: pathlib.Path, what: str) -> dict:
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "component environment missing (run the `build` op)")
    cp = lib.run([_py(), pathlib.Path(__file__).resolve().parent / "pia_driver.py", *args], env=_env(fixture_dir), cwd=fixture_dir, timeout=120, check=False)
    try:
        doc = json.loads(cp.stdout.decode("utf-8"), parse_float=decimal.Decimal)
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "%s: the component crashed (rc=%d)" % (what, cp.returncode), {"stderr": cp.stderr.decode("utf-8", "replace")[-1500:]})
    if isinstance(doc, dict) and set(doc) == {"error"}:
        err = doc["error"]
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), "%s: %s" % (what, err.get("message")),
                           {"native_code": err.get("code"), "exception": err.get("exception"),
                            "details": json.loads(json.dumps(err.get("details"), default=str))})
    return doc


def _native_id(l: dict) -> str:
    return "%s:EQ:%s" % (l["exchange"], l["symbol"])


def project(_req: dict) -> dict:
    """Instrument master (pia.instrument_master.v1) from the scenario's cash listings; snapshots and prices arrive per request."""
    sc = lib.Scenario()
    inst = sc.json("instruments.json")
    rd = lib.run_dir(NAME)
    sector = {s["isin"]: s["sector"] for s in inst["securities"]}
    listings: dict = {}
    for snap in sorted(inst["snapshots"], key=lambda s: s["effective_date"]):
        for l in snap["listings"]:
            if l["segment"] == "CASH":
                listings[l["listing_id"]] = l
    rows, mapping = [], {}
    for lid, l in sorted(listings.items()):
        nid = _native_id(l)
        if nid in mapping:
            raise AdapterError("CONTRACT_MISMATCH", "two scenario listings map to native instrument %s" % nid)
        mapping[nid] = {"listing_id": lid, "isin": l["isin"], "symbol": l["symbol"], "exchange": l["exchange"]}
        rows.append({"instrument_id": nid, "exchange": l["exchange"], "segment": l["exchange"] + "_EQ", "instrument_type": "EQUITY", "symbol": l["symbol"],
                     "lot_size": l["lot_size"], "isin": l["isin"], "sector": sector.get(l["isin"], "Unclassified"), "asset_class": "Cash Equity",
                     "tick_size": lib.paise_to_inr(l["tick_paise"]), "aliases": []})
    ref = rd / "reference"
    ref.mkdir(exist_ok=True)
    (ref / "instruments.json").write_text(json.dumps({"schema_version": "pia.instrument_master.v1",
                                                      "source": "flagship:scenario:%s" % sc.manifest["scenario_id"],
                                                      "effective_date": sc.manifest["market_date"], "instruments": rows}, indent=1, sort_keys=True) + "\n")
    health_doc = _driver(["health"], rd, "health")
    projection = {"scenario_manifest_hash": sc.manifest_hash, "native_id_to_listing": mapping,
                  "listing_to_native": {m["listing_id"]: nid for nid, m in mapping.items()}, "native_mode": health_doc.get("mode"),
                  "input_files": {"reference/instruments.json": lib.file_sha256(ref / "instruments.json")}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _bad(msg: str) -> AdapterError:
    return AdapterError("INVALID_INPUT", msg)


def _paise(v) -> int:
    """Native 2-dp rupee string -> integer paise (None stays None)."""
    if v is None:
        return None
    return lib.inr_to_paise(format(v, "f") if isinstance(v, decimal.Decimal) else v)


def _units(v, what: str) -> int:
    d = decimal.Decimal(str(v))
    if d != d.to_integral_value():
        raise AdapterError("CONTRACT_MISMATCH", "native %s is not a whole number of units: %r" % (what, v))
    return int(d)


def _pct(v):
    return None if v is None else format(decimal.Decimal(str(v)), "f")


def analyze(req: dict) -> dict:
    extra = sorted(set(req) - {"as_of", "portfolios", "prices"})
    if extra:
        raise _bad("unsupported request field(s): %s" % ", ".join(extra))
    if not isinstance(req.get("as_of"), str):
        raise _bad("as_of (UTC, ending in Z) is required; the adapter never defaults to the wall clock")
    now = lib.parse_utc(req["as_of"])
    as_of = lib.format_utc(now)
    portfolios, prices = req.get("portfolios"), req.get("prices")
    if not isinstance(portfolios, list) or not portfolios:
        raise _bad("portfolios must be a non-empty list of PortfolioSnapshot/v1")
    if not isinstance(prices, list):
        raise _bad("prices must be a list of {listing_id, last_paise, as_of}")
    proj = _projection()
    l2n, n2l = proj["listing_to_native"], proj["native_id_to_listing"]
    rd = lib.run_dir(NAME)
    (rd / "work").mkdir(exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="analyze-", dir=str(rd / "work")))
    try:
        (tmp / "brokers").mkdir()
        (tmp / "market").mkdir()
        (tmp / "reference").mkdir()
        (tmp / "scenarios" / SCENARIO).mkdir(parents=True)
        shutil.copyfile(rd / "reference" / "instruments.json", tmp / "reference" / "instruments.json")
        if lib.file_sha256(tmp / "reference" / "instruments.json") != proj["input_files"]["reference/instruments.json"]:
            raise AdapterError("CONFLICT", "projected instrument master changed since `project`; re-run project")
        files, accounts, holding_src, adapter_gaps, workspaces = [], {}, {}, [], set()
        for i, p in enumerate(portfolios):
            w = "portfolios[%d]" % i
            if not isinstance(p, dict):
                raise _bad("%s must be an object" % w)
            try:
                lib.validate("platform.portfolio_snapshot/v1", p)
            except AdapterError as e:
                raise _bad("%s is not a valid PortfolioSnapshot/v1: %s" % (w, e.message))
            acct, broker = p["account_ref"], p["broker"]
            if acct in accounts:
                raise _bad("%s: account_ref %s appears twice" % (w, acct))
            if lib.parse_utc(p["as_of"]) > now:
                raise _bad("%s: snapshot as_of %s is later than the analysis as_of %s" % (w, p["as_of"], as_of))
            workspaces.add(p["workspace_id"])
            holdings = []
            for j, h in enumerate(p["holdings"]):
                hw = "%s.holdings[%d]" % (w, j)
                nid = l2n.get(h["listing_id"])
                if nid is None:
                    raise _bad("%s.listing_id %s is not a cash listing of the projected scenario" % (hw, h["listing_id"]))
                if h["quantity"] != h["free_quantity"] + h["pledged_quantity"]:
                    raise _bad("%s: quantity %d is not free_quantity + pledged_quantity (%d + %d)" % (hw, h["quantity"], h["free_quantity"], h["pledged_quantity"]))
                if h["cost_basis_available"] != (h["avg_cost_paise"] is not None):
                    raise _bad("%s: cost_basis_available disagrees with avg_cost_paise" % hw)
                hid = "%s|%s" % (acct, h["listing_id"])
                if hid in holding_src:
                    raise _bad("%s: listing appears twice in one account" % hw)
                holding_src[hid] = {"account_ref": acct, "listing_id": h["listing_id"]}
                m = n2l[nid]
                holdings.append({"holding_id": hid, "raw_instrument_id": nid, "symbol": m["symbol"], "venue": m["exchange"], "isin": h["isin"],
                                 "free_quantity": str(h["free_quantity"]), "pledged_quantity": str(h["pledged_quantity"]), "quantity_unit": "SHARES",
                                 "average_cost_inr": None if h["avg_cost_paise"] is None else lib.paise_to_inr(h["avg_cost_paise"])})
            if p["positions"]:
                adapter_gaps.append({"code": "POSITIONS_NOT_ANALYSED", "severity": "WARNING", "scope": acct, "origin": "adapter",
                                     "description": "%d cash-segment position(s) in the snapshot were not sent to the component, which models "
                                                    "derivative positions only." % len(p["positions"]),
                                     "impact": "Intraday or open cash positions are not part of the consolidated view."})
            cash = p["cash"]
            snap = {"schema_version": "pia.account_snapshot.v1", "snapshot_id": p["snapshot_id"], "broker": broker, "account_alias": acct,
                    "available": True, "status": "OK", "source": "flagship:%s" % p["source"]["component"],
                    "effective_date": (lib.parse_utc(p["as_of"]) + datetime.timedelta(hours=5, minutes=30)).date().isoformat(),
                    "as_of": p["as_of"], "observed_at": p["as_of"], "execution_mode": "fixture", "holdings": holdings, "positions": [],
                    "cash": None if cash["available_paise"] is None else
                    {"cash_id": acct + ":cash", "available_cash_inr": lib.paise_to_inr(cash["available_paise"]),
                     "utilized_margin_inr": lib.paise_to_inr(cash["reserved_paise"])}}
            rel = "brokers/%02d_%s.json" % (i, re.sub(r"[^A-Za-z0-9_.-]", "_", acct))
            (tmp / rel).write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n")
            files.append(rel)
            accounts["%s:%s" % (broker, acct)] = {"account_ref": acct, "broker": broker, "workspace_id": p["workspace_id"],
                                                  "input_complete": p["coverage"]["complete"], "input_missing": list(p["coverage"]["missing"]),
                                                  "cash_available_known": cash["available_paise"] is not None,
                                                  "positions_supplied": len(p["positions"])}
        if len(workspaces) != 1:
            raise AdapterError("DENIED", "portfolios from different workspaces are never consolidated together: %s" % ", ".join(sorted(workspaces)))
        quotes, seen = [], set()
        for i, q in enumerate(prices):
            w = "prices[%d]" % i
            if not isinstance(q, dict) or sorted(q) != ["as_of", "last_paise", "listing_id"]:
                raise _bad("%s must be exactly {listing_id, last_paise, as_of}" % w)
            nid = l2n.get(q["listing_id"]) if isinstance(q["listing_id"], str) else None
            if nid is None:
                raise _bad("%s.listing_id %r is not a cash listing of the projected scenario" % (w, q["listing_id"]))
            if nid in seen:
                raise _bad("%s: more than one price for %s" % (w, q["listing_id"]))
            seen.add(nid)
            if isinstance(q["last_paise"], bool) or not isinstance(q["last_paise"], int) or q["last_paise"] <= 0:
                raise _bad("%s.last_paise must be a positive integer" % w)
            if not isinstance(q["as_of"], str) or lib.parse_utc(q["as_of"]) > now:
                raise _bad("%s.as_of must be a UTC instant not later than the analysis as_of" % w)
            quotes.append({"instrument_id": nid, "isin": n2l[nid]["isin"], "last_price_inr": lib.paise_to_inr(q["last_paise"]), "bid_inr": None,
                           "ask_inr": None, "as_of": q["as_of"], "observed_at": q["as_of"]})
        (tmp / "market" / "quotes.json").write_text(json.dumps({"schema_version": "pia.quote_bundle.v1", "source": "flagship:prices", "quotes": quotes},
                                                               indent=1, sort_keys=True) + "\n")
        (tmp / "scenarios" / SCENARIO / "manifest.json").write_text(json.dumps(
            {"scenario": SCENARIO, "description": "flagship analyze request", "reference_now": as_of, "instruments_file": "reference/instruments.json",
             "quotes_file": "market/quotes.json", "snapshot_files": files}, indent=1, sort_keys=True) + "\n")
        inputs = {str(f.relative_to(tmp)): lib.file_sha256(f) for f in sorted(tmp.rglob("*")) if f.is_file()}
        report = _driver(["analyze", SCENARIO], tmp, "analyze")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    exp = report.get("exposure") or {}
    if report.get("schema_version") != "pia.portfolio_report.v1" or exp.get("schema_version") != "pia.exposure_breakdown.v1" \
            or report.get("execution_mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native report schema/mode: %r / %r / %r" % (
            report.get("schema_version"), exp.get("schema_version"), report.get("execution_mode")))
    # Compare instants, not strings: the component prints microseconds, the platform prints milliseconds.
    try:
        same_instant = lib.parse_utc(exp.get("as_of")) == lib.parse_utc(as_of)
    except AdapterError:
        same_instant = False
    if not same_instant:
        raise AdapterError("CONTRACT_MISMATCH", "native report is for %r, not the requested as_of" % exp.get("as_of"))

    def acct_ref(key: str) -> str:
        if key not in accounts:
            raise AdapterError("CONTRACT_MISMATCH", "native account key %r was not supplied in the request" % key)
        return accounts[key]["account_ref"]

    def listing(nid: str) -> str:
        if nid not in n2l:
            raise AdapterError("CONTRACT_MISMATCH", "native instrument id %r is not part of the projected scenario" % nid)
        return n2l[nid]["listing_id"]

    holdings = []
    for h in exp.get("holdings") or []:
        v = h.get("valuation") or {}
        if v.get("schema_version") != "pia.valuation.v1":
            raise AdapterError("CONTRACT_MISMATCH", "unexpected native valuation schema %r" % v.get("schema_version"))
        holdings.append({
            "isin": h["isin"], "symbol": h.get("primary_symbol"), "sector": h.get("sector"),
            "quantity": _units(h["total_quantity"], "total_quantity"), "free_quantity": _units(h["free_quantity"], "free_quantity"),
            "pledged_quantity": _units(h["pledged_quantity"], "pledged_quantity"),
            "known_cost_quantity": _units(h["known_cost_quantity"], "known_cost_quantity"),
            "unknown_cost_quantity": _units(h["unknown_cost_quantity"], "unknown_cost_quantity"),
            "cost_basis_complete": h["cost_basis_complete"], "weighted_avg_cost_paise": _paise(h.get("weighted_average_cost_inr")),
            "total_cost_basis_paise": _paise(h.get("total_cost_basis_inr")),
            "valuation": {"unit_price_paise": _paise(v.get("unit_price_inr")), "market_value_paise": _paise(v.get("market_value_inr")),
                          "free_market_value_paise": _paise(v.get("free_market_value_inr")),
                          "pledged_market_value_paise": _paise(v.get("pledged_market_value_inr")), "price_as_of": v.get("as_of"),
                          "price_basis": v.get("price_basis"), "age_seconds": v.get("age_seconds"), "stale": v.get("stale"),
                          "confidence": v.get("confidence"), "missing_reason": v.get("missing_reason")},
            "unrealized_pnl_paise": _paise(h.get("unrealized_pnl_inr")), "unrealized_pnl_pct": _pct(h.get("unrealized_pnl_pct")),
            "weight_of_equity_pct": _pct(h.get("weight_of_equity_pct")), "weight_of_net_worth_pct": _pct(h.get("weight_of_net_worth_pct")),
            "venues": list(h.get("venues") or []), "accounts": sorted(acct_ref(a) for a in h.get("accounts") or []),
            "lineage": sorted(({"account_ref": acct_ref(x["account_key"]), "broker": x["broker"], "listing_id": listing(x["raw_instrument_id"]),
                                "free_quantity": _units(x["free_quantity"], "lineage free"), "pledged_quantity": _units(x["pledged_quantity"], "lineage pledged"),
                                "quantity": _units(x["total_quantity"], "lineage total"), "avg_cost_paise": _paise(x.get("average_cost_inr"))}
                               for x in h.get("lineage") or []), key=lambda r: (r["account_ref"], r["listing_id"]))})
    overlap = [{"isin": o["isin"], "symbol": o.get("primary_symbol"), "account_count": o["account_count"],
                "accounts": sorted(acct_ref(a) for a in o["accounts"]), "venues": list(o.get("venues") or []),
                "total_quantity": _units(o["total_quantity"], "overlap total"), "total_market_value_paise": _paise(o.get("total_market_value_inr")),
                "per_account_quantities": {acct_ref(k): _units(q, "overlap quantity") for k, q in (o.get("per_account_quantities") or {}).items()},
                "per_account_weights_pct": {acct_ref(k): _pct(q) for k, q in (o.get("per_account_weights_pct") or {}).items()}}
               for o in exp.get("holdings_overlap") or []]
    pnl = exp.get("pnl_summary") or {}
    missing_cost = pnl.get("holdings_with_missing_cost", 0) + pnl.get("holdings_with_partial_cost", 0)
    unvalued = [h["isin"] for h in holdings if h["valuation"]["market_value_paise"] is None]
    pnl_complete = missing_cost == 0 and not unvalued
    totals = {"equity_holdings_paise": _paise(exp.get("total_equity_holdings_inr")), "free_equity_paise": _paise(exp.get("total_free_equity_inr")),
              "pledged_equity_paise": _paise(exp.get("total_pledged_equity_inr")), "available_cash_paise": _paise(exp.get("total_available_cash_inr")),
              "cash_and_equity_paise": _paise(exp.get("total_cash_and_equity_inr")), "pledged_ratio_of_equity_pct": _pct(exp.get("pledged_ratio_of_equity_pct")),
              "known_cost_basis_paise": _paise(pnl.get("known_cost_basis_inr")), "known_cost_market_value_paise": _paise(pnl.get("known_cost_market_value_inr")),
              "known_unrealized_pnl_paise": _paise(pnl.get("known_unrealized_pnl_inr")), "known_unrealized_pnl_pct": _pct(pnl.get("known_unrealized_pnl_pct")),
              # the whole-portfolio P&L is only stated when every holding has a cost basis and a valuation
              "unrealized_pnl_paise": _paise(pnl.get("known_unrealized_pnl_inr")) if pnl_complete else None,
              "pnl_complete": pnl_complete, "pnl_status": "COMPLETE" if pnl_complete else "PARTIAL",
              "holdings_with_known_cost": pnl.get("holdings_with_known_cost"), "holdings_with_missing_cost": pnl.get("holdings_with_missing_cost"),
              "holdings_with_partial_cost": pnl.get("holdings_with_partial_cost"), "missing_cost_basis_isins": list(pnl.get("missing_cost_basis_isins") or []),
              "unvalued_isins": unvalued, "pnl_value_coverage_pct": _pct(pnl.get("pnl_value_coverage_pct"))}
    cov_accounts = []
    for a in exp.get("account_coverage") or []:
        meta = accounts[a["account_key"]] if a["account_key"] in accounts else None
        if meta is None:
            raise AdapterError("CONTRACT_MISMATCH", "native coverage names an account that was not supplied: %r" % a["account_key"])
        cov_accounts.append({"account_ref": meta["account_ref"], "broker": a["broker"], "status": a["status"], "error_code": a.get("error_code"),
                             "snapshot_as_of": a.get("snapshot_as_of"), "snapshot_stale": a.get("snapshot_stale"),
                             "holdings_count": a.get("holdings_count"), "has_cash": a.get("has_cash"),
                             "input_complete": meta["input_complete"], "input_missing": meta["input_missing"]})
    if sorted(a["account_ref"] for a in cov_accounts) != sorted(m["account_ref"] for m in accounts.values()):
        raise AdapterError("CONTRACT_MISMATCH", "native coverage does not list exactly the supplied accounts")
    missing = sorted(["%s:%s" % (m["account_ref"], x) for m in accounts.values() for x in m["input_missing"]]
                     + ["%s:positions_not_analysed" % m["account_ref"] for m in accounts.values() if m["positions_supplied"]]
                     + ["%s:cash_available_unknown" % m["account_ref"] for m in accounts.values() if not m["cash_available_known"]]
                     # the component's overall status stays COMPLETE when an account is only PARTIAL (for example a stale snapshot)
                     + ["%s:snapshot_stale" % a["account_ref"] for a in cov_accounts if a["snapshot_stale"]]
                     + ["%s:account_status_%s" % (a["account_ref"], str(a["status"]).lower()) for a in cov_accounts
                        if a["status"] != "COMPLETE" and not a["snapshot_stale"]])
    gaps = [{"code": g["code"], "severity": g["severity"], "scope": g.get("scope"), "origin": "native", "description": g.get("description"),
             "impact": g.get("impact")} for g in exp.get("data_gaps") or []] + adapter_gaps
    for g in gaps:   # native scopes use account keys / native instrument ids; add the canonical reference where one exists
        s = g.get("scope") or ""
        g["account_ref"] = next((m["account_ref"] for k, m in accounts.items() if k in s or s == m["account_ref"]), None)
    coverage = {"status": exp["coverage_status"], "expected_accounts": exp["expected_accounts"], "available_accounts": exp["available_accounts"],
                "complete": exp["coverage_status"] == "COMPLETE" and not missing, "missing": missing, "accounts": cov_accounts,
                "quote_stale_seconds": QUOTE_STALE_SECONDS, "snapshot_stale_seconds": SNAPSHOT_STALE_SECONDS}
    expl = report.get("explanation") or {}
    result = {"as_of": as_of, "workspace_id": sorted(workspaces)[0], "holdings": holdings, "overlap": overlap, "totals": totals, "coverage": coverage,
              "data_gaps": gaps,
              "risk_signals": [{"signal_id": s.get("signal_id"), "category": s.get("category"), "severity": s.get("severity"), "message": s.get("message"),
                                "metric_value": s.get("metric_value"), "threshold": s.get("threshold")} for s in exp.get("risk_signals") or []],
              "native": {"schema_version": report["schema_version"], "exposure_schema_version": exp["schema_version"],
                         "explanation_provider": expl.get("provider"), "explanation_grounded": expl.get("grounded_verified"),
                         "explanation_headline": expl.get("headline")}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(inputs), "seed": None, "native_schema": report["schema_version"],
                         "result_hash": canon.hash_value(result), "temporal_splits": [{"name": "as_of_cutoff", "end": as_of}],
                         "wall_clock_fields_excluded": WALL_CLOCK_FIELDS},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    h = _driver(["health"], lib.run_dir(NAME), "health")
    ok = h.get("status") == "ok" and h.get("mode") == "fixture" and h.get("read_only") is True and \
        lib.file_sha256(lib.run_dir(NAME) / "reference" / "instruments.json") == proj["input_files"]["reference/instruments.json"]
    return {"status": "ok" if ok else "degraded", "native": {"status": h.get("status"), "mode": h.get("mode"), "read_only": h.get("read_only")}}


def capabilities(_req: dict) -> dict:
    h = _driver(["health"], lib.run_dir(NAME), "health")
    matrix = h.get("broker_capability_matrix") or {}
    return {"reads": ["analyze"], "writes": [],
            "native": {"read_only": h.get("read_only"), "brokers": sorted(matrix), "quote_stale_seconds": QUOTE_STALE_SECONDS,
                       "snapshot_stale_seconds": SNAPSHOT_STALE_SECONDS, "explanation_provider": "deterministic", "language_model": None,
                       "valuation_rule": "one quote per ISIN, NSE preferred"}}


def selftest(_req: dict) -> dict:
    sc = lib.Scenario()
    a = next(x for x in sc.json("accounts.json")["accounts"] if x["account_ref"] == "acct_dhan_main")
    snap = {"schema_version": "platform.portfolio_snapshot/v1", "snapshot_id": "snap_selftest", "mode": "fixture", "workspace_id": a["workspace_id"],
            "account_ref": a["account_ref"], "broker": a["broker"], "as_of": sc.clock_start,
            "cash": {"available_paise": a["opening_cash_paise"], "reserved_paise": 0},
            "holdings": [{k: h[k] for k in ("listing_id", "isin", "quantity", "free_quantity", "pledged_quantity", "avg_cost_paise", "cost_basis_available")}
                         for h in a["holdings"]],
            "positions": [], "coverage": {"complete": True, "missing": []},
            "source": {"component": "scenario", "broker": a["broker"], "native_schema": None}, "data_rights": "synthetic"}
    h = a["holdings"][0]
    r = analyze({"as_of": sc.clock_start, "portfolios": [snap], "prices": [{"listing_id": h["listing_id"], "last_paise": 12345, "as_of": sc.clock_start}]})
    return {"holdings": len(r["result"]["holdings"]), "equity_holdings_paise": r["result"]["totals"]["equity_holdings_paise"],
            "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest, "analyze": analyze},
             NATIVE, "adapter.portfolio-intelligence-agent/v1")

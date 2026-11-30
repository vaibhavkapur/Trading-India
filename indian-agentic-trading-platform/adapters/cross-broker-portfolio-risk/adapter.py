#!/usr/bin/env python3
"""Adapter: cross-broker-portfolio-risk (#29) — consolidated exposure, concentration and limit states.

The component only reads scenario files from a fixture root and has no hypothetical-order input. Each
`assess` call therefore builds a private fixture root from the request (one broker snapshot per
PortfolioSnapshot/v1, an instrument master, a quote set and a sector map), with a `pre-trade` manifest
and, when a hypothetical order is given, a `post-trade` manifest whose target-account snapshot carries
the order as a cash position line. Both are run in one driver process in the component's isolated
environment and the limit states are diffed. Read-only: the component has no write path.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError  # noqa: E402
from platform_contracts import canon  # noqa: E402

NAME = "cross-broker-portfolio-risk"
NATIVE = ["cbpr.risk_report.v1", "cbpr.scenario_manifest.v1", "cbpr.broker_snapshot.v1", "cbpr.instrument_master.v1", "cbpr.quote_set.v1",
          "cbpr.sector_map.v1", "cbpr.risk_config.v1", "cbpr.stress_library.v1"]
RUNTIME_DEPS = ("annotated-doc", "annotated-types", "anyio", "click", "exceptiongroup", "fastapi", "h11", "idna", "numpy", "polars",
                "polars-runtime-32", "pydantic", "pydantic_core", "starlette", "stress-testing-platform", "typing-inspection",
                "typing_extensions", "uvicorn")
NATIVE_CODES = {"INVALID_INPUT": "INVALID_INPUT", "UNSUPPORTED_SCHEMA_VERSION": "CONTRACT_MISMATCH", "CAPABILITY_MISSING": "UNSUPPORTED",
                "STALE_INPUT": "STALE", "PERMISSION_DENIED": "DENIED", "SOURCE_UNAVAILABLE": "UNAVAILABLE", "CONFIG_INVALID": "NATIVE_ERROR",
                "INTERNAL_INCONSISTENCY": "NATIVE_ERROR"}
LISTING_RE = re.compile(r"^([a-z][a-z0-9_]*):(NSE|BSE):(CASH|FO):([A-Z0-9]{1,6}):([A-Z0-9][A-Z0-9._-]{0,63})$")
NATIVE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9:._-]{2,63}$")
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
CONCENTRATION = "max_single_name_concentration"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _python() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    lock = [ln.strip() for ln in (src / "requirements.lock").read_text("utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    name = lambda ln: re.split(r"==| @ ", ln)[0]  # noqa: E731
    reqs = sorted(ln for ln in lock if name(ln) in RUNTIME_DEPS)
    missing = set(RUNTIME_DEPS) - {name(r) for r in reqs}
    if missing:
        raise AdapterError("CONTRACT_MISMATCH", "requirements.lock no longer pins: %s" % ", ".join(sorted(missing)))
    py = lib.make_venv(NAME, (3, 9), reqs)
    ver = lib.run([py, "-c", "import sys, pydantic, numpy, polars; print('%d.%d.%d' % sys.version_info[:3], pydantic.VERSION, numpy.__version__, polars.__version__)"],
                  timeout=120).stdout.decode().split()
    return {"python": str(py), "python_version": ver[0], "pydantic": ver[1], "numpy": ver[2], "polars": ver[3], "requirements": reqs}


# ----------------------------------------------------------------------------- projection (risk config)

def project(_req: dict) -> dict:
    sc = lib.Scenario()
    risk = sc.json("policy.json")["risk"]
    rd = lib.run_dir(NAME)
    cfg_dir = rd / "config"
    cfg_dir.mkdir(exist_ok=True)
    default_path = _src() / "config" / "risk-config.v1.json"
    stress_path = _src() / "config" / "stress-scenarios.v1.json"
    if not default_path.exists():
        raise AdapterError("NOT_BUILT", "component source copy missing (run the `build` op)")
    default = json.loads(default_path.read_text("utf-8"))
    if default.get("schema_version") != "cbpr.risk_config.v1":
        raise AdapterError("CONTRACT_MISMATCH", "component risk config is %r, expected cbpr.risk_config.v1" % default.get("schema_version"))
    bps = risk["max_single_name_concentration_bps"]
    quote_ms = risk["max_quote_age_ms"]
    quote_s = max(1, -(-quote_ms // 1000))
    config = {
        "schema_version": "cbpr.risk_config.v1", "config_id": "flagship-%s" % risk["revision"], "base_currency": "INR",
        "valuation": dict(default["valuation"], quote_stale_after_seconds=quote_s),
        "limits": {"max_underlying_share": "%d.%04d" % (bps // 10000, bps % 10000)},
        "historical": dict(default["historical"], enabled=False),
        "input_bounds": default["input_bounds"]}
    (cfg_dir / "risk-config.v1.json").write_text(json.dumps(config, indent=1, sort_keys=True) + "\n")
    (cfg_dir / "stress-scenarios.v1.json").write_bytes(stress_path.read_bytes())
    expressed = [{"policy": "risk.max_single_name_concentration_bps", "value": bps, "native": "limits.max_underlying_share = %s" % config["limits"]["max_underlying_share"],
                  "note": "native share = |net exposure of the ISIN| / sum of |net exposure| over all ISINs, across every supplied account (not per account)"},
                 {"policy": "risk.max_quote_age_ms", "value": quote_ms, "native": "valuation.quote_stale_after_seconds = %d" % quote_s,
                  "note": "whole seconds; a stale price is flagged (freshness.stale_price_positions) but the position is still valued and limits are not made INDETERMINATE"}]
    not_expressed = [
        {"policy": "risk.max_account_gross_exposure_paise", "why": "native max_gross_notional is one portfolio-wide figure; there is no per-account limit. Per-account gross is reported in by_account for the coordinator to compare."},
        {"policy": "risk.max_order_notional_paise", "why": "no order concept"},
        {"policy": "risk.max_daily_turnover_paise", "why": "no turnover or trade history"},
        {"policy": "risk.max_open_orders_per_account", "why": "no order concept"},
        {"policy": "risk.max_order_quantity", "why": "no order concept"},
        {"policy": "risk.limit_price_band_bps", "why": "no order price; a hypothetical order is valued at the supplied last price"},
        {"policy": "risk.short_selling / risk.leverage", "why": "no cash or margin model; a net short shows as negative net_units in by_security"},
        {"policy": "risk.allowed_order_types / allowed_products / allowed_tif / proposal_ttl_seconds / fee_ceiling_buffer_bps", "why": "not risk-engine concepts"}]
    component_defaults = [{"native": "valuation.snapshot_stale_after_seconds = %d" % config["valuation"]["snapshot_stale_after_seconds"], "why": "policy.json has no portfolio snapshot age threshold; component default kept"},
                          {"native": "limits.max_gross_notional / max_abs_net_delta_exposure / max_sector_share / max_stress_loss: unset", "why": "policy.json has no corresponding threshold"},
                          {"native": "historical.enabled = false", "why": "no price history is supplied per call"}]
    projection = {"scenario_manifest_hash": sc.manifest_hash, "risk_revision": risk["revision"], "config_id": config["config_id"],
                  "thresholds_expressed": expressed, "thresholds_not_expressed": not_expressed, "component_defaults_kept": component_defaults,
                  "id_mapping": {"instrument_id": "listing_id with the namespace upper-cased (reversed by lower-casing the first segment)",
                                 "account_alias": "account_ref with '_' replaced by '-' (the per-call mapping is returned under native.id_mapping)",
                                 "economic_key": "EQ:<ISIN>"},
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(cfg_dir.glob("*.json"))}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- native call

def _drive(payload: dict, fixture_root: pathlib.Path) -> dict:
    _projection()
    rd = lib.run_dir(NAME)
    if not _python().exists():
        raise AdapterError("NOT_BUILT", "isolated Python environment missing (run the `build` op)")
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "CBPR_FIXTURE_ROOT": str(fixture_root),
                         "CBPR_CONFIG_PATH": str(rd / "config" / "risk-config.v1.json"),
                         "CBPR_STRESS_LIBRARY_PATH": str(rd / "config" / "stress-scenarios.v1.json"),
                         "CBPR_LOG_LEVEL": "ERROR", "PYTHONNOUSERSITE": "1"})
    last = lib.drive([_python(), str(pathlib.Path(__file__).with_name("cbpr_driver.py"))], env, payload, timeout=60)
    try:
        out = json.loads(last, parse_float=lambda s: s)     # a native float would be carried as its printed decimal string
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "risk engine driver printed no JSON", {"stdout": last[-800:]})
    if not out.get("ok"):
        err = out.get("error") or {}
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), err.get("message") or "risk engine error",
                           {"native_code": err.get("code"), "details": err.get("details")})
    return out["result"]


# ----------------------------------------------------------------------------- id mapping

def _native_instrument(listing_id: str) -> str:
    m = LISTING_RE.match(listing_id) if isinstance(listing_id, str) else None
    if not m:
        raise AdapterError("INVALID_INPUT", "not a listing id: %r" % (listing_id,))
    if m.group(3) != "CASH":
        raise AdapterError("UNSUPPORTED", "only CASH listings are mapped into the risk engine (got %s)" % listing_id)
    native = m.group(1).upper() + listing_id[len(m.group(1)):]
    if not NATIVE_ID_RE.match(native) or _listing_of(native) != listing_id:
        raise AdapterError("UNSUPPORTED", "listing %s cannot be mapped reversibly onto the native instrument-id charset" % listing_id)
    return native


def _listing_of(native_id: str) -> str:
    head, _, rest = native_id.partition(":")
    return head.lower() + ":" + rest


def _alias(account_ref: str) -> str:
    alias = account_ref.replace("_", "-") if isinstance(account_ref, str) else ""
    if not ALIAS_RE.match(alias) or "-" in account_ref:
        raise AdapterError("UNSUPPORTED", "account_ref %r cannot be mapped onto the native account alias charset [a-z0-9-]{3,32}" % (account_ref,))
    return alias


def _int(v, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise AdapterError("INVALID_INPUT", "%s must be an integer, got %r" % (what, v))
    return v


# ----------------------------------------------------------------------------- assess

def assess(req: dict) -> dict:
    as_of = req.get("as_of")
    if not isinstance(as_of, str):
        raise AdapterError("INVALID_INPUT", "as_of is required")
    lib.parse_utc(as_of)
    portfolios, prices, sectors = req.get("portfolios"), req.get("prices"), req.get("sectors")
    hypo = req.get("hypothetical_order")
    if not isinstance(portfolios, list) or not isinstance(prices, list) or not isinstance(sectors, dict):
        raise AdapterError("INVALID_INPUT", "portfolios (list), prices (list) and sectors (object) are required")
    proj = _projection()
    sc = lib.Scenario()
    scenario_accounts = {a["account_ref"]: a for a in sc.json("accounts.json")["accounts"]}
    scenario_grants = {g["account_ref"]: g for g in sc.json("accounts.json")["grants"]}
    market_date = lib.parse_utc(as_of).astimezone(IST).date().isoformat()
    scenario_listings = {l["listing_id"]: l for l in sc.listings(market_date)}

    by_ref: dict = {}
    for p in portfolios:
        if not isinstance(p, dict) or p.get("schema_version") != "platform.portfolio_snapshot/v1":
            raise AdapterError("INVALID_INPUT", "portfolios must be platform.portfolio_snapshot/v1 documents")
        try:
            lib.validate("platform.portfolio_snapshot/v1", p)
        except AdapterError as e:
            raise AdapterError("INVALID_INPUT", "portfolio snapshot is not a valid platform.portfolio_snapshot/v1: %s" % e.message)
        if p["mode"] != lib.mode():
            raise AdapterError("DENIED", "portfolio snapshot %s is in mode %s; the adapter runs in %s" % (p["snapshot_id"], p["mode"], lib.mode()))
        if p["account_ref"] in by_ref:
            raise AdapterError("INVALID_INPUT", "more than one portfolio snapshot for %s" % p["account_ref"])
        by_ref[p["account_ref"]] = p

    # Expected accounts: explicit, else every scenario account of the supplied workspaces whose grant is not revoked at as_of.
    expected = req.get("expected_account_refs")
    if expected is None:
        workspaces = {p["workspace_id"] for p in portfolios}
        expected = [ref for ref, a in scenario_accounts.items() if a["workspace_id"] in workspaces
                    and not ((scenario_grants.get(ref) or {}).get("revoked_at") and scenario_grants[ref]["revoked_at"] <= as_of)]
    elif not isinstance(expected, list) or not all(isinstance(r, str) for r in expected):
        raise AdapterError("INVALID_INPUT", "expected_account_refs must be a list of account refs")
    expected = sorted(set(expected) | set(by_ref))
    if not expected:
        raise AdapterError("INVALID_INPUT", "no portfolios and no expected accounts: nothing to assess")
    brokers = {}
    for ref in expected:
        if ref in by_ref:
            brokers[ref] = by_ref[ref]["broker"]
        elif ref in scenario_accounts:
            brokers[ref] = scenario_accounts[ref]["broker"]
        else:
            raise AdapterError("INVALID_INPUT", "expected account %r has no snapshot and is not a scenario account (broker unknown)" % ref)
    alias_of = {ref: _alias(ref) for ref in expected}
    ref_of = {"%s:%s" % (brokers[ref], alias): ref for ref, alias in alias_of.items()}
    if len(ref_of) != len(expected):
        raise AdapterError("UNSUPPORTED", "two account refs map to the same native alias")

    # Instrument master: ISIN from the request's holdings first, else from the scenario listing. An unresolvable
    # listing is left out, so the engine rejects the position as UNKNOWN_INSTRUMENT and the result is PARTIAL.
    isin_of: dict = {}
    cost: dict = {}      # isin -> [sum paise or None, rows]
    for p in portfolios:
        for h in p["holdings"]:
            lid = h["listing_id"]
            isin = h["isin"] or (scenario_listings.get(lid) or {}).get("isin")
            if isin and isin_of.setdefault(lid, isin) != isin:
                raise AdapterError("INVALID_INPUT", "listing %s is reported with two different ISINs" % lid)
            if isin:
                agg = cost.setdefault(isin, {"paise": 0, "complete": True, "rows": 0})
                agg["rows"] += 1
                if h["avg_cost_paise"] is None or not h["cost_basis_available"]:
                    agg["complete"] = False          # unknown stays unknown; it is never counted as zero cost
                else:
                    agg["paise"] += h["quantity"] * h["avg_cost_paise"]
    referenced = set()
    for p in portfolios:
        referenced.update(h["listing_id"] for h in p["holdings"])
        referenced.update(x["listing_id"] for x in p["positions"])
    price_rows = {}
    for row in prices:
        if not isinstance(row, dict) or not isinstance(row.get("listing_id"), str) or not isinstance(row.get("as_of"), str):
            raise AdapterError("INVALID_INPUT", "prices rows must be {listing_id, last_paise, as_of}")
        if row["listing_id"] in price_rows:
            raise AdapterError("INVALID_INPUT", "more than one price for %s" % row["listing_id"])
        lib.parse_utc(row["as_of"])
        if row.get("last_paise") is not None:
            _int(row["last_paise"], "prices.last_paise")
        price_rows[row["listing_id"]] = row
    referenced.update(price_rows)
    if hypo is not None:
        if not isinstance(hypo, dict) or hypo.get("side") not in ("BUY", "SELL"):
            raise AdapterError("INVALID_INPUT", "hypothetical_order must be {account_ref, listing_id, side, quantity, limit_paise}")
        if _int(hypo.get("quantity"), "hypothetical_order.quantity") <= 0:
            raise AdapterError("INVALID_INPUT", "hypothetical_order.quantity must be positive")
        if hypo.get("account_ref") not in by_ref:
            raise AdapterError("INVALID_INPUT", "hypothetical_order.account_ref %r has no portfolio snapshot in the request" % (hypo.get("account_ref"),))
        if "positions" in by_ref[hypo["account_ref"]]["coverage"]["missing"]:
            raise AdapterError("UNSUPPORTED", "account %s has no positions coverage; a hypothetical order cannot be folded into unknown positions" % hypo["account_ref"])
        referenced.add(hypo.get("listing_id"))
    instruments, unresolved = [], []
    native_of = {}
    for lid in sorted(referenced, key=str):
        nid = _native_instrument(lid)
        native_of[lid] = nid
        listing = scenario_listings.get(lid)
        isin = isin_of.get(lid) or (listing or {}).get("isin")
        if not isin:
            unresolved.append(lid)
            continue
        isin_of[lid] = isin
        m = LISTING_RE.match(lid)
        inst = {"instrument_id": nid, "exchange": m.group(2), "segment": m.group(2) + "_EQ", "instrument_type": "EQUITY", "symbol": m.group(5),
                "lot_size": 1, "isin": isin, "series": m.group(4)}      # lot_size is the valuation multiplier (1 for cash), not the market lot
        if listing:
            inst["tick_size"] = lib.paise_to_inr(listing["tick_paise"])
        instruments.append(inst)
    known = {i["instrument_id"] for i in instruments}

    quotes = []
    for lid, row in sorted(price_rows.items()):
        if native_of[lid] not in known:
            continue
        q = {"instrument_id": native_of[lid], "receive_ts": row["as_of"], "source": "flagship:prices"}
        if row.get("last_paise") is not None:
            q["last"] = lib.paise_to_inr(row["last_paise"]) if row["last_paise"] > 0 else str(row["last_paise"])
        quotes.append(q)

    def snapshot(p: dict, extra: dict) -> dict:
        missing = set(p["coverage"]["missing"])
        scope = [s for s in ("holdings", "positions") if s not in missing]
        holdings: dict = {}
        for h in p["holdings"]:
            if h["quantity"] != h["free_quantity"] + h["pledged_quantity"]:
                raise AdapterError("UNSUPPORTED", "%s %s: quantity %d is not free + pledged (%d + %d); the engine only knows free and pledged holdings"
                                   % (p["account_ref"], h["listing_id"], h["quantity"], h["free_quantity"], h["pledged_quantity"]))
            row = holdings.setdefault(native_of[h["listing_id"]], {"instrument_id": native_of[h["listing_id"]], "free_quantity": 0, "pledged_quantity": 0})
            row["free_quantity"] += h["free_quantity"]
            row["pledged_quantity"] += h["pledged_quantity"]
        net: dict = {}
        for x in p["positions"]:
            net[native_of[x["listing_id"]]] = net.get(native_of[x["listing_id"]], 0) + x["net_quantity"]
        for nid, q in extra.items():
            net[nid] = net.get(nid, 0) + q
        if (holdings and "holdings" not in scope) or (p["positions"] and "positions" not in scope):
            raise AdapterError("INVALID_INPUT", "%s lists rows for a section its coverage reports as missing" % p["account_ref"])
        return {"schema_version": "cbpr.broker_snapshot.v1", "snapshot_id": p["snapshot_id"], "broker": p["broker"], "account_alias": alias_of[p["account_ref"]],
                "mode": "fixture", "source": "flagship:%s" % p["source"]["component"], "as_of": p["as_of"], "ingested_at": p["as_of"],
                "status": "OK", "scope": scope, "partial": False,
                "holdings": [holdings[k] for k in sorted(holdings)],
                "positions": [{"instrument_id": k, "quantity": net[k], "quantity_unit": "UNITS"} for k in sorted(net)]}

    key = canon.hash_value(req).split(":")[1][:20]
    root = lib.run_dir(NAME) / "calls" / key
    scenarios = ["pre-trade"] + (["post-trade"] if hypo is not None else [])
    files: dict = {
        "reference/instruments.v1.json": {"schema_version": "cbpr.instrument_master.v1", "source": "flagship:request+scenario", "effective_date": market_date,
                                          "ingested_at": as_of, "instruments": instruments},
        "market/quotes.v1.json": {"schema_version": "cbpr.quote_set.v1", "source": "flagship:prices", "ingested_at": as_of, "quotes": quotes},
        "reference/sectors.v1.json": {"schema_version": "cbpr.sector_map.v1", "source": "flagship:sectors", "effective_date": market_date,
                                      "sectors": {"EQ:" + isin: sector for isin, sector in sorted(sectors.items())}}}
    for sid in scenarios:
        accounts = []
        for ref in expected:
            rel = "brokers/%s.%s.v1.json" % (alias_of[ref], sid)
            accounts.append({"broker": brokers[ref], "account_alias": alias_of[ref], "snapshot": rel})
            if ref in by_ref:
                extra = {}
                if sid == "post-trade" and hypo["account_ref"] == ref:
                    extra[native_of[hypo["listing_id"]]] = hypo["quantity"] if hypo["side"] == "BUY" else -hypo["quantity"]
                files[rel] = snapshot(by_ref[ref], extra)
        files["scenarios/%s/manifest.json" % sid] = {
            "schema_version": "cbpr.scenario_manifest.v1", "scenario_id": sid, "description": "Flagship %s assessment at %s" % (sid, as_of),
            "mode": "fixture", "valuation_time": as_of, "accounts": accounts, "instruments": "reference/instruments.v1.json",
            "quotes": "market/quotes.v1.json", "sectors": "reference/sectors.v1.json"}
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for stale in list(root.rglob("*.json")):
            stale.unlink()
        for rel, doc in files.items():
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        reports = _drive({"op": "run", "scenarios": scenarios}, root)["reports"]

    def view(report: dict) -> dict:
        if report.get("schema_version") != "cbpr.risk_report.v1":
            raise AdapterError("CONTRACT_MISMATCH", "native report is %r, adapter is written for cbpr.risk_report.v1" % report.get("schema_version"))
        # Compare instants, not strings: the component prints microseconds, the platform prints milliseconds.
        try:
            same_instant = lib.parse_utc(report.get("valuation_time")) == lib.parse_utc(as_of)
        except AdapterError:
            same_instant = False
        if not same_instant or report["config"]["config_id"] != proj["config_id"]:
            raise AdapterError("CONTRACT_MISMATCH", "native report was not produced at as_of with the projected config",
                               {"valuation_time": report.get("valuation_time"), "config": report.get("config")})

        def ref(broker_alias: str) -> str:
            if broker_alias not in ref_of:
                raise AdapterError("CONTRACT_MISMATCH", "native account %r is not in the id mapping" % broker_alias)
            return ref_of[broker_alias]

        def listing(native_id: str) -> str:
            lid = _listing_of(native_id)
            if native_of.get(lid) != native_id:
                raise AdapterError("CONTRACT_MISMATCH", "native instrument %r is not in the id mapping" % native_id)
            return lid

        exp = report["exposure"]
        shares = {u["underlying_key"]: u for u in exp["by_underlying"]}
        per_isin: dict = {}
        unvalued = []
        for pos in report["positions"]:
            lid = listing(pos["instrument_id"])
            if not pos["valued"]:
                unvalued.append({"account_ref": ref("%s:%s" % (pos["broker"], pos["account_alias"])), "listing_id": lid, "kind": pos["kind"],
                                 "units": int(pos["units"]), "reasons": pos["exclusion_reasons"]})
                continue
            agg = per_isin.setdefault(pos["economic_key"], {"listings": set(), "pledged_units": 0, "pledged_paise": 0, "hypothetical_units": 0})
            agg["listings"].add(lid)
            if pos["kind"] == "PLEDGED_COLLATERAL":
                agg["pledged_units"] += int(pos["units"])
                agg["pledged_paise"] += lib.inr_to_paise(pos["notional"])
        by_security = []
        for g in exp["contract_groups"]:
            if not g["economic_key"].startswith("EQ:"):
                raise AdapterError("CONTRACT_MISMATCH", "unexpected native economic key %r" % g["economic_key"])
            isin = g["economic_key"][3:]
            u = shares.get(g["economic_key"]) or {}
            agg = per_isin.get(g["economic_key"], {"listings": set(), "pledged_units": 0, "pledged_paise": 0})
            c = cost.get(isin)
            by_security.append({
                "isin": isin, "listings": sorted(agg["listings"]), "sector": u.get("sector"), "net_units": int(g["net_units"]),
                "gross_exposure_paise": lib.inr_to_paise(g["notional"]["gross"]), "net_exposure_paise": lib.inr_to_paise(g["notional"]["net"]),
                "long_paise": lib.inr_to_paise(g["notional"]["long"]), "short_paise": lib.inr_to_paise(g["notional"]["short"]),
                "share_of_net_exposure": u.get("share_of_netted_delta"),
                "pledged_units": agg["pledged_units"], "pledged_exposure_paise": agg["pledged_paise"],
                "accounts": sorted(ref(a) for a in g["accounts"]),
                "holdings_cost_basis_paise": c["paise"] if c and c["complete"] else None,
                "holdings_cost_basis_available": bool(c and c["complete"]),
                "position_lines": g["notional"]["position_count"]})
        limits = []
        for chk in report["limits"]["checks"]:
            if chk["limit_id"] != "max_underlying_share" or not chk["scope"].startswith("underlying:EQ:"):
                raise AdapterError("CONTRACT_MISMATCH", "native limit %s/%s is not one the adapter configured" % (chk["limit_id"], chk["scope"]), chk)
            limits.append({"name": CONCENTRATION, "state": chk["status"], "scope": {"isin": chk["scope"][len("underlying:EQ:"):]},
                           "observed_share": chk["observed"], "threshold_share": chk["threshold"],
                           "threshold_bps": lib.Scenario().json("policy.json")["risk"]["max_single_name_concentration_bps"],
                           "evaluated_on_partial_data": chk["evaluated_on_partial_data"], "native_limit_id": chk["limit_id"]})
        by_account = [{"account_ref": ref(k), "gross_exposure_paise": lib.inr_to_paise(v["gross"]), "net_exposure_paise": lib.inr_to_paise(v["net"])}
                      for k, v in sorted(exp["notional_by_account"].items())]
        comp = report["completeness"]
        missing = []
        for acct in report["accounts"]:
            r = ref("%s:%s" % (acct["broker"], acct["account_alias"]))
            if acct["status"] == "MISSING":
                missing.append("%s: snapshot (%s) %s" % (r, ",".join(acct["reasons"]), acct["detail"]))
            elif acct["status"] != "COMPLETE":
                for section in ("holdings", "positions"):
                    if section not in acct["sections_included"]:
                        missing.append("%s: %s" % (r, section))
                if set(acct["sections_included"]) == {"holdings", "positions"}:
                    missing.append("%s: %s %s" % (r, ",".join(acct["reasons"]), acct["detail"]))
        for rej in report["rejected_positions"]:
            missing.append("%s: %s %s rejected (%s)" % (ref("%s:%s" % (rej["broker"], rej["account_alias"])), rej.get("section"),
                                                        _listing_of(rej["instrument_id"]), rej.get("code")))
        for u in unvalued:
            missing.append("%s: %s not valued (%s)" % (u["account_ref"], u["listing_id"], ",".join(u["reasons"])))
        return {"completeness": comp["status"], "gross_exposure_paise": lib.inr_to_paise(exp["gross_notional"]),
                "net_exposure_paise": lib.inr_to_paise(exp["net_notional"]),
                "pledged_collateral_paise": lib.inr_to_paise(exp["pledged_collateral_value"]),
                "by_security": by_security, "by_account": by_account, "limits": limits, "unvalued_positions": unvalued,
                "freshness": {"stale_price_positions": report["freshness"]["stale_price_positions"], "stale_snapshots": report["freshness"]["stale_snapshots"],
                              "quote_stale_after_seconds": report["freshness"]["quote_stale_after_seconds"],
                              "snapshot_stale_after_seconds": report["freshness"]["snapshot_stale_after_seconds"]},
                "_missing": missing,
                "_native": {"report_id": report["report_id"], "engine_version": report["engine_version"], "completeness": comp,
                            "accounts": report["accounts"], "limits_summary": report["limits"]["summary"], "warnings": report["warnings"],
                            "rejected_positions": report["rejected_positions"], "config": report["config"],
                            "stress": [{"scenario_id": s["scenario_id"], "total_pnl": s["total_pnl"], "complete": s["complete"]} for s in report["stress"]["results"]]}}

    pre = view(reports["pre-trade"])
    post = view(reports["post-trade"]) if hypo is not None else None
    missing = list(pre.pop("_missing"))
    native = {"pre": pre.pop("_native"), "post": None, "call_dir": str(root.relative_to(lib.run_dir(NAME))),
              "id_mapping": {"accounts": {v: k for k, v in sorted(ref_of.items())}, "instruments": dict(sorted(native_of.items()))},
              "unresolved_listings": unresolved}
    new_breaches = []
    if post is not None:
        for m in post.pop("_missing"):
            if m not in missing:
                missing.append(m)
        native["post"] = post.pop("_native")
        was = {l["scope"]["isin"] for l in pre["limits"] if l["state"] == "BREACH"}
        new_breaches = [l for l in post["limits"] if l["state"] == "BREACH" and l["scope"]["isin"] not in was]
    complete = pre["completeness"] == "COMPLETE" and (post is None or post["completeness"] == "COMPLETE")
    if complete and missing:
        raise AdapterError("CONTRACT_MISMATCH", "native report is COMPLETE but lists missing coverage", {"missing": missing})
    for doc in (pre, post):
        if doc is not None:
            del doc["completeness"]
    return {"status": "COMPLETE" if complete else "PARTIAL", "as_of": as_of, "pre": pre, "post": post, "new_breaches": new_breaches,
            "coverage": {"complete": complete, "missing": missing, "expected_account_refs": expected},
            "hypothetical_order_valued_at": "supplied last price (the engine does not use the limit price)" if hypo is not None else None,
            "native": native}


# ----------------------------------------------------------------------------- required ops

def health(_req: dict) -> dict:
    proj = _projection()
    empty = lib.run_dir(NAME) / "calls" / "_health"
    (empty / "scenarios").mkdir(parents=True, exist_ok=True)
    res = _drive({"op": "health"}, empty)
    ok = res.get("mode") == "fixture" and res.get("config_id") == proj["config_id"] and res.get("write_capabilities") == []
    return {"status": "ok" if ok else "degraded", "native": res}


def capabilities(_req: dict) -> dict:
    proj = _projection()
    h = health({})["native"]
    return {"reads": ["assess"], "writes": [], "segments": ["CASH"],
            "limits": [CONCENTRATION], "thresholds_expressed": proj["thresholds_expressed"], "thresholds_not_expressed": proj["thresholds_not_expressed"],
            "native": {"limits": h["limits"], "write_capabilities": h["write_capabilities"], "engine_version": h["engine_version"]}}


def selftest(_req: dict) -> dict:
    sc = lib.Scenario()
    acct = next(a for a in sc.json("accounts.json")["accounts"] if a["account_ref"] == "acct_upstox_main")
    as_of = sc.clock_start
    snap = {"schema_version": "platform.portfolio_snapshot/v1", "snapshot_id": "pf_selftest", "mode": "fixture", "workspace_id": acct["workspace_id"],
            "account_ref": acct["account_ref"], "broker": acct["broker"], "as_of": as_of, "cash": {"available_paise": acct["opening_cash_paise"], "reserved_paise": 0},
            "holdings": [{k: h[k] for k in ("listing_id", "isin", "quantity", "free_quantity", "pledged_quantity", "avg_cost_paise", "cost_basis_available")}
                         for h in acct["holdings"][:1]],
            "positions": [], "coverage": {"complete": True, "missing": []},
            "source": {"component": "selftest", "broker": acct["broker"], "native_schema": None}, "data_rights": "synthetic"}
    h = snap["holdings"][0]
    r = assess({"as_of": as_of, "portfolios": [snap], "prices": [{"listing_id": h["listing_id"], "last_paise": 10000, "as_of": as_of}],
                "sectors": {h["isin"]: "Selftest"}, "expected_account_refs": [acct["account_ref"]]})
    return {"status": r["status"], "gross_exposure_paise": r["pre"]["gross_exposure_paise"], "expected_paise": h["quantity"] * 10000}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "assess": assess,
                    "selftest": selftest}, NATIVE, "adapter.cross-broker-portfolio-risk/v1")

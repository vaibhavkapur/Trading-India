import copy
import pathlib
import sys
from decimal import ROUND_HALF_EVEN, Decimal

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib, serve  # noqa: E402

C = "cross-broker-portfolio-risk"
AS_OF = "2026-11-27T03:45:12Z"
THREE = ["acct_zerodha_main", "acct_upstox_main", "acct_groww_main"]
FOUR = THREE + ["acct_dhan_main"]
FIXCO, DEMOBANK, DEMOSTEEL, DEMOTECH = "INE000F01003", "INE0DMB01017", "INE0DMS01011", "INE0DMT01019"
NSE_FIXCO = "fixture:NSE:CASH:EQ:FIXCO"


def accounts(sc) -> dict:
    return {a["account_ref"]: a for a in sc.json("accounts.json")["accounts"]}


def portfolio(sc, ref: str) -> dict:
    a = accounts(sc)[ref]
    missing = [] if a["positions_available"] else ["positions"]
    return {"schema_version": "platform.portfolio_snapshot/v1", "snapshot_id": "pf_" + ref, "mode": "fixture", "workspace_id": a["workspace_id"],
            "account_ref": ref, "broker": a["broker"], "as_of": sc.json("accounts.json")["as_of"],
            "cash": {"available_paise": a["opening_cash_paise"], "reserved_paise": 0},
            "holdings": [{k: h[k] for k in ("listing_id", "isin", "quantity", "free_quantity", "pledged_quantity", "avg_cost_paise", "cost_basis_available")}
                         for h in a["holdings"]],
            "positions": [], "coverage": {"complete": not missing, "missing": missing},
            "source": {"component": "multi-broker-mcp-gateway", "broker": a["broker"], "native_schema": None}, "data_rights": "synthetic"}


def price_table(sc, as_of=AS_OF) -> dict:
    """listing_id -> (last_paise, observed_at): latest zerodha-source quote of the scenario stream received by as_of."""
    out = {}
    for e in sc.jsonl("quotes.jsonl"):
        if e["event_type"] == "quote.observed" and e["source"]["broker"] == "zerodha" and e["received_at"] <= as_of:
            out[e["payload"]["listing_id"]] = (e["payload"]["last_paise"], e["occurred_at"])
    return out


def request(sc, refs, expected=None, hypo=None, as_of=AS_OF) -> dict:
    table = price_table(sc, as_of)
    held = sorted({h["listing_id"] for r in FOUR for h in accounts(sc)[r]["holdings"]})
    req = {"as_of": as_of, "portfolios": [portfolio(sc, r) for r in refs],
           "prices": [{"listing_id": l, "last_paise": table[l][0], "as_of": table[l][1]} for l in held],
           "sectors": {s["isin"]: s["sector"] for s in sc.json("instruments.json")["securities"]}}
    if expected is not None:
        req["expected_account_refs"] = expected
    if hypo is not None:
        req["hypothetical_order"] = hypo
    return req


def expected_exposure(sc, refs, extra=None) -> tuple:
    """(gross paise, {isin: paise}, {account: paise}) straight from accounts.json holdings x the price table."""
    table = price_table(sc)
    by_isin, by_acct = {}, {}
    for r in refs:
        for h in accounts(sc)[r]["holdings"]:
            v = h["quantity"] * table[h["listing_id"]][0]
            by_isin[h["isin"]] = by_isin.get(h["isin"], 0) + v
            by_acct[r] = by_acct.get(r, 0) + v
    for isin, v in (extra or {}).items():
        by_isin[isin] = by_isin.get(isin, 0) + v
    return sum(by_isin.values()), by_isin, by_acct


def share(part: int, whole: int) -> str:
    return str((Decimal(part) / Decimal(whole)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))


def sec(view: dict, isin: str) -> dict:
    return next(s for s in view["by_security"] if s["isin"] == isin)


class ContractTest(AdapterTestCase):
    component = C

    def test_persistent_driver_gives_the_same_assessment_as_a_fresh_process(self):
        # Inside the coordinator's worker the risk-engine driver stays alive and is pointed at a different fixture root
        # on every call; each assessment must equal what a fresh process computes for the same request.
        sc = self.scenario()
        three, four = request(sc, THREE, expected=THREE), request(sc, FOUR)
        served = serve(C, [("assess", three), ("assess", four), ("assess", three)])
        for req, got in zip((three, four, three), served):
            one = call(C, "assess", req)
            self.assertEqual(got["ok"], one["ok"], got.get("error") or one.get("error"))
            if one["ok"]:
                self.assertEqual((got["result"], got["evidence"]["output_hash"]), (one["result"], one["evidence"]["output_hash"]))
            else:
                self.assertEqual(got["error"]["code"], one["error"]["code"])
        self.assertEqual(served[0].get("result"), served[2].get("result"))

    def test_contract_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.cross-broker-portfolio-risk/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["config_id"]), ("ok", "fixture", "flagship-risk-fixture-2026-11-01"))
        self.assertEqual(h["native"]["limits"], {"max_gross_notional": None, "max_abs_net_delta_exposure": None, "max_underlying_share": "0.6000",
                                                 "max_sector_share": None, "max_stress_loss": None})
        self.assertEqual(h["native"]["quote_stale_after_seconds"], 5)
        caps = self.ok("capabilities")
        self.assertEqual((caps["writes"], caps["native"]["write_capabilities"]), ([], []))

    def test_projection_states_what_the_risk_config_can_express(self):
        p = self.ok("project")
        risk = self.scenario().json("policy.json")["risk"]
        self.assertEqual([(t["policy"], t["value"]) for t in p["thresholds_expressed"]],
                         [("risk.max_single_name_concentration_bps", risk["max_single_name_concentration_bps"]), ("risk.max_quote_age_ms", risk["max_quote_age_ms"])])
        self.assertIn("risk.max_account_gross_exposure_paise", [t["policy"] for t in p["thresholds_not_expressed"]])
        self.assertEqual(p["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(self.ok("project")["input_files"], p["input_files"])

    def test_assess_shape_and_units(self):
        r = self.ok("assess", request(self.scenario(), THREE, expected=THREE))
        self.assertEqual(sorted(r), ["as_of", "coverage", "hypothetical_order_valued_at", "native", "new_breaches", "post", "pre", "status"])
        self.assertEqual(sorted(r["pre"]), ["by_account", "by_security", "freshness", "gross_exposure_paise", "limits", "net_exposure_paise",
                                            "pledged_collateral_paise", "unvalued_positions"])
        self.assertIsNone(r["post"])
        self.assertEqual(r["new_breaches"], [])
        self.assertEqual(sorted(r["coverage"]), ["complete", "expected_account_refs", "missing"])
        for s in r["pre"]["by_security"]:
            self.assertIsInstance(s["gross_exposure_paise"], int)
            self.assertIsInstance(s["net_units"], int)
            self.assertRegex(s["share_of_net_exposure"], r"^0\.[0-9]{6}$")
        for l in r["pre"]["limits"]:
            self.assertEqual((l["name"], l["threshold_bps"], l["threshold_share"]), ("max_single_name_concentration", 6000, "0.6000"))
            self.assertIn(l["state"], ("OK", "BREACH", "INDETERMINATE"))
        # the id mapping is explicit and reversible
        m = r["native"]["id_mapping"]
        self.assertEqual(m["instruments"][NSE_FIXCO], "FIXTURE:NSE:CASH:EQ:FIXCO")
        self.assertEqual(m["accounts"]["acct_zerodha_main"], "zerodha:acct-zerodha-main")
        for listing, native in m["instruments"].items():
            head, _, rest = native.partition(":")
            self.assertEqual(head.lower() + ":" + rest, listing)


class ScenarioTest(AdapterTestCase):
    component = C

    def test_gross_and_per_security_exposure_equal_holdings_times_prices(self):
        sc = self.scenario()
        r = self.ok("assess", request(sc, THREE, expected=THREE))
        gross, by_isin, by_acct = expected_exposure(sc, THREE)
        self.assertEqual((r["status"], r["coverage"]), ("COMPLETE", {"complete": True, "missing": [], "expected_account_refs": sorted(THREE)}))
        self.assertEqual(r["pre"]["gross_exposure_paise"], gross)
        self.assertEqual(r["pre"]["net_exposure_paise"], gross)
        self.assertEqual({s["isin"]: s["gross_exposure_paise"] for s in r["pre"]["by_security"]}, by_isin)
        self.assertEqual({a["account_ref"]: a["gross_exposure_paise"] for a in r["pre"]["by_account"]}, by_acct)
        self.assertEqual({s["isin"]: s["share_of_net_exposure"] for s in r["pre"]["by_security"]}, {i: share(v, gross) for i, v in by_isin.items()})
        self.assertEqual({l["scope"]["isin"]: (l["state"], l["observed_share"]) for l in r["pre"]["limits"]},
                         {i: ("OK", share(v, gross)) for i, v in by_isin.items()})         # every share is under 60 %
        self.assertTrue(all(v * 10000 <= 6000 * gross for v in by_isin.values()))
        self.assertEqual(r["pre"]["freshness"]["stale_price_positions"], 0)
        self.assertEqual({s["isin"]: s["sector"] for s in r["pre"]["by_security"]},
                         {FIXCO: "Industrials", DEMOBANK: "Financials", DEMOSTEEL: "Materials", DEMOTECH: "Technology"})

    def test_same_isin_on_nse_and_bse_is_one_security(self):
        sc = self.scenario()
        table = price_table(sc)
        r = self.ok("assess", request(sc, FOUR))
        bank = sec(r["pre"], DEMOBANK)                       # 50 on NSE at zerodha + 20 on BSE at groww
        self.assertEqual(bank["listings"], ["fixture:BSE:CASH:A:DEMOBANK", "fixture:NSE:CASH:EQ:DEMOBANK"])
        self.assertEqual(bank["net_units"], 70)
        self.assertEqual(bank["gross_exposure_paise"], 50 * table["fixture:NSE:CASH:EQ:DEMOBANK"][0] + 20 * table["fixture:BSE:CASH:A:DEMOBANK"][0])
        self.assertEqual(bank["accounts"], ["acct_groww_main", "acct_zerodha_main"])
        fixco = sec(r["pre"], FIXCO)                         # NSE at zerodha and upstox, BSE at dhan
        self.assertEqual((fixco["net_units"], fixco["listings"]), (350, ["fixture:BSE:CASH:A:FIXCO", NSE_FIXCO]))
        self.assertEqual(fixco["gross_exposure_paise"], 300 * table[NSE_FIXCO][0] + 50 * table["fixture:BSE:CASH:A:FIXCO"][0])
        self.assertEqual(len([s for s in r["pre"]["by_security"] if s["isin"] in (FIXCO, DEMOBANK)]), 2)
        self.assertNotEqual(table[NSE_FIXCO][0], table["fixture:BSE:CASH:A:FIXCO"][0])      # the two venues really are priced differently

    def test_missing_account_snapshot_is_partial_and_never_ok(self):
        sc = self.scenario()
        three_of_four = ["acct_zerodha_main", "acct_upstox_main", "acct_dhan_main"]
        req = request(sc, three_of_four)
        req["portfolios"][2]["coverage"] = {"complete": True, "missing": []}     # make dhan complete so only the absent account matters
        r = self.ok("assess", req)
        self.assertEqual(r["status"], "PARTIAL")
        self.assertEqual(r["coverage"]["expected_account_refs"], sorted(FOUR))   # the revoked and other-workspace accounts are not expected
        self.assertIs(r["coverage"]["complete"], False)
        self.assertEqual(len(r["coverage"]["missing"]), 1)
        self.assertTrue(r["coverage"]["missing"][0].startswith("acct_groww_main: snapshot (SOURCE_UNAVAILABLE)"), r["coverage"]["missing"])
        states = [l["state"] for l in r["pre"]["limits"]]
        self.assertEqual(set(states), {"INDETERMINATE"})
        self.assertEqual(len(states), 3)                                         # FIXCO, DEMOBANK, DEMOSTEEL
        self.assertTrue(all(l["evaluated_on_partial_data"] for l in r["pre"]["limits"]))
        gross, by_isin, _ = expected_exposure(sc, three_of_four)
        self.assertEqual(r["pre"]["gross_exposure_paise"], gross)                # what is known is still exact
        self.assertEqual(r["native"]["pre"]["completeness"]["missing_accounts"], 1)

    def test_scenario_as_is_is_partial_because_dhan_has_no_positions_coverage(self):   # faults.json incomplete_coverage
        r = self.ok("assess", request(self.scenario(), FOUR))
        self.assertEqual((r["status"], r["coverage"]["missing"]), ("PARTIAL", ["acct_dhan_main: positions"]))
        self.assertNotIn("OK", [l["state"] for l in r["pre"]["limits"]])

    def test_hypothetical_order_that_breaches_concentration_is_a_new_breach(self):
        sc = self.scenario()
        px = price_table(sc)[NSE_FIXCO][0]
        gross, by_isin, _ = expected_exposure(sc, THREE)
        qty = 1500
        post_fixco, post_gross = by_isin[FIXCO] + qty * px, gross + qty * px
        self.assertGreater(post_fixco * 10000, 6000 * post_gross)                # by construction above 60 %
        hypo = {"account_ref": "acct_zerodha_main", "listing_id": NSE_FIXCO, "side": "BUY", "quantity": qty, "limit_paise": px}
        r = self.ok("assess", request(sc, THREE, expected=THREE, hypo=hypo))
        self.assertEqual(r["status"], "COMPLETE")
        self.assertEqual([l["state"] for l in r["pre"]["limits"]], ["OK"] * 4)
        self.assertEqual(r["post"]["gross_exposure_paise"], post_gross)
        self.assertEqual((sec(r["post"], FIXCO)["net_units"], sec(r["post"], FIXCO)["gross_exposure_paise"]), (300 + qty, post_fixco))
        want = {"name": "max_single_name_concentration", "state": "BREACH", "scope": {"isin": FIXCO}, "observed_share": share(post_fixco, post_gross),
                "threshold_share": "0.6000", "threshold_bps": 6000, "evaluated_on_partial_data": False, "native_limit_id": "max_underlying_share"}
        self.assertEqual(r["new_breaches"], [want])
        self.assertEqual({l["scope"]["isin"]: l["state"] for l in r["post"]["limits"]}, {FIXCO: "BREACH", DEMOBANK: "OK", DEMOSTEEL: "OK", DEMOTECH: "OK"})
        self.assertEqual(sec(r["pre"], FIXCO)["net_units"], 300)                 # pre is untouched by the order
        # a small order changes exposure but breaches nothing
        small = self.ok("assess", request(sc, THREE, expected=THREE, hypo=dict(hypo, quantity=10)))
        self.assertEqual((small["new_breaches"], small["post"]["gross_exposure_paise"]), ([], gross + 10 * px))
        # SELL nets against the holdings of the same ISIN
        sell = self.ok("assess", request(sc, THREE, expected=THREE, hypo=dict(hypo, side="SELL", quantity=100)))
        self.assertEqual((sec(sell["post"], FIXCO)["net_units"], sec(sell["post"], FIXCO)["net_exposure_paise"]), (200, by_isin[FIXCO] - 100 * px))

    def test_null_cost_basis_stays_null_and_pledged_quantity_is_represented(self):
        sc = self.scenario()
        table = price_table(sc)
        r = self.ok("assess", request(sc, THREE, expected=THREE))
        steel = sec(r["pre"], DEMOSTEEL)                      # faults.json missing_cost_basis
        self.assertIsNone(steel["holdings_cost_basis_paise"])
        self.assertIs(steel["holdings_cost_basis_available"], False)
        self.assertEqual(steel["gross_exposure_paise"], 300 * table["fixture:NSE:CASH:EQ:DEMOSTEEL"][0])   # exposure is still known
        fixco = sec(r["pre"], FIXCO)
        self.assertEqual((fixco["holdings_cost_basis_paise"], fixco["holdings_cost_basis_available"]), (200 * 11850 + 100 * 12100, True))
        # faults.json pledged_shares: 40 of zerodha's 200 FIXCO
        self.assertEqual((fixco["pledged_units"], fixco["pledged_exposure_paise"]), (40, 40 * table[NSE_FIXCO][0]))
        self.assertEqual(r["pre"]["pledged_collateral_paise"], 40 * table[NSE_FIXCO][0])
        self.assertEqual(fixco["net_units"], 300)             # pledged shares still count toward exposure
        self.assertEqual(sum(s["pledged_units"] for s in r["pre"]["by_security"]), 40)

    def test_missing_and_stale_prices(self):
        sc = self.scenario()
        table = price_table(sc)
        req = request(sc, THREE, expected=THREE)
        req["prices"] = [p for p in req["prices"] if p["listing_id"] != "fixture:NSE:CASH:EQ:DEMOTECH"]
        r = self.ok("assess", req)
        gross, by_isin, _ = expected_exposure(sc, THREE)
        self.assertEqual(r["status"], "PARTIAL")
        self.assertEqual(r["coverage"]["missing"], ["acct_groww_main: fixture:NSE:CASH:EQ:DEMOTECH not valued (PRICE_MISSING)"])
        self.assertEqual(r["pre"]["gross_exposure_paise"], gross - by_isin[DEMOTECH])        # not valued at zero and not guessed
        self.assertEqual(r["pre"]["unvalued_positions"][0]["units"], 10)
        self.assertNotIn("OK", [l["state"] for l in r["pre"]["limits"]])
        stale = request(sc, THREE, expected=THREE)
        for p in stale["prices"]:
            if p["listing_id"] == NSE_FIXCO:
                p["as_of"] = "2026-11-27T03:44:00Z"            # 72 s old against the 5 s bound
        s = self.ok("assess", stale)
        self.assertEqual(s["pre"]["freshness"]["stale_price_positions"], 3)                  # zerodha free + pledged, upstox
        self.assertEqual(s["status"], "COMPLETE")              # documented: the engine flags staleness, it does not block on it
        self.assertEqual(s["pre"]["gross_exposure_paise"], gross)
        self.assertEqual(table[NSE_FIXCO][1][:19], "2026-11-27T03:45:12"[:19])

    def test_same_request_same_result(self):
        req = request(self.scenario(), FOUR, hypo={"account_ref": "acct_upstox_main", "listing_id": NSE_FIXCO, "side": "BUY", "quantity": 25, "limit_paise": 12350})
        a, b = call(C, "assess", req), call(C, "assess", req)
        self.assertTrue(a["ok"] and b["ok"], a.get("error") or b.get("error"))
        self.assertEqual(a["evidence"]["output_hash"], b["evidence"]["output_hash"])
        self.assertEqual(a["result"]["native"]["pre"]["report_id"], b["result"]["native"]["pre"]["report_id"])


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_input_error_is_surfaced_with_its_code(self):
        req = request(self.scenario(), THREE, expected=THREE)
        req["prices"][0]["last_paise"] = 0                     # the engine requires a positive price
        err = self.err("assess", req, "INVALID_INPUT")
        self.assertEqual(err["native"]["native_code"], "INVALID_INPUT")
        self.assertIn("quotes.v1.json", err["message"])

    def test_snapshot_dated_after_valuation_is_missing_not_trusted(self):
        sc = self.scenario()
        req = request(sc, THREE, expected=THREE)
        req["portfolios"][0]["as_of"] = "2026-11-27T03:50:00Z"
        r = self.ok("assess", req)
        self.assertEqual(r["status"], "PARTIAL")
        self.assertTrue(r["coverage"]["missing"][0].startswith("acct_zerodha_main: snapshot (INVALID_INPUT) snapshot is dated after the valuation time"))
        gross, _, _ = expected_exposure(sc, THREE[1:])
        self.assertEqual(r["pre"]["gross_exposure_paise"], gross)

    def test_invalid_requests_are_rejected(self):
        sc = self.scenario()
        self.err("assess", {}, "INVALID_INPUT")
        bad = request(sc, THREE)
        bad["as_of"] = "today"
        self.err("assess", bad, "INVALID_INPUT")
        bad = request(sc, THREE)
        bad["portfolios"][0]["holdings"][0]["quantity"] = -5   # not a valid PortfolioSnapshot/v1
        self.err("assess", bad, "INVALID_INPUT")
        bad = request(sc, THREE)
        bad["prices"][0]["last_paise"] = 123.45                # float money
        self.err("assess", bad, "INVALID_INPUT")
        bad = request(sc, THREE)
        bad["prices"].append(copy.deepcopy(bad["prices"][0]))  # two prices for one listing
        self.err("assess", bad, "INVALID_INPUT")
        bad = request(sc, THREE)
        bad["portfolios"].append(copy.deepcopy(bad["portfolios"][0]))
        self.err("assess", bad, "INVALID_INPUT")
        hypo = {"account_ref": "acct_groww_closed", "listing_id": NSE_FIXCO, "side": "BUY", "quantity": 1, "limit_paise": 12345}
        self.err("assess", request(sc, THREE, hypo=hypo), "INVALID_INPUT")                   # no snapshot for the order's account
        self.err("assess", request(sc, THREE, hypo=dict(hypo, account_ref="acct_zerodha_main", side="HOLD")), "INVALID_INPUT")
        self.err("assess", request(sc, THREE, expected=["acct_nobody"]), "INVALID_INPUT")

    def test_unsupported_shapes_are_refused_not_approximated(self):
        sc = self.scenario()
        hypo = {"account_ref": "acct_dhan_main", "listing_id": NSE_FIXCO, "side": "BUY", "quantity": 1, "limit_paise": 12345}
        self.err("assess", request(sc, FOUR, hypo=hypo), "UNSUPPORTED")                      # dhan positions are unknown
        fo = request(sc, THREE)
        fo["portfolios"][0]["positions"] = [{"listing_id": "fixture:NSE:FO:OPT:NIFTY-20261231-25000-CE", "net_quantity": 65, "product": "MARGIN"}]
        self.err("assess", fo, "UNSUPPORTED")
        odd = request(sc, THREE)
        odd["portfolios"][0]["holdings"][0]["free_quantity"] = 100                           # 200 != 100 free + 40 pledged
        self.err("assess", odd, "UNSUPPORTED")
        for op in ("serve", "report", "place", "dispatch"):
            self.err(op, {}, "UNSUPPORTED")

    def test_non_fixture_mode_is_refused(self):
        req = request(self.scenario(), THREE, expected=THREE)
        self.err("assess", req, "DENIED", env={"TRADING_MODE": "live"})
        self.err("assess", req, "DENIED", env={"TRADING_MODE": "sandbox"})

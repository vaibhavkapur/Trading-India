import copy
import decimal
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "portfolio-intelligence-agent"
T0 = "2026-11-27T03:45:00Z"
SNAP_AT = "2026-11-27T03:40:00Z"
PRICE_AT = "2026-11-27T03:44:30Z"
NSE_FIXCO, BSE_FIXCO = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO"
PRICES = {NSE_FIXCO: 12345, BSE_FIXCO: 12350, "fixture:NSE:CASH:EQ:DEMOBANK": 84200, "fixture:BSE:CASH:A:DEMOBANK": 84150,
          "fixture:NSE:CASH:EQ:DEMOSTEEL": 15600, "fixture:NSE:CASH:EQ:DEMOTECH": 231000}
NSE_PRICE = {"INE000F01003": 12345, "INE0DMB01017": 84200, "INE0DMS01011": 15600, "INE0DMT01019": 231000}
DEMO = ["acct_zerodha_main", "acct_upstox_main", "acct_groww_main", "acct_dhan_main"]
D = decimal.Decimal


def snapshot(account: dict, as_of: str = SNAP_AT) -> dict:
    """PortfolioSnapshot/v1 for one scenario account, as the coordinator would build it."""
    return {"schema_version": "platform.portfolio_snapshot/v1", "snapshot_id": "snap_" + account["account_ref"], "mode": "fixture",
            "workspace_id": account["workspace_id"], "account_ref": account["account_ref"], "broker": account["broker"], "as_of": as_of,
            "cash": {"available_paise": account["opening_cash_paise"], "reserved_paise": 0},
            "holdings": [{k: h[k] for k in ("listing_id", "isin", "quantity", "free_quantity", "pledged_quantity", "avg_cost_paise", "cost_basis_available")}
                         for h in account["holdings"]],
            "positions": [],
            "coverage": {"complete": account["positions_available"], "missing": [] if account["positions_available"] else ["positions"]},
            "source": {"component": "scenario", "broker": account["broker"], "native_schema": None}, "data_rights": "synthetic"}


def prices(override: dict = None) -> list:
    at = dict({k: PRICE_AT for k in PRICES}, **(override or {}))
    return [{"listing_id": k, "last_paise": v, "as_of": at[k]} for k, v in sorted(PRICES.items())]


def half_up(n: int, d: int) -> int:
    return int((D(n) / D(d)).quantize(D(1), rounding=decimal.ROUND_HALF_UP))


class Base(AdapterTestCase):
    component = C

    def accounts(self, refs=DEMO) -> list:
        by = {a["account_ref"]: a for a in self.scenario().json("accounts.json")["accounts"]}
        return [by[r] for r in refs]

    def request(self, refs=DEMO, **kw) -> dict:
        return {"as_of": T0, "portfolios": [snapshot(a) for a in self.accounts(refs)], "prices": prices(kw.get("price_times"))}

    def analyze(self, req=None) -> dict:
        return self.ok("analyze", req or self.request())


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.portfolio-intelligence-agent/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["read_only"]), ("ok", "fixture", True))
        caps = self.ok("capabilities")
        self.assertEqual((caps["reads"], caps["writes"]), (["analyze"], []))
        self.assertEqual(caps["native"]["brokers"], ["dhan", "groww", "upstox", "zerodha"])
        self.assertTrue(self.ok("build")["versions"].startswith("3.12 "))        # the component needs Python >= 3.12

    def test_job_result_shape_and_integer_money(self):
        req = self.request()
        for p in req["portfolios"]:
            self.assertValid("platform.portfolio_snapshot/v1", p)
        r = self.analyze(req)
        self.assertEqual(sorted(r), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(r["research_only"], True)
        self.assertEqual(r["manifest"]["result_hash"], lib.canon.hash_value(r["result"]))
        self.assertEqual((r["manifest"]["native_schema"], r["manifest"]["temporal_splits"]), ("pia.portfolio_report.v1", [{"name": "as_of_cutoff", "end": T0}]))
        res = r["result"]
        for key in ("holdings", "overlap", "totals", "coverage", "data_gaps"):
            self.assertIn(key, res)

        def walk(node, path=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from walk(v, path + "/" + k)
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    yield from walk(v, "%s[%d]" % (path, i))
            else:
                yield path, node
        money = [(p, v) for p, v in walk(res) if p.endswith("_paise")]
        self.assertGreater(len(money), 40)
        for p, v in money:
            self.assertTrue(v is None or (isinstance(v, int) and not isinstance(v, bool)), (p, v))
        for p, v in walk(r):
            self.assertNotIsInstance(v, float, p)
        self.assertEqual(res["native"]["explanation_grounded"], True)

    def test_same_request_twice_is_identical(self):
        a, b = self.analyze(), self.analyze()
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["manifest"]["data_manifest_hash"], b["manifest"]["data_manifest_hash"])
        self.assertEqual(a["result"], b["result"])
        self.assertIn("report.generated_at", a["manifest"]["wall_clock_fields_excluded"])


class ScenarioTest(Base):
    def test_fixco_at_three_brokers_on_two_exchanges_is_one_isin(self):
        res = self.analyze()["result"]
        fixco = [h for h in res["holdings"] if h["isin"] == "INE000F01003"]
        self.assertEqual(len(fixco), 1)
        f = fixco[0]
        # by hand: zerodha 200 @ 118.50 (NSE, 40 pledged), upstox 100 @ 121.00 (NSE), dhan 50 @ 120.00 (BSE)
        cost = 200 * 11850 + 100 * 12100 + 50 * 12000
        self.assertEqual(cost, 4180000)
        self.assertEqual((f["quantity"], f["free_quantity"], f["pledged_quantity"]), (350, 310, 40))
        self.assertEqual(f["total_cost_basis_paise"], cost)                           # exact
        self.assertEqual(f["weighted_avg_cost_paise"], half_up(cost, 350))            # 11942.857... -> 11943
        self.assertEqual(f["weighted_avg_cost_paise"], 11943)
        self.assertEqual((f["cost_basis_complete"], f["known_cost_quantity"], f["unknown_cost_quantity"]), (True, 350, 0))
        self.assertEqual(f["venues"], ["BSE", "NSE"])
        self.assertEqual(f["accounts"], ["acct_dhan_main", "acct_upstox_main", "acct_zerodha_main"])
        # every lot is valued at the NSE price (the component uses one quote per ISIN, NSE preferred)
        self.assertEqual(f["valuation"]["unit_price_paise"], 12345)
        self.assertEqual(f["valuation"]["market_value_paise"], 350 * 12345)
        self.assertEqual(f["unrealized_pnl_paise"], 350 * 12345 - cost)
        self.assertEqual(f["unrealized_pnl_paise"], 140750)
        self.assertEqual((f["valuation"]["stale"], f["valuation"]["age_seconds"], f["valuation"]["price_as_of"]), (False, 30, PRICE_AT))
        self.assertEqual(f["lineage"], [
            {"account_ref": "acct_dhan_main", "broker": "dhan", "listing_id": BSE_FIXCO, "free_quantity": 50, "pledged_quantity": 0, "quantity": 50, "avg_cost_paise": 12000},
            {"account_ref": "acct_upstox_main", "broker": "upstox", "listing_id": NSE_FIXCO, "free_quantity": 100, "pledged_quantity": 0, "quantity": 100, "avg_cost_paise": 12100},
            {"account_ref": "acct_zerodha_main", "broker": "zerodha", "listing_id": NSE_FIXCO, "free_quantity": 160, "pledged_quantity": 40, "quantity": 200, "avg_cost_paise": 11850}])

    def test_pledged_and_free_quantities_are_preserved(self):
        res = self.analyze()["result"]
        f = next(h for h in res["holdings"] if h["isin"] == "INE000F01003")
        self.assertEqual(f["valuation"]["pledged_market_value_paise"], 40 * 12345)
        self.assertEqual(f["valuation"]["free_market_value_paise"], 310 * 12345)
        self.assertEqual(res["totals"]["pledged_equity_paise"], 40 * 12345)
        self.assertEqual(res["totals"]["free_equity_paise"], res["totals"]["equity_holdings_paise"] - 40 * 12345)

    def test_every_holding_and_the_totals_match_the_scenario(self):
        accounts = self.accounts()
        res = self.analyze()["result"]
        want = {}
        for a in accounts:
            for h in a["holdings"]:
                w = want.setdefault(h["isin"], {"qty": 0, "cost": 0, "known": True, "accounts": set()})
                w["qty"] += h["quantity"]
                w["accounts"].add(a["account_ref"])
                if h["avg_cost_paise"] is None:
                    w["known"] = False
                else:
                    w["cost"] += h["quantity"] * h["avg_cost_paise"]
        self.assertEqual(sorted(h["isin"] for h in res["holdings"]), sorted(want))
        equity = known_cost = known_pnl = 0
        for h in res["holdings"]:
            w = want[h["isin"]]
            mv = w["qty"] * NSE_PRICE[h["isin"]]
            equity += mv
            self.assertEqual((h["quantity"], h["valuation"]["market_value_paise"], h["accounts"]), (w["qty"], mv, sorted(w["accounts"])), h["isin"])
            if w["known"]:
                known_cost += w["cost"]
                known_pnl += mv - w["cost"]
                self.assertEqual((h["total_cost_basis_paise"], h["unrealized_pnl_paise"]), (w["cost"], mv - w["cost"]), h["isin"])
        t = res["totals"]
        self.assertEqual(t["equity_holdings_paise"], equity)
        self.assertEqual(equity, 17204750)
        self.assertEqual((t["known_cost_basis_paise"], t["known_unrealized_pnl_paise"]), (known_cost, known_pnl))
        self.assertEqual((known_cost, known_pnl), (12061000, 463750))
        cash = sum(a["opening_cash_paise"] for a in accounts)
        self.assertEqual((t["available_cash_paise"], t["cash_and_equity_paise"]), (cash, cash + equity))

    def test_missing_cost_basis_is_null_and_makes_totals_partial(self):  # scenario fault: missing_cost_basis
        res = self.analyze()["result"]
        steel = next(h for h in res["holdings"] if h["isin"] == "INE0DMS01011")
        self.assertEqual((steel["quantity"], steel["cost_basis_complete"], steel["known_cost_quantity"], steel["unknown_cost_quantity"]), (300, False, 0, 300))
        self.assertIsNone(steel["unrealized_pnl_paise"])
        self.assertIsNone(steel["unrealized_pnl_pct"])
        self.assertIsNone(steel["total_cost_basis_paise"])
        self.assertIsNone(steel["weighted_avg_cost_paise"])
        self.assertEqual(steel["valuation"]["market_value_paise"], 300 * 15600)        # still valued
        self.assertEqual(steel["lineage"][0]["avg_cost_paise"], None)
        t = res["totals"]
        self.assertEqual((t["pnl_status"], t["pnl_complete"], t["missing_cost_basis_isins"], t["holdings_with_missing_cost"]),
                         ("PARTIAL", False, ["INE0DMS01011"], 1))
        self.assertIsNone(t["unrealized_pnl_paise"])                                   # not zero, not the partial sum
        self.assertEqual(t["known_unrealized_pnl_paise"], 463750)                      # the known part is still reported, labelled as such
        self.assertEqual(t["known_cost_market_value_paise"], 17204750 - 300 * 15600)
        gap = [g for g in res["data_gaps"] if g["code"] == "MISSING_COST_BASIS"]
        self.assertEqual([(g["scope"], g["origin"]) for g in gap], [("INE0DMS01011", "native")])

    def test_overlap_lists_the_accounts(self):
        res = self.analyze()["result"]
        by = {o["isin"]: o for o in res["overlap"]}
        self.assertEqual(sorted(by), ["INE000F01003", "INE0DMB01017"])
        fx = by["INE000F01003"]
        self.assertEqual((fx["account_count"], fx["accounts"], fx["total_quantity"]), (3, ["acct_dhan_main", "acct_upstox_main", "acct_zerodha_main"], 350))
        self.assertEqual(fx["per_account_quantities"], {"acct_dhan_main": 50, "acct_upstox_main": 100, "acct_zerodha_main": 200})
        self.assertEqual(fx["per_account_weights_pct"]["acct_zerodha_main"], "57.1429")  # 200 / 350
        self.assertEqual(fx["total_market_value_paise"], 350 * 12345)
        bank = by["INE0DMB01017"]
        self.assertEqual((bank["accounts"], bank["venues"], bank["per_account_quantities"]),
                         (["acct_groww_main", "acct_zerodha_main"], ["BSE", "NSE"], {"acct_groww_main": 20, "acct_zerodha_main": 50}))

    def test_stale_price_is_flagged(self):
        fresh = self.analyze()["result"]
        self.assertFalse([g for g in fresh["data_gaps"] if g["code"] == "STALE_QUOTE"])
        res = self.analyze(self.request(price_times={"fixture:NSE:CASH:EQ:DEMOTECH": "2026-11-27T03:15:00Z"}))["result"]   # 30 min old, limit 900 s
        tech = next(h for h in res["holdings"] if h["isin"] == "INE0DMT01019")
        self.assertEqual((tech["valuation"]["stale"], tech["valuation"]["age_seconds"], tech["valuation"]["confidence"]), (True, 1800, "LOW"))
        self.assertEqual(tech["valuation"]["market_value_paise"], 10 * 231000)         # shown, but flagged
        self.assertEqual([g["scope"] for g in res["data_gaps"] if g["code"] == "STALE_QUOTE"], ["INE0DMT01019"])
        self.assertEqual(res["coverage"]["quote_stale_seconds"], 900)
        others = [h for h in res["holdings"] if h["isin"] != "INE0DMT01019"]
        self.assertEqual({h["valuation"]["stale"] for h in others}, {False})
        # a price that is missing altogether is a gap and the holding has no value (never zero)
        req = self.request()
        req["prices"] = [p for p in req["prices"] if "DEMOSTEEL" not in p["listing_id"]]
        res = self.analyze(req)["result"]
        steel = next(h for h in res["holdings"] if h["isin"] == "INE0DMS01011")
        self.assertIsNone(steel["valuation"]["market_value_paise"])
        self.assertEqual(steel["valuation"]["missing_reason"], "MISSING_VALUATION")
        self.assertEqual(res["totals"]["unvalued_isins"], ["INE0DMS01011"])
        self.assertEqual(res["totals"]["equity_holdings_paise"], 17204750 - 300 * 15600)

    def test_incomplete_account_coverage_is_carried(self):  # scenario fault: incomplete_coverage (dhan has no positions)
        res = self.analyze()["result"]
        cov = res["coverage"]
        self.assertEqual((cov["expected_accounts"], cov["available_accounts"]), (4, 4))
        self.assertEqual(cov["missing"], ["acct_dhan_main:positions"])
        self.assertIs(cov["complete"], False)
        dhan = next(a for a in cov["accounts"] if a["account_ref"] == "acct_dhan_main")
        self.assertEqual((dhan["input_complete"], dhan["input_missing"], dhan["holdings_count"], dhan["snapshot_as_of"]), (False, ["positions"], 1, SNAP_AT))
        three = self.analyze(self.request(refs=DEMO[:3]))["result"]
        self.assertEqual(three["coverage"]["missing"], [])
        self.assertEqual(next(h for h in three["holdings"] if h["isin"] == "INE000F01003")["quantity"], 300)

    def test_invalid_isin_is_rejected_by_the_component(self):
        req = self.request()
        groww = next(p for p in req["portfolios"] if p["account_ref"] == "acct_groww_main")
        tech = next(h for h in groww["holdings"] if "DEMOTECH" in h["listing_id"])
        self.assertEqual(tech["isin"], "INE0DMT01019")
        tech["isin"] = "INE0DMT01010"                                                  # well formed, wrong check digit
        self.assertValid("platform.portfolio_snapshot/v1", groww)                      # the platform schema only checks the pattern
        res = self.analyze(req)["result"]
        gap = [g for g in res["data_gaps"] if g["code"] == "INVALID_ISIN"]
        self.assertEqual(len(gap), 1)
        self.assertEqual((gap[0]["severity"], gap[0]["origin"]), ("CRITICAL", "native"))
        self.assertIn("INE0DMT01010", json.dumps(gap[0]))
        self.assertFalse([h for h in res["holdings"] if h["isin"] in ("INE0DMT01010", "INE0DMT01019")])   # excluded, not guessed
        self.assertEqual(res["totals"]["equity_holdings_paise"], 17204750 - 10 * 231000)
        self.assertEqual(res["coverage"]["status"], "PARTIAL")

    def test_projection_is_idempotent(self):
        a, b = self.ok("project"), self.ok("project")
        self.assertEqual(a["input_files"], b["input_files"])
        self.assertEqual(a["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(a["listing_to_native"][BSE_FIXCO], "BSE:EQ:FIXCO")


class ErrorPathTest(Base):
    def test_cross_workspace_consolidation_is_refused(self):  # scenario fault: cross_workspace
        req = self.request(refs=DEMO + ["acct_other_zerodha"])
        self.err("analyze", req, "DENIED")

    def test_invalid_requests(self):
        req = self.request()
        self.err("analyze", {k: v for k, v in req.items() if k != "as_of"}, "INVALID_INPUT")
        self.err("analyze", dict(req, portfolios=[]), "INVALID_INPUT")
        bad = copy.deepcopy(req)
        bad["portfolios"][0]["holdings"][0]["quantity"] = 201                          # 160 free + 40 pledged != 201
        self.err("analyze", bad, "INVALID_INPUT")
        bad = copy.deepcopy(req)
        del bad["portfolios"][0]["coverage"]                                           # not a PortfolioSnapshot/v1
        self.err("analyze", bad, "INVALID_INPUT")
        bad = copy.deepcopy(req)
        bad["portfolios"][0]["holdings"][0]["listing_id"] = "fixture:NSE:CASH:EQ:NOSUCH"
        self.err("analyze", bad, "INVALID_INPUT")
        bad = copy.deepcopy(req)
        bad["prices"][0]["last_paise"] = 123.45                                        # float
        self.err("analyze", bad, "INVALID_INPUT")
        bad = copy.deepcopy(req)
        bad["prices"][0]["as_of"] = "2026-11-27T03:45:01Z"                             # a price from after the analysis instant
        self.err("analyze", bad, "INVALID_INPUT")
        bad = copy.deepcopy(req)
        bad["portfolios"][1]["as_of"] = "2026-11-27T04:00:00Z"                         # a snapshot from the future
        self.err("analyze", bad, "INVALID_INPUT")
        self.err("analyze", dict(req, shock={"default_equity_shock_pct": "-10"}), "INVALID_INPUT")

    def test_native_stale_snapshot_reporting(self):
        # a snapshot older than the component's 3600 s limit is reported natively as STALE_INPUT, with partial coverage
        req = self.request()
        req["portfolios"][2]["as_of"] = "2026-11-27T02:00:00Z"
        res = self.ok("analyze", req)["result"]
        groww = next(a for a in res["coverage"]["accounts"] if a["account_ref"] == "acct_groww_main")
        self.assertEqual((groww["snapshot_stale"], groww["status"]), (True, "PARTIAL"))
        self.assertEqual([(g["code"], g["origin"], g["account_ref"]) for g in res["data_gaps"] if g["code"] == "STALE_INPUT"],
                         [("STALE_INPUT", "native", "acct_groww_main")])
        # the component's overall label ignores the stale account; the adapter does not report such a view as complete
        self.assertEqual(res["coverage"]["status"], "COMPLETE")
        self.assertIs(res["coverage"]["complete"], False)
        self.assertEqual(res["coverage"]["missing"], ["acct_dhan_main:positions", "acct_groww_main:snapshot_stale"])

    def test_no_write_server_or_live_path(self):
        req = self.request()
        self.err("analyze", req, "DENIED", env={"TRADING_MODE": "live_read_only"})
        for op in ("shock", "serve", "start", "execute", "place_order", "tools_execute"):
            self.err(op, {}, "UNSUPPORTED")
        # broker tokens in the caller's environment never reach the component; it still runs as fixture
        r = self.ok("analyze", req, env={"ZERODHA_API_TOKEN": "x", "PIA_LIVE_CONSENT_GRANTED": "true", "TRADING_MODE": "paper"})
        self.assertEqual(r["result"]["totals"]["equity_holdings_paise"], 17204750)
        self.assertEqual(self.ok("health")["native"]["mode"], "fixture")
        work = lib.run_dir(C) / "work"
        self.assertEqual([p.name for p in work.iterdir()] if work.exists() else [], [])

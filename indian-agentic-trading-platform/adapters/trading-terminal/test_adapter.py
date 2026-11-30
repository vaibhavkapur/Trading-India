import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "trading-terminal"
START = "2026-11-27T03:45:00Z"
NSE, BSE = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO"
ZERODHA, UPSTOX = "acct_zerodha_main", "acct_upstox_main"
CHECKS = ["execution_mode", "side", "order_type", "product_eligibility", "lot_size", "quote_freshness", "tick_size", "circuit_bounds", "margin_sufficiency"]


def plus(ts: str, seconds: int) -> str:
    return lib.format_utc(lib.parse_utc(ts) + datetime.timedelta(seconds=seconds))


def half_up(amount: int, num: int, den: int) -> int:
    return (2 * amount * num + den) // (2 * den)


def hand_charges(gross: int, exchange: str, side: str) -> dict:
    """Delivery (CNC) charges worked from the constants in the terminal's own fee_schedule.json, independently of its code."""
    f = json.loads((lib.build_dir(C) / "src" / "fixtures" / "v1" / "fee_schedule.json").read_text("utf-8"))
    out = {"brokerage_paise": f["cnc_brokerage_paise"],
           "stt_paise": half_up(gross, f["stt_cnc_bps"], 10_000),
           "exchange_txn_paise": half_up(gross, f["bse_txn_bps_hundredths"] if exchange == "BSE" else f["nse_txn_bps_hundredths"], 1_000_000),
           "sebi_charges_paise": half_up(gross, f["sebi_bps_hundredths"], 1_000_000),
           "stamp_duty_paise": half_up(gross, f["stamp_cnc_buy_bps_hundredths"], 1_000_000) if side == "BUY" else 0}
    out["gst_paise"] = half_up(out["brokerage_paise"] + out["exchange_txn_paise"] + out["sebi_charges_paise"], f["gst_percent"], 100)
    return out


class TerminalCase(AdapterTestCase):
    component = C

    @classmethod
    def setUpClass(cls):
        call(C, "stop")
        res = call(C, "start")
        assert res.get("ok"), res

    @classmethod
    def tearDownClass(cls):
        call(C, "stop")

    def ticket(self, **kw) -> dict:
        t = {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 10, "limit_paise": 12345, "product": "DELIVERY"}
        t.update(kw)
        return t

    def preview(self, as_of: str = START, **kw) -> dict:
        return self.ok("preview", {"as_of": as_of, "ticket": self.ticket(**kw)})

    def failed(self, p: dict) -> list:
        return [(c["name"], c["code"]) for c in p["checks"] if c["state"] == "fail"]

    def account(self, ref: str) -> dict:
        return [a for a in self.scenario().json("accounts.json")["accounts"] if a["account_ref"] == ref][0]

    def start_quotes(self, broker: str = "zerodha") -> dict:
        out = {}
        for ev in self.scenario().jsonl("quotes.jsonl"):
            if ev["event_type"] == "quote.observed" and ev["occurred_at"] == START and ev["source"]["broker"] == broker:
                out.setdefault(ev["payload"]["listing_id"], ev)
        return out


class ContractTest(TerminalCase):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.trading-terminal/v1")
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        n = h["native"]
        self.assertEqual((n["fixed_now"], n["checked_at"], n["live_writes"], n["session_state"], n["accepts_orders"], n["store_driver"]),
                         (START, START, False, "OPEN", True, "memory"))
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], [])
        self.assertEqual([a["account_ref"] for a in caps["native"]["accounts"]], [ZERODHA, UPSTOX, "acct_groww_main", "acct_dhan_main"])
        self.assertTrue(all(a["live_write_allowed"] is False and a["allowed_modes"] == ["fixture", "paper"] for a in caps["native"]["accounts"]))

    def test_preview_shape_and_units(self):
        p = self.preview()
        self.assertIs(p["eligible"], True)
        self.assertEqual([c["name"] for c in p["checks"]], CHECKS)
        self.assertEqual({c["state"] for c in p["checks"]}, {"pass"})
        self.assertTrue(all(isinstance(c["detail"], str) and c["detail"] for c in p["checks"]))
        self.assertEqual(sum(p["charges"].values()), p["charges_paise"])
        self.assertRegex(p["preview_id"], r"^prv-[0-9]{6}$")
        self.assertEqual((p["evaluated_at"], p["as_of_skew_ms"], p["quote_as_of"], p["quote_freshness"]), (START, 0, START, "FRESH"))
        self.assertEqual((p["listing_id"], p["account_ref"], p["reference_price_paise"], p["gross_value_paise"]), (NSE, ZERODHA, 12345, 123450))
        self.assertEqual((p["native"]["execution_mode"], p["native"]["broker"], p["native"]["product"], p["native"]["fee_schedule_version"]),
                         ("paper", "zerodha", "CNC", "in-eq-2026-11-synthetic"))
        self.assertRegex(p["native"]["ticket_hash"], r"^[0-9a-f]{64}$")

    def test_assets_are_the_components_own_files(self):
        files = {f["name"]: f for f in self.ok("assets")["files"]}
        self.assertEqual(sorted(files), ["contracts.ts", "format-inr-paise.js", "terminal.css"])
        sibling = lib.component_src(C)
        for name, rel in (("terminal.css", "web/static/styles.css"), ("contracts.ts", "web/src/contracts.ts")):
            path = pathlib.Path(files[name]["path"])
            self.assertEqual(path.parent, lib.build_dir(C) / "assets")
            self.assertEqual(files[name]["sha256"], lib.file_sha256(path))
            self.assertEqual(files[name]["sha256"], lib.file_sha256(sibling / rel))          # byte-for-byte copy of the sibling's file
        js = (sibling / "web" / "static" / "terminal.js").read_text("utf-8")
        function = js[js.index("function formatINRPaise("):js.index("\n}\n", js.index("function formatINRPaise(")) + 3]
        asset = pathlib.Path(files["format-inr-paise.js"]["path"]).read_text("utf-8")
        self.assertIn(function, asset)
        self.assertIn("new Intl.NumberFormat('en-IN')", function)
        self.assertEqual(files["format-inr-paise.js"]["sha256"], lib.file_sha256(pathlib.Path(files["format-inr-paise.js"]["path"])))
        self.assertEqual(files["format-inr-paise.js"]["source_sha256"], lib.file_sha256(sibling / "web" / "static" / "terminal.js"))
        self.assertIn("export type FreshnessLevel", pathlib.Path(files["contracts.ts"]["path"]).read_text("utf-8"))


class ScenarioTest(TerminalCase):
    def test_valid_fixco_order_has_exact_paise_charges_and_margin(self):
        p = self.preview()
        want = hand_charges(10 * 12345, "NSE", "BUY")
        self.assertEqual(p["charges"], want)
        self.assertEqual(want, {"brokerage_paise": 0, "stt_paise": 123, "exchange_txn_paise": 4, "sebi_charges_paise": 0, "stamp_duty_paise": 19, "gst_paise": 1})
        self.assertEqual(p["charges_paise"], 147)
        cash = self.account(ZERODHA)["opening_cash_paise"]
        self.assertEqual((p["gross_value_paise"], p["margin_required_paise"], p["available_margin_paise"], p["net_order_value_paise"], p["post_trade_margin_paise"]),
                         (123450, 123450, cash, 123450 + 147, cash - 123450 - 147))
        self.assertEqual((p["eligible"], p["blocking"], p["warnings"]), (True, [], []))
        bse = self.preview(listing_id=BSE, quantity=5, limit_paise=12340)       # BSE: lot 5, tick 10, its own transaction rate
        self.assertEqual((bse["eligible"], bse["charges"]), (True, hand_charges(5 * 12340, "BSE", "BUY")))
        self.assertEqual(bse["charges_paise"], sum(hand_charges(5 * 12340, "BSE", "BUY").values()))

    def test_delivery_sell_is_checked_against_free_holdings(self):
        free = [h["free_quantity"] for h in self.account(ZERODHA)["holdings"] if h["listing_id"] == NSE][0]
        self.assertEqual(free, 160)                                              # 200 held, 40 pledged
        ok = self.preview(side="SELL", quantity=free)
        self.assertEqual((ok["eligible"], [c["name"] for c in ok["checks"]]), (True, CHECKS[:-1] + ["holdings_check", "margin_sufficiency"]))
        self.assertEqual(ok["charges"], hand_charges(free * 12345, "NSE", "SELL"))
        self.assertEqual((ok["charges"]["stamp_duty_paise"], ok["margin_required_paise"], ok["net_order_value_paise"]),
                         (0, 0, free * 12345 - ok["charges_paise"]))
        over = self.preview(side="SELL", quantity=free + 1)
        self.assertEqual((over["eligible"], self.failed(over)), (False, [("holdings_check", "RISK_CHECK_FAILED")]))
        self.assertEqual(over["blocking"][0]["message"], "insufficient settled holdings: requested 161, available 160")

    def test_over_limit_tickets_are_ineligible_with_the_native_check(self):
        cap = self.scenario().json("policy.json")["risk"]["max_order_quantity"]
        at_cap = self.preview(quantity=cap)
        self.assertEqual((at_cap["eligible"], self.failed(at_cap)), (True, []))
        over = self.preview(quantity=cap + 1)
        self.assertEqual((over["eligible"], self.failed(over)), (False, [("lot_size", "RISK_CHECK_FAILED")]))
        self.assertEqual(over["blocking"], [{"code": "RISK_CHECK_FAILED", "field": "quantity", "message": "quantity 1001 exceeds single-order cap 1000"}])
        cash = self.account(UPSTOX)["opening_cash_paise"]                        # 1,00,00,000 paise
        qty = cash // 12345 + 1
        broke = self.preview(account_ref=UPSTOX, quantity=qty)
        self.assertEqual((broke["eligible"], self.failed(broke)), (False, [("margin_sufficiency", "RISK_CHECK_FAILED")]))
        self.assertEqual(broke["post_trade_margin_paise"], cash - qty * 12345 - broke["charges_paise"])
        self.assertLess(broke["post_trade_margin_paise"], 0)

    def test_quotes_are_the_scenario_clock_start_quotes(self):
        want = self.start_quotes("zerodha")
        got = self.ok("quotes", {"account_ref": UPSTOX})
        self.assertEqual(got["account_ref"], UPSTOX)
        self.assertEqual([q["listing_id"] for q in got["quotes"]], [l["listing_id"] for l in self.scenario().listings()])
        for q in got["quotes"]:
            ev = want[q["listing_id"]]
            self.assertEqual((q["bid_paise"], q["ask_paise"], q["last_paise"], q["quote_id"], q["as_of"], q["received_at"]),
                             (ev["payload"]["bid_paise"], ev["payload"]["ask_paise"], ev["payload"]["last_paise"], ev["event_id"], START, ev["received_at"]))
            self.assertEqual((q["freshness"], q["age_ms"], q["price_dependent_actions_enabled"]), ("FRESH", 0, True))
        self.assertEqual((got["session"]["state"], got["session"]["accepts_orders"], got["session"]["evaluated_at"]), ("OPEN", True, START))

    def test_portfolio_maps_to_listing_ids_and_keeps_unknown_cost_unknown(self):
        last = {lid: ev["payload"]["last_paise"] for lid, ev in self.start_quotes("zerodha").items()}
        for ref in (ZERODHA, UPSTOX, "acct_groww_main", "acct_dhan_main"):
            acct = self.account(ref)
            got = self.ok("portfolio", {"account_ref": ref})
            self.assertEqual((got["account_ref"], got["broker"], got["as_of"]), (ref, acct["broker"], START))
            self.assertEqual(got["cash"], {"available_margin_paise": acct["opening_cash_paise"], "cash_balance_paise": acct["opening_cash_paise"], "used_margin_paise": None})
            self.assertEqual(got["positions"], [])
            self.assertEqual([(h["listing_id"], h["free_quantity"], h["avg_cost_paise"], h["cost_basis_available"]) for h in got["holdings"]],
                             [(h["listing_id"], h["free_quantity"], h["avg_cost_paise"], h["cost_basis_available"]) for h in acct["holdings"]])
            value = sum(h["free_quantity"] * last[h["listing_id"]] for h in acct["holdings"])
            self.assertEqual(got["total_holdings_value_paise"], value)
            if all(h["cost_basis_available"] for h in acct["holdings"]):
                pnl = sum(h["free_quantity"] * (last[h["listing_id"]] - h["avg_cost_paise"]) for h in acct["holdings"])
                self.assertEqual(got["total_unrealized_pnl_paise"], pnl)
            else:
                self.assertIsNone(got["total_unrealized_pnl_paise"])
        steel = [h for h in self.ok("portfolio", {"account_ref": UPSTOX})["holdings"] if h["listing_id"] == "fixture:NSE:CASH:EQ:DEMOSTEEL"][0]
        self.assertEqual((steel["avg_cost_paise"], steel["unrealized_pnl_paise"], steel["market_value_paise"]), (None, None, 300 * 15590))

    def test_clock_moved_past_the_compiled_in_quotes_makes_them_delayed_then_stale(self):
        try:
            self.ok("stop")
            self.ok("start", {"fixed_now": plus(START, 10)})
            p = self.preview(as_of=plus(START, 10))
            self.assertEqual((p["eligible"], p["quote_freshness"], p["warnings"], p["evaluated_at"]), (True, "DELAYED", ["quote delayed by 10000ms"], plus(START, 10)))
            self.ok("stop")
            self.ok("start", {"fixed_now": plus(START, 60)})
            p = self.preview(as_of=plus(START, 60))
            self.assertEqual((p["eligible"], self.failed(p), p["quote_freshness"], p["quote_as_of"]), (False, [("quote_freshness", "STALE_INPUT")], "STALE", START))
            self.assertEqual(p["blocking"][0]["code"], "STALE_INPUT")
            self.assertEqual(p["charges_paise"], 147)                             # still priced; the block is the freshness check
            q = [q for q in self.ok("quotes", {"account_ref": ZERODHA})["quotes"] if q["listing_id"] == NSE][0]
            self.assertEqual((q["freshness"], q["age_ms"], q["price_dependent_actions_enabled"]), ("STALE", 60000, False))
            self.assertIn("STALE_QUOTE_BLOCKED", self.ok("blotter", {"account_ref": ZERODHA})["audit_actions"])
            # as_of is not applied by the terminal: the difference is reported, not hidden
            p = self.preview(as_of=START)
            self.assertEqual((p["evaluated_at"], p["as_of_skew_ms"]), (plus(START, 60), -60000))
            self.err("start", {"fixed_now": START}, "CONFLICT")                   # no silent clock change under a running daemon
        finally:
            call(C, "stop")
            self.ok("start")
        self.assertEqual(self.ok("health")["native"]["fixed_now"], START)

    def test_previews_never_reach_the_blotter_and_projection_matches_the_build(self):
        for qty in (1, 2, 3):
            self.preview(quantity=qty)
        self.preview(account_ref=UPSTOX, quantity=4)
        for ref in (ZERODHA, UPSTOX):
            b = self.ok("blotter", {"account_ref": ref})
            self.assertEqual((b["orders"], b["audit_actions"]), ([], ["PREVIEW_CREATED"]))
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first, again)
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(first["instrument_id_to_listing"]["BSE:CASH:FIXCO"], BSE)
        self.assertEqual(first["accounts_not_projected"], ["acct_groww_closed", "acct_other_zerodha"])
        self.assertEqual(first["binary_sha256"], lib.file_sha256(lib.build_dir(C) / "bin" / "trading-terminal"))
        for rel, sha in first["input_files"].items():
            self.assertEqual(sha, lib.file_sha256(lib.build_dir(C) / "src" / rel))
        compiled = json.loads((lib.build_dir(C) / "src" / "fixtures" / "v1" / "instruments.json").read_text())
        fixco = [i for i in compiled["instruments"] if i["instrument_id"] == "BSE:CASH:FIXCO"][0]
        self.assertEqual((fixco["lot_size"], fixco["tick_size_paise"], fixco["lower_circuit_paise"], fixco["upper_circuit_paise"], fixco["isin"]),
                         (5, 10, 11250, 13750, "INE000F01003"))


class ErrorPathTest(TerminalCase):
    def test_unknown_account_and_instrument_surface_the_native_error(self):
        for ref in ("acct_other_zerodha", "acct_groww_closed", "acct_nobody"):    # other workspace, revoked grant, nonexistent
            e = call(C, "preview", {"as_of": START, "ticket": self.ticket(account_ref=ref)})["error"]
            self.assertEqual((e["code"], e["native"]), ("NOT_FOUND", {"native_code": "NOT_FOUND", "native_status": 404, "field": "account_id"}), ref)
            for op in ("quotes", "portfolio", "blotter"):
                e = self.err(op, {"account_ref": ref}, "NOT_FOUND")
                self.assertEqual((e["native"]["native_code"], e["native"]["field"]), ("NOT_FOUND", "account_id"))
        e = self.err("preview", {"as_of": START, "ticket": self.ticket(listing_id="fixture:NSE:CASH:EQ:NOSUCH")}, "NOT_FOUND")
        self.assertEqual((e["message"], e["native"]["field"]), ("unknown instrument", "instrument_id"))

    def test_ineligible_tickets_name_the_native_check(self):
        cases = [(dict(limit_paise=12346), [("tick_size", "VALIDATION_FAILED")]),                              # NSE tick 5
                 (dict(listing_id=BSE, quantity=7, limit_paise=12340), [("lot_size", "VALIDATION_FAILED")]),   # BSE lot 5
                 (dict(listing_id=BSE, quantity=5, limit_paise=12345), [("tick_size", "VALIDATION_FAILED")]),  # BSE tick 10
                 (dict(limit_paise=13755), [("circuit_bounds", "RISK_CHECK_FAILED")]),                         # scenario band 11250..13750
                 (dict(limit_paise=11245), [("circuit_bounds", "RISK_CHECK_FAILED")]),
                 (dict(product="INTRADAY"), [("product_eligibility", "VALIDATION_FAILED")]),                   # flagship policy: DELIVERY only
                 (dict(side="HOLD"), [("side", "VALIDATION_FAILED")]),
                 (dict(quantity=0), [("lot_size", "VALIDATION_FAILED")]),
                 (dict(listing_id="fixture:NSE:CASH:EQ:DEMOBANK", limit_paise=84200), [("circuit_bounds", "RISK_CHECK_FAILED")])]  # no scenario band
        for kw, failed in cases:
            p = self.preview(**kw)
            self.assertEqual((p["eligible"], self.failed(p)), (False, failed), kw)
            self.assertEqual([(b["code"]) for b in p["blocking"]], [code for _, code in failed])
        for edge in (13750, 11250):
            self.assertTrue(self.preview(limit_paise=edge)["eligible"], edge)

    def test_invalid_requests(self):
        good = self.ticket()
        self.err("preview", {"ticket": good}, "INVALID_INPUT")                                    # as_of is never defaulted
        self.err("preview", {"as_of": "2026-11-27", "ticket": good}, "INVALID_INPUT")
        self.err("preview", {"as_of": START}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": {k: v for k, v in good.items() if k != "limit_paise"}}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": dict(good, quantity="10")}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": dict(good, side="buy")}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": dict(good, listing_id="NSE:CASH:FIXCO")}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": dict(good, product="CNC")}, "INVALID_INPUT")
        self.err("preview", {"as_of": START, "ticket": dict(good, product="MARGIN")}, "UNSUPPORTED")
        self.err("quotes", {}, "INVALID_INPUT")
        res = call(C, "preview", {"as_of": START, "ticket": dict(good, limit_paise=123.45)})      # floats never enter the envelope
        self.assertEqual((res["ok"], res["error"]["code"]), (False, "INVALID_INPUT"))

    def test_no_approve_or_submit_path_exists(self):
        p = self.preview(quantity=6)
        for op in ("approve", "submit", "cancel", "orders_approve", "orders_submit"):
            self.err(op, {"preview_id": p["preview_id"], "account_id": ZERODHA, "approved_by": "usr_demo"}, "UNSUPPORTED")
        desc = json.loads((pathlib.Path(__file__).parent / "adapter.json").read_text())
        self.assertFalse([o for o in desc["ops"] if "approve" in o or "submit" in o or "cancel" in o])
        self.assertEqual(desc["disabled_native_paths"][:2], ["POST /api/v1/orders/approve", "POST /api/v1/orders/submit"])
        source = (pathlib.Path(__file__).parent / "adapter.py").read_text()
        self.assertEqual(set(re.findall(r'_call\("(GET|POST)", ([^,)]+)', source)),
                         {("POST", '"/api/v1/orders/preview"'), ("GET", '_account_path(req'), ("GET", '"/healthz"'), ("GET", '"/api/v1/accounts"')})
        self.assertEqual(set(re.findall(r'_account_path\(req, "([a-z]+)"\)', source)), {"quotes", "portfolio", "blotter", "audit"})
        b = self.ok("blotter", {"account_ref": ZERODHA})
        self.assertEqual(b["orders"], [])
        self.assertNotIn("PREVIEW_APPROVED", b["audit_actions"])
        self.assertNotIn("ORDER_SUBMITTED", b["audit_actions"])

    def test_daemon_down_is_unavailable(self):
        self.ok("stop")
        try:
            self.err("preview", {"as_of": START, "ticket": self.ticket()}, "UNAVAILABLE")
            self.err("quotes", {"account_ref": ZERODHA}, "UNAVAILABLE")
            self.err("health", {}, "UNAVAILABLE")
            self.assertEqual(len(self.ok("assets")["files"]), 3)                   # static files need no daemon
        finally:
            self.ok("start")
        self.assertEqual(self.ok("selftest"), {"eligible": True, "charges_paise": 147, "checks": 9})

    def test_non_fixture_mode_is_refused(self):
        self.err("preview", {"as_of": START, "ticket": self.ticket()}, "DENIED", env={"TRADING_MODE": "live"})
        self.err("quotes", {"account_ref": ZERODHA}, "DENIED", env={"TRADING_MODE": "sandbox"})

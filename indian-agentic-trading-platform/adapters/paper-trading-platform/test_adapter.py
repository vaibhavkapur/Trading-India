import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "paper-trading-platform"
NSE = "fixture:NSE:CASH:EQ:FIXCO"
BSE = "fixture:BSE:CASH:A:FIXCO"
ZER, UPS, OTH = "acct_zerodha_main", "acct_upstox_main", "acct_other_zerodha"
PARTICIPATION_PCT = 50   # component default fill model (asserted against the projection in ContractTest)


def rhu(a, b, c):
    """Integer round-half-up of a*b/c, as the component's charge schedule does."""
    return (a * b + c // 2) // c


def buy_charges(gross, exchange="NSE"):
    """Component schedule in-charges/2026-11-v1 for a CNC buy, recomputed independently (rates per 10 million)."""
    stt, stamp = rhu(gross, 10000, 10 ** 7), rhu(gross, 1500, 10 ** 7)
    txn, sebi = rhu(gross, 297 if exchange == "NSE" else 375, 10 ** 7), rhu(gross, 10, 10 ** 7)
    return stt + stamp + txn + sebi + rhu(txn + sebi, 18, 100)


def sell_charges(gross, exchange="NSE"):
    stt = rhu(gross, 10000, 10 ** 7)
    txn, sebi = rhu(gross, 297 if exchange == "NSE" else 375, 10 ** 7), rhu(gross, 10, 10 ** 7)
    return stt + txn + sebi + rhu(txn + sebi, 18, 100)


def reserve(quantity, limit_paise, exchange="NSE"):
    return quantity * limit_paise + buy_charges(quantity * limit_paise, exchange) + 200


def scenario_quotes(broker, listing):
    return [e for e in lib.Scenario().jsonl("quotes.jsonl")
            if e["event_type"] == "quote.observed" and e["source"]["broker"] == broker and e["payload"]["listing_id"] == listing]


def quote_request(ev):
    p = ev["payload"]
    return {"as_of": ev["received_at"], "observed_at": ev["occurred_at"], "quote_id": ev["event_id"], "listing_id": p["listing_id"],
            "source": ev["source"]["broker"], "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"], "bid_qty": p["bid_qty"],
            "ask_qty": p["ask_qty"], "last_paise": p["last_paise"]}


def transactions(state):
    """transaction_id -> {ledger_account: signed amount (debit positive)} with the double-entry check applied."""
    out = collections.OrderedDict()
    for e in state["ledger_entries"]:
        assert (e["debit_paise"] == 0) != (e["credit_paise"] == 0), e
        out.setdefault(e["transaction_id"], {})[e["ledger_account"]] = e["debit_paise"] - e["credit_paise"]
    return out


class Base(AdapterTestCase):
    component = C

    def setUp(self):   # every test starts from the opening state (module fixtures do not run under integration_test.py)
        assert call(C, "reset")["ok"]
        res = call(C, "start")
        assert res["ok"], res

    @classmethod
    def tearDownClass(cls):
        call(C, "stop")

    def submit(self, cid, account=ZER, listing=NSE, side="BUY", quantity=20, limit_paise=12400, as_of="2026-11-27T03:45:00Z"):
        return {"client_order_id": cid, "account_ref": account, "listing_id": listing, "side": side, "quantity": quantity,
                "limit_paise": limit_paise, "as_of": as_of}

    def account(self, state, ref):
        return [a for a in state["accounts"] if a["account_ref"] == ref][0]

    def assertBalanced(self, state):
        for doc in state["ledger_entries"]:
            self.assertValid("platform.ledger_entry/v1", doc)
        by_tx = collections.defaultdict(lambda: [0, 0])
        for doc in state["ledger_entries"]:
            by_tx[doc["transaction_id"]][0] += doc["debit_paise"]
            by_tx[doc["transaction_id"]][1] += doc["credit_paise"]
        self.assertTrue(by_tx)
        for tx, (debit, credit) in by_tx.items():
            self.assertEqual(debit, credit, tx)
            self.assertGreater(debit, 0, tx)


class ContractTest(Base):
    def test_version_health_capabilities_selftest(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.paper-trading/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["live_execution"], h["native"]["credential_guard_passed"], h["native"]["journal_replayed"]),
                         ("ok", "fixture", False, True, True))
        caps = self.ok("capabilities")
        self.assertEqual((caps["writes"], caps["listings"], caps["accounts"]), (["submit", "quote", "cancel"], [BSE, NSE], [OTH, UPS, ZER]))
        self.assertEqual((caps["native"]["fill_model"]["max_participation_pct"], caps["native"]["fill_model"]["latency_ms"], caps["native"]["max_stale_ms"]),
                         (PARTICIPATION_PCT, 50, self.scenario().json("policy.json")["risk"]["max_quote_age_ms"]))
        st = self.ok("selftest")
        opening = sum(a["opening_cash_paise"] for a in self.scenario().json("accounts.json")["accounts"] if a["paper_execution"])
        self.assertEqual((st["credential_guard_passed"], st["balanced"], st["debit_paise"], st["accounts"]), (True, True, opening, 3))

    def test_opening_balances_equal_accounts_json(self):
        s = self.ok("state")
        want = {a["account_ref"]: a["opening_cash_paise"] for a in self.scenario().json("accounts.json")["accounts"] if a["paper_execution"]}
        self.assertEqual(want, {ZER: 25000000, UPS: 10000000, OTH: 9900000})
        self.assertEqual({a["account_ref"]: (a["cash_paise"], a["reserved_paise"]) for a in s["accounts"]}, {k: (v, 0) for k, v in want.items()})
        self.assertEqual((s["orders"], s["fills"]), ([], []))
        self.assertBalanced(s)
        tx = transactions(s)
        self.assertEqual(len(tx), 3)
        for ref, cash in want.items():
            funding = [v for v in tx.values() if ref + "/ASSET:CASH" in v]
            self.assertEqual(funding, [{ref + "/ASSET:CASH": cash, ref + "/EQUITY:CAPITAL": -cash}])
        # the native account format cannot carry opening holdings: none are loaded, and the projection says which
        self.assertEqual(s["positions"], [])
        proj = self.ok("project")
        scenario_holdings = [(a["account_ref"], h["listing_id"], h["quantity"], h["free_quantity"], h["pledged_quantity"])
                             for a in self.scenario().json("accounts.json")["accounts"] if a["paper_execution"] for h in a["holdings"]]
        self.assertEqual(sorted((h["account_ref"], h["listing_id"], h["quantity"], h["free_quantity"], h["pledged_quantity"]) for h in proj["opening_holdings_not_loaded"]),
                         sorted(scenario_holdings))
        self.assertIn((ZER, NSE, 200, 160, 40), scenario_holdings)

    def test_projection_matches_scenario_listings(self):
        proj = self.ok("project")
        self.assertEqual(proj, self.ok("project"))
        for l in self.scenario().listings():
            if l["symbol"] == "FIXCO":
                self.assertEqual(proj["listing_to_native"][l["listing_id"]],
                                 {"native_instrument": "%s:CASH:FIXCO" % l["exchange"], "lot_size": l["lot_size"], "tick_size_paise": l["tick_paise"]})
        self.assertEqual(sorted(proj["listing_to_native"]), [BSE, NSE])
        self.assertEqual(proj["scenario_manifest_hash"], self.scenario().manifest_hash)

    def test_submit_and_fill_shapes(self):
        o = self.ok("submit", self.submit("co-shape", quantity=20, limit_paise=12400))
        self.assertRegex(o["paper_order_id"], r"^pe[0-9a-f]{8}-ORD-000001$")
        self.assertEqual((o["status"], o["order"]["reserved_cash_paise"], o["order"]["remaining_quantity"], o["order"]["effective_at"]),
                         ("ACCEPTED", reserve(20, 12400), 20, "2026-11-27T03:45:00.05Z"))
        ev = scenario_quotes("zerodha", NSE)[1]
        res = self.ok("quote", quote_request(ev))
        self.assertEqual(res["stale"], False)
        fill = res["fills"][0]
        self.assertEqual({k: fill[k] for k in ("execution_id", "client_order_id", "paper_order_id", "listing_id", "account_ref", "side", "quantity", "price_paise", "executed_at")},
                         {"execution_id": o["paper_order_id"].replace("ORD", "FILL"), "client_order_id": "co-shape", "paper_order_id": o["paper_order_id"],
                          "listing_id": NSE, "account_ref": ZER, "side": "BUY", "quantity": 20, "price_paise": ev["payload"]["ask_paise"], "executed_at": ev["received_at"]})
        self.assertRegex(fill["execution_id"], r"^[A-Za-z0-9_-]{1,64}$")   # usable as the OMS fill_id


class ScenarioTest(Base):
    def test_marketable_buy_fills_at_the_ask_with_balanced_ledger(self):
        o = self.ok("submit", self.submit("co-1", quantity=20, limit_paise=12400))
        ev = scenario_quotes("zerodha", NSE)[1]                       # 03:45:01Z, the first quote after the 50 ms latency
        ask = ev["payload"]["ask_paise"]
        self.assertLessEqual(ask, 12400)
        self.assertGreaterEqual(ev["payload"]["ask_qty"] * PARTICIPATION_PCT // 100, 20)
        res = self.ok("quote", quote_request(ev))
        gross, charges, held = 20 * ask, buy_charges(20 * ask), reserve(20, 12400)
        self.assertEqual([(f["quantity"], f["price_paise"], f["gross_value_paise"], f["charges_paise"], f["net_cash_delta_paise"], f["partial"]) for f in res["fills"]],
                         [(20, ask, gross, charges, -(gross + charges), False)])
        self.assertEqual(sum(v for k, v in res["fills"][0]["charges"].items() if k.endswith("_paise")), charges)
        s = self.ok("state")
        self.assertBalanced(s)
        acct = self.account(s, ZER)
        self.assertEqual((acct["cash_paise"], acct["reserved_paise"], acct["total_charges_paise"]), (25000000 - gross - charges, 0, charges))
        tx = list(transactions(s).values())
        zer = [t for t in tx if any(k.startswith(ZER + "/") for k in t)]
        self.assertEqual(zer, [{ZER + "/ASSET:CASH": 25000000, ZER + "/EQUITY:CAPITAL": -25000000},
                               {ZER + "/ASSET:CASH_RESERVED": held, ZER + "/ASSET:CASH": -held},
                               {ZER + "/ASSET:INVENTORY:NSE:CASH:FIXCO": gross, ZER + "/EXPENSE:CHARGES": charges,
                                ZER + "/ASSET:CASH_RESERVED": -held, ZER + "/ASSET:CASH": held - gross - charges}])
        self.assertEqual([(t["entry_type"], t["ref_id"]) for t in s["native"]["ledger_transactions"] if t["account_ref"] == ZER],
                         [("FUNDING", "FUND-" + ZER), ("ORDER_RESERVE", o["paper_order_id"]), ("FILL_CASH", res["fills"][0]["execution_id"])])
        self.assertEqual([(p["account_ref"], p["listing_id"], p["quantity"], p["avg_cost_paise"]) for p in s["positions"]], [(ZER, NSE, 20, ask)])
        self.assertEqual([(x["status"], x["filled_quantity"], x["remaining_quantity"], x["reserved_cash_paise"]) for x in s["orders"]], [("FILLED", 20, 0, 0)])
        self.assertEqual(s["fills"], res["fills"])

    def test_thin_ask_window_partial_fill_then_completion(self):
        window = [e for e in scenario_quotes("zerodha", NSE) if "2026-11-27T03:46:00Z" <= e["occurred_at"] <= "2026-11-27T03:46:15Z"]
        self.assertEqual((len(window), {e["payload"]["ask_qty"] for e in window}), (16, {30}))
        limit = 12300
        o = self.ok("submit", self.submit("co-thin", quantity=100, limit_paise=limit, as_of="2026-11-27T03:45:59.500Z"))
        expected, remaining, got = [], 100, []
        for ev in window:                                             # independent model: 50 % of displayed ask per quote
            if remaining and ev["payload"]["ask_paise"] <= limit:
                q = min(remaining, ev["payload"]["ask_qty"] * PARTICIPATION_PCT // 100)
                expected.append((q, ev["payload"]["ask_paise"], q < remaining))
                remaining -= q
        self.assertEqual((expected[0][0], expected[0][2], remaining), (15, True, 0))
        for i, ev in enumerate(window):
            res = self.ok("quote", quote_request(ev))
            got += [(f["quantity"], f["price_paise"], f["partial"]) for f in res["fills"]]
            if i == 0:
                first = self.ok("state")
                self.assertEqual([(x["status"], x["filled_quantity"], x["remaining_quantity"]) for x in first["orders"]], [("PARTIALLY_FILLED", 15, 85)])
                self.assertEqual(self.account(first, ZER)["reserved_paise"],
                                 reserve(100, limit) - rhu(reserve(100, limit), 15, 100))                   # proportional share consumed
        self.assertEqual(got, expected)
        self.assertEqual((sum(q for q, _, _ in got), len(got)), (100, 7))
        s = self.ok("state")
        self.assertBalanced(s)
        self.assertEqual([(x["paper_order_id"], x["status"], x["filled_quantity"], x["remaining_quantity"]) for x in s["orders"]],
                         [(o["paper_order_id"], "FILLED", 100, 0)])
        gross = sum(q * p for q, p, _ in expected)
        charges = sum(buy_charges(q * p) for q, p, _ in expected)                                            # charged per fill
        acct = self.account(s, ZER)
        self.assertEqual((acct["cash_paise"], acct["reserved_paise"], acct["total_charges_paise"]), (25000000 - gross - charges, 0, charges))
        self.assertEqual([(p["quantity"], p["avg_cost_paise"]) for p in s["positions"]], [(100, (gross + 50) // 100)])

    def test_repeated_quote_and_order_ids_do_not_execute_twice(self):
        req = self.submit("co-idem", quantity=20, limit_paise=12400)
        first = self.ok("submit", req)
        again = call(C, "submit", req)
        self.assertEqual((again["result"], again["evidence"]["idempotent_replay"]), (first, True))
        conflict = self.err("submit", dict(req, quantity=21), "CONFLICT")
        self.assertEqual(conflict["native"]["recorded_request"]["quantity"], 20)
        ev = scenario_quotes("zerodha", NSE)[1]
        q1 = call(C, "quote", quote_request(ev))
        q2 = call(C, "quote", quote_request(ev))
        self.assertEqual((q1["evidence"]["idempotent_replay"], q2["evidence"]["idempotent_replay"]), (False, True))
        self.assertEqual(q2["result"], q1["result"])
        self.assertEqual(len(q1["result"]["fills"]), 1)
        self.err("quote", dict(quote_request(ev), ask_paise=ev["payload"]["ask_paise"] + 5), "CONFLICT")
        # the scenario's duplicate delivery: zerodha NSE FIXCO second 10 arrives twice under one event_id
        ids = collections.Counter(e["event_id"] for e in scenario_quotes("zerodha", NSE))
        dup_id = [k for k, n in ids.items() if n == 2]
        self.assertEqual(len(dup_id), 1)
        self.ok("submit", self.submit("co-idem-2", quantity=10, limit_paise=12400, as_of="2026-11-27T03:45:09Z"))
        deliveries = [e for e in scenario_quotes("zerodha", NSE) if e["event_id"] == dup_id[0]]
        self.assertEqual(deliveries[0]["occurred_at"], "2026-11-27T03:45:10Z")
        d1 = self.ok("quote", quote_request(deliveries[0]))
        d2 = self.ok("quote", quote_request(deliveries[0]))
        self.assertEqual((len(d1["fills"]), d2), (1, d1))
        s = self.ok("state")
        self.assertEqual([(f["client_order_id"], f["quantity"]) for f in s["fills"]], [("co-idem", 20), ("co-idem-2", 10)])
        self.assertEqual([x["client_order_id"] for x in s["orders"]], ["co-idem", "co-idem-2"])
        self.assertEqual(s["native"]["journal_records"], 4)
        self.assertBalanced(s)

    def test_cancel_releases_the_remainder_and_keeps_fills(self):
        window = [e for e in scenario_quotes("zerodha", NSE) if "2026-11-27T03:46:00Z" <= e["occurred_at"] <= "2026-11-27T03:46:02Z"]
        o = self.ok("submit", self.submit("co-cxl", quantity=100, limit_paise=12300, as_of="2026-11-27T03:45:59.500Z"))
        fill = self.ok("quote", quote_request(window[0]))["fills"][0]
        self.assertEqual((fill["quantity"], fill["partial"]), (15, True))
        held = reserve(100, 12300)
        left = held - rhu(held, 15, 100)
        creq = {"paper_order_id": o["paper_order_id"], "as_of": "2026-11-27T03:46:00.500Z"}
        c = self.ok("cancel", creq)
        self.assertEqual({k: c[k] for k in ("status", "remaining_quantity", "filled_quantity", "cancelled_quantity", "client_order_id")},
                         {"status": "CANCELLED", "remaining_quantity": 0, "filled_quantity": 15, "cancelled_quantity": 85, "client_order_id": "co-cxl"})
        self.assertEqual(c["cancelled_at"], "2026-11-27T03:46:00.154Z")                                      # native rule: last engine clock + 100 ms
        again = call(C, "cancel", creq)
        self.assertEqual((again["result"], again["evidence"]["idempotent_replay"]), (c, True))
        self.assertEqual(self.ok("quote", quote_request(window[1])), {"fills": [], "stale": False, "native": {"quote_id": window[1]["event_id"], "fill_ids": []}})
        s = self.ok("state")
        self.assertBalanced(s)
        gross, charges = 15 * fill["price_paise"], buy_charges(15 * fill["price_paise"])
        acct = self.account(s, ZER)
        self.assertEqual((acct["cash_paise"], acct["reserved_paise"]), (25000000 - gross - charges, 0))
        release = list(transactions(s).values())[-1]
        self.assertEqual(release, {ZER + "/ASSET:CASH": left, ZER + "/ASSET:CASH_RESERVED": -left})
        self.assertEqual(s["native"]["ledger_transactions"][-1]["entry_type"], "ORDER_RELEASE")
        self.assertEqual([(f["execution_id"], f["quantity"]) for f in s["fills"]], [(fill["execution_id"], 15)])
        self.assertEqual([(p["quantity"]) for p in s["positions"]], [15])
        self.assertEqual(self.err("cancel", {"paper_order_id": o["paper_order_id"].replace("000001", "000002"), "as_of": "2026-11-27T03:46:03Z"}, "NOT_FOUND")["native"]["code"], "ORDER_NOT_FOUND")

    def test_insufficient_cash_and_holdings_are_rejected_natively(self):
        cash = [a for a in self.scenario().json("accounts.json")["accounts"] if a["account_ref"] == UPS][0]["opening_cash_paise"]
        self.assertGreater(1000 * 12300, cash)
        req = self.submit("co-poor", account=UPS, quantity=1000, limit_paise=12300)
        err = self.err("submit", req, "DENIED")
        self.assertEqual((err["native"]["code"], err["native"]["http_status"], err["native"]["order"]["status"], err["native"]["order"]["reject_code"]),
                         ("INSUFFICIENT_BUYING_POWER", 422, "REJECTED", "INSUFFICIENT_BUYING_POWER"))
        again = self.err("submit", req, "DENIED")                                                            # recorded rejection, not a second order
        self.assertEqual((again["native"]["idempotent_replay"], again["native"]["paper_order_id"]), (True, err["native"]["paper_order_id"]))
        # the scenario says acct_other_zerodha holds 75 FIXCO, but opening holdings cannot be loaded: a sell is refused natively
        naked = self.err("submit", self.submit("co-sell-0", account=OTH, side="SELL", quantity=10, limit_paise=12300), "DENIED")
        self.assertEqual(naked["native"]["code"], "INSUFFICIENT_POSITION")
        # buy 20, then selling 30 exceeds the free position while selling 20 is accepted and fills at the bid
        self.ok("submit", self.submit("co-buy", account=OTH, quantity=20, limit_paise=12400))
        ev = scenario_quotes("zerodha", NSE)[1]
        self.assertEqual(self.ok("quote", quote_request(ev))["fills"][0]["quantity"], 20)
        over = self.err("submit", self.submit("co-sell-30", account=OTH, side="SELL", quantity=30, limit_paise=12300, as_of="2026-11-27T03:45:01.500Z"), "DENIED")
        self.assertEqual(over["native"]["code"], "INSUFFICIENT_POSITION")
        self.ok("submit", self.submit("co-sell-20", account=OTH, side="SELL", quantity=20, limit_paise=12300, as_of="2026-11-27T03:45:01.600Z"))
        ev2 = scenario_quotes("zerodha", NSE)[2]
        sold = self.ok("quote", quote_request(ev2))["fills"]
        bid = ev2["payload"]["bid_paise"]
        self.assertEqual([(f["side"], f["quantity"], f["price_paise"], f["charges_paise"]) for f in sold], [("SELL", 20, bid, sell_charges(20 * bid))])
        s = self.ok("state")
        self.assertBalanced(s)
        self.assertEqual((self.account(s, UPS)["cash_paise"], self.account(s, UPS)["reserved_paise"]), (cash, 0))
        ask = ev["payload"]["ask_paise"]
        self.assertEqual(self.account(s, OTH)["cash_paise"], 9900000 - 20 * ask - buy_charges(20 * ask) + 20 * bid - sell_charges(20 * bid))
        self.assertEqual(self.account(s, OTH)["realized_pnl_paise"], 20 * (bid - ask))
        self.assertEqual([x["status"] for x in s["orders"]], ["REJECTED", "REJECTED", "FILLED", "REJECTED", "FILLED"])
        self.assertEqual([p["quantity"] for p in s["positions"]], [0])

    def test_restart_replays_the_journal_to_an_identical_state(self):
        window = [e for e in scenario_quotes("zerodha", NSE) if "2026-11-27T03:46:00Z" <= e["occurred_at"] <= "2026-11-27T03:46:03Z"]
        a = self.ok("submit", self.submit("co-r1", quantity=100, limit_paise=12300, as_of="2026-11-27T03:45:59.500Z"))
        self.err("submit", self.submit("co-r2", account=UPS, listing=BSE, quantity=7, limit_paise=12300, as_of="2026-11-27T03:45:59.600Z"), "INVALID_INPUT")
        for ev in window[:3]:
            self.ok("quote", quote_request(ev))
        self.ok("cancel", {"paper_order_id": a["paper_order_id"], "as_of": "2026-11-27T03:46:02.500Z"})
        before = self.ok("state")
        self.assertEqual((len(before["fills"]), before["native"]["journal_records"]), (3, 6))
        self.assertTrue(self.ok("stop")["stopped"])
        self.err("state", {}, "UNAVAILABLE")
        started = self.ok("start")
        self.assertEqual((started["replayed"], started["resolved_pending"], started["already_running"]), (6, 0, False))
        after = self.ok("state")
        self.assertEqual(after, before)                                # same orders, fills, ledger entries, hashes and balances
        self.assertEqual(after["native"]["combined_ledger_hash"], before["native"]["combined_ledger_hash"])
        self.assertBalanced(after)
        replayed = call(C, "quote", quote_request(window[0]))          # idempotency survives the restart
        self.assertEqual((replayed["evidence"]["idempotent_replay"], len(replayed["result"]["fills"])), (True, 1))
        self.assertEqual(self.ok("state"), before)
        nxt = self.ok("submit", self.submit("co-r3", quantity=5, limit_paise=12300, as_of="2026-11-27T03:46:03.500Z"))
        self.assertTrue(nxt["paper_order_id"].endswith("ORD-000003"))  # engine sequences continue where they were

    def test_stale_quote_does_not_fill(self):
        delayed = [e for e in scenario_quotes("dhan", BSE) if e["occurred_at"] >= "2026-11-27T03:45:40Z" or
                   (lib.parse_utc(e["received_at"]) - lib.parse_utc(e["occurred_at"])).total_seconds() > 5]
        ev = [e for e in delayed if (lib.parse_utc(e["received_at"]) - lib.parse_utc(e["occurred_at"])).total_seconds() > 5][0]
        lag = (lib.parse_utc(ev["received_at"]) - lib.parse_utc(ev["occurred_at"])).total_seconds()
        self.assertGreater(lag, 40)                                    # the scenario's delayed source: 45 s behind
        limit = (ev["payload"]["ask_paise"] // 10 + 5) * 10
        self.ok("submit", self.submit("co-stale", account=UPS, listing=BSE, quantity=5, limit_paise=limit, as_of="2026-11-27T03:45:30Z"))
        res = self.ok("quote", quote_request(ev))
        self.assertEqual((res["stale"], res["fills"]), (True, []))
        s = self.ok("state")
        self.assertEqual((s["fills"], [(x["status"], x["filled_quantity"]) for x in s["orders"]]), ([], [("ACCEPTED", 0)]))
        fresh = dict(quote_request(ev), quote_id="fresh-1", observed_at=ev["received_at"])
        got = self.ok("quote", fresh)
        self.assertEqual((got["stale"], [(f["quantity"], f["price_paise"]) for f in got["fills"]]), (False, [(5, ev["payload"]["ask_paise"])]))
        self.assertEqual(self.account(self.ok("state"), UPS)["total_charges_paise"], buy_charges(5 * ev["payload"]["ask_paise"], "BSE"))


class ErrorPathTest(Base):
    def test_lot_tick_and_session_rejections_keep_native_codes(self):
        lot = self.err("submit", self.submit("co-lot", account=UPS, listing=BSE, quantity=7, limit_paise=12300), "INVALID_INPUT")
        self.assertEqual((lot["native"]["code"], lot["native"]["details"], lot["native"]["order"]["status"]), ("INVALID_LOT_SIZE", {"lot_size": "5"}, "REJECTED"))
        tick = self.err("submit", self.submit("co-tick", account=UPS, listing=BSE, quantity=10, limit_paise=12305), "INVALID_INPUT")
        self.assertEqual((tick["native"]["code"], tick["native"]["details"]), ("INVALID_TICK_SIZE", {"tick_size_paise": "10"}))
        closed = self.err("submit", self.submit("co-closed", quantity=10, limit_paise=12300, as_of="2026-11-27T10:30:00Z"), "DENIED")
        self.assertEqual(closed["native"]["code"], "MARKET_CLOSED")
        s = self.ok("state")
        self.assertEqual([(x["client_order_id"], x["status"], x["reject_code"]) for x in s["orders"]],
                         [("co-lot", "REJECTED", "INVALID_LOT_SIZE"), ("co-tick", "REJECTED", "INVALID_TICK_SIZE"), ("co-closed", "REJECTED", "MARKET_CLOSED")])
        self.assertEqual({a["account_ref"]: a["reserved_paise"] for a in s["accounts"]}, {ZER: 0, UPS: 0, OTH: 0})

    def test_requests_outside_the_projection_never_reach_the_engine(self):
        self.err("submit", self.submit("co-x1", account="acct_groww_main"), "NOT_FOUND")
        self.err("submit", self.submit("co-x2", account="acct_nobody"), "NOT_FOUND")
        self.err("submit", self.submit("co-x3", listing="fixture:NSE:CASH:EQ:DEMOBANK"), "UNSUPPORTED")
        self.err("submit", self.submit("co-x4", side="SHORT"), "INVALID_INPUT")
        self.err("submit", self.submit("co-x5", quantity=0), "INVALID_INPUT")
        self.err("submit", self.submit("co-x6", as_of="2026-11-27 09:15"), "INVALID_INPUT")
        self.err("submit", dict(self.submit("co-x7"), limit_paise=123.5), "INVALID_INPUT")
        self.err("quote", {"as_of": "2026-11-27T03:45:01Z", "quote_id": "qx", "listing_id": "fixture:NSE:CASH:EQ:DEMOBANK", "source": "zerodha",
                           "bid_paise": 1, "ask_paise": 2, "bid_qty": 1, "ask_qty": 1, "last_paise": 1}, "UNSUPPORTED")
        self.err("cancel", {"paper_order_id": "ORD-000001", "as_of": "2026-11-27T03:45:01Z"}, "INVALID_INPUT")
        self.err("cancel", {"paper_order_id": "pe00000000-ORD-000001", "as_of": "2026-11-27T03:45:01Z"}, "NOT_FOUND")   # another ledger epoch
        s = self.ok("state")
        self.assertEqual((s["orders"], s["native"]["journal_records"]), ([], 0))

    def test_native_quote_and_cancel_errors(self):
        crossed = {"as_of": "2026-11-27T03:45:01Z", "quote_id": "q-crossed", "listing_id": NSE, "source": "zerodha",
                   "bid_paise": 12400, "ask_paise": 12350, "bid_qty": 10, "ask_qty": 10, "last_paise": 12350}
        err = self.err("quote", crossed, "INVALID_INPUT")
        self.assertEqual((err["native"]["code"], err["native"]["http_status"]), ("INVALID_INPUT", 400))
        o = self.ok("submit", self.submit("co-done", quantity=20, limit_paise=12400))
        self.ok("quote", quote_request(scenario_quotes("zerodha", NSE)[1]))
        filled = self.err("cancel", {"paper_order_id": o["paper_order_id"], "as_of": "2026-11-27T03:45:02Z"}, "CONFLICT")
        self.assertEqual((filled["native"]["code"], filled["native"]["details"]["status"]), ("INVALID_ORDER_STATE", "FILLED"))
        missing = {"as_of": "2026-11-27T03:45:03Z", "quote_id": "q-noask", "listing_id": NSE, "source": "groww",
                   "bid_paise": 12340, "ask_paise": None, "bid_qty": 10, "ask_qty": None, "last_paise": 12345}
        self.ok("submit", self.submit("co-noask", quantity=5, limit_paise=12400, as_of="2026-11-27T03:45:02.500Z"))
        self.assertEqual(self.ok("quote", missing)["fills"], [])     # a missing ask side fills nothing
        self.assertEqual(len(self.ok("state")["fills"]), 1)

    def test_disabled_native_paths_and_modes_are_unreachable(self):
        for op in ("replay", "demo", "report", "ws", "market_order"):
            self.err(op, {}, "UNSUPPORTED")
        self.err("submit", dict(self.submit("co-mkt"), order_type="MARKET"), "UNSUPPORTED")
        self.err("submit", dict(self.submit("co-mis"), product="MIS"), "UNSUPPORTED")
        self.assertEqual(self.ok("state")["orders"], [])
        for m in ("live", "live_read_only", "sandbox"):
            self.err("submit", self.submit("co-live"), "DENIED", env={"TRADING_MODE": m})
        self.err("start", {}, "NOT_BUILT", env={"TRADING_MODE": "paper"})   # the engine mode is compiled in; no silent mode switch

    def test_interrupted_command_blocks_until_restart_replays_it(self):
        self.ok("submit", self.submit("co-a", quantity=20, limit_paise=12400))
        journal = lib.run_dir(C) / "journal.jsonl"
        ev = scenario_quotes("zerodha", NSE)[1]
        q = quote_request(ev)
        native = {"path": "/api/quotes", "body": {"clock_utc": q["as_of"], "quote": {
            "id": q["quote_id"], "source": q["source"], "instrument_id": "NSE:CASH:FIXCO", "bid_paise": q["bid_paise"], "ask_paise": q["ask_paise"],
            "last_paise": q["last_paise"], "bid_size": q["bid_qty"], "ask_size": q["ask_qty"], "observed_at_utc": q["observed_at"], "ingested_at_utc": q["as_of"]}}}
        with open(journal, "a") as fh:                                 # an adapter call that died after its write-ahead intent
            fh.write(json.dumps({"phase": "intent", "n": 2, "kind": "quote", "key": q["quote_id"], "request": q, "native": native}) + "\n")
        blocked = self.err("state", {}, "UNAVAILABLE")
        self.assertEqual(blocked["native"], {"pending_record": 2})
        self.err("quote", q, "UNAVAILABLE")
        self.assertEqual(self.ok("health")["status"], "degraded")
        self.ok("stop")
        started = self.ok("start")
        self.assertEqual((started["replayed"], started["resolved_pending"]), (2, 1))
        s = self.ok("state")
        self.assertEqual([(f["client_order_id"], f["quantity"], f["price_paise"]) for f in s["fills"]], [("co-a", 20, ev["payload"]["ask_paise"])])
        again = call(C, "quote", q)                                    # the resolved command now answers repeats from the journal
        self.assertEqual((again["evidence"]["idempotent_replay"], again["result"]["fills"]), (True, s["fills"]))

    def test_ops_fail_unavailable_when_the_daemon_is_down(self):
        self.assertTrue(self.ok("stop")["stopped"])
        self.err("submit", self.submit("co-down"), "UNAVAILABLE")
        self.err("health", {}, "UNAVAILABLE")
        self.err("state", {}, "UNAVAILABLE")
        self.assertTrue(self.ok("start")["running"])
        self.assertEqual(self.ok("state")["orders"], [])

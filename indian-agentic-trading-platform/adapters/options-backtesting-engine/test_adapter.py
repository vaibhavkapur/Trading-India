import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402
from platform_contracts import canon  # noqa: E402

C = "options-backtesting-engine"
THIN, OTHER = "NIFTY-20261215-25500-CE", "NIFTY-20261215-25700-CE"
CROSSED, STALE, REVISED = "NIFTY-20261215-26400-CE", "NIFTY-20261215-23600-PE", "NIFTY-20261231-25000-CE"
SETTLED = "NIFTY-20261125-25000-CE"
FIXING_SPOT = 2518000          # the adapter's synthetic settlement fixing for 2026-11-25, as recorded in projection.json


def chain():
    doc = lib.Scenario().json("options_chain.json")
    return doc, {r["contract_id"]: r for r in doc["contracts"]}


def leg(cid, side, lots):
    return {"contract_id": cid, "side": side, "lots": lots}


def req(legs, policy="atomic", exit_="expiry"):
    return {"intents": [{"legs": legs}], "policy": policy, "exit": exit_}


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.options-backtesting-engine/v1")
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["native"]["input_records"], {"contracts": 188, "quotes": 185, "fixings": 1})
        self.assertEqual(self.ok("capabilities")["writes"], [])

    def test_job_shape_and_deterministic_result_hash(self):
        r = req([leg(THIN, "buy", 5), leg(OTHER, "sell", 5)], "partial")
        a, b = self.ok("backtest", r), self.ok("backtest", r)
        self.assertEqual(sorted(a), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(a["research_only"], True)
        self.assertEqual(a["manifest"]["result_hash"], canon.hash_value(a["result"]))
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["manifest"]["data_manifest_hash"], b["manifest"]["data_manifest_hash"])
        self.assertEqual(a["result"]["intents"][0]["native"]["run_id"], b["result"]["intents"][0]["native"]["run_id"])
        other = self.ok("backtest", req([leg(THIN, "buy", 5), leg(OTHER, "sell", 5)], "atomic"))
        self.assertNotEqual(other["manifest"]["result_hash"], a["manifest"]["result_hash"])
        res = a["result"]
        self.assertEqual((res["decision_at"], res["policy"], res["exit"]), (chain()[0]["as_of"], "partial", "expiry"))
        for f in res["intents"][0]["fills"]:
            self.assertEqual(f["units"], f["lots"] * f["lot_size_units"])
            for k in ("price_paise", "cash_paise", "fee_paise", "margin_paise"):
                self.assertIsInstance(f[k], int)


class ScenarioTest(AdapterTestCase):
    component = C

    def test_thin_ask_leg_is_blocked_when_atomic_and_partially_filled_when_partial(self):
        doc, by = chain()
        self.assertEqual((by[THIN]["ask_lots"], by[THIN]["scenario_fault"]), (3, "thin_ask_depth"))
        self.assertGreaterEqual(by[OTHER]["bid_lots"], 5)
        legs = [leg(THIN, "buy", 5), leg(OTHER, "sell", 5)]
        atomic = self.ok("backtest", req(legs, "atomic"))["result"]["intents"][0]
        self.assertEqual((atomic["entry"], atomic["requested_lots"], atomic["filled_lots"], atomic["fills"]), ("blocked", 10, 0, []))
        self.assertIn({"stage": "entry", "contract_id": THIN, "code": "INSUFFICIENT_DEPTH"}, atomic["issues"])
        self.assertEqual([l["residual_unfilled_units"] for l in atomic["legs"]], [250, 250])
        self.assertEqual(atomic["known_cash_change_paise"], 0)

        partial = self.ok("backtest", req(legs, "partial"))["result"]["intents"][0]
        self.assertEqual((partial["entry"], partial["requested_lots"], partial["filled_lots"]), ("partial", 10, 8))
        thin, other = partial["legs"]
        self.assertEqual(thin, {"contract_id": THIN, "side": "buy", "lot_size_units": 50, "requested_lots": 5, "filled_lots": 3,
                                "requested_units": 250, "filled_units": 150, "residual_unfilled_units": 100,
                                "entry_price_paise": by[THIN]["ask_paise"], "issue_codes": ["INSUFFICIENT_DEPTH"]})
        self.assertEqual((other["filled_lots"], other["filled_units"], other["residual_unfilled_units"], other["issue_codes"]), (5, 250, 0, []))
        self.assertEqual(other["entry_price_paise"], by[OTHER]["bid_paise"])
        # multi-leg partial execution: the spread is left lopsided, 250 short units against 150 long
        rx = partial["residual_exposure"]
        self.assertEqual((rx["any_unfilled"], rx["legs_filled_in_unequal_proportion"]), (True, True))
        self.assertEqual(rx["unfilled_units_by_leg"], [{"contract_id": THIN, "side": "buy", "units": 100}, {"contract_id": OTHER, "side": "sell", "units": 0}])
        self.assertEqual(rx["filled_signed_units_by_leg"], [{"contract_id": THIN, "signed_units": 150}, {"contract_id": OTHER, "signed_units": -250}])
        # cash: pay the ask on 150 units, receive the bid on 250 units, zero fees
        self.assertEqual(partial["known_cash_change_paise"], -by[THIN]["ask_paise"] * 150 + by[OTHER]["bid_paise"] * 250)
        self.assertEqual(partial["entry_margin_paise"], 250 * 300000)

    def test_unsettled_expiry_has_null_pnl_not_zero(self):
        for cid in (THIN, "NIFTY-20261231-25200-PE"):
            t = self.ok("backtest", req([leg(cid, "buy", 1)]))["result"]["intents"][0]
            self.assertEqual(t["entry"], "full")
            self.assertIsNone(t["net_pnl_paise"])
            self.assertEqual((t["open_contracts"], t["settlements"]), ([cid], []))
            self.assertIn({"stage": "expiry", "contract_id": cid, "code": "OPEN_POSITION"}, t["issues"])
            self.assertNotEqual(t["known_cash_change_paise"], 0)        # the premium paid is known; the outcome is not
        res = self.ok("backtest", req([leg(THIN, "buy", 1)]))["result"]
        self.assertEqual(res["expiries_without_fixing"], ["2026-12-15", "2026-12-31"])

    def test_settled_long_call_pnl_by_hand(self):
        doc, by = chain()
        row = by[SETTLED]
        self.assertEqual((row["ask_paise"], row["strike_paise"], row["lot_size"]), (14070, 2500000, 50))
        res = self.ok("backtest", req([leg(SETTLED, "buy", 2)]))["result"]
        self.assertEqual(res["settlement_fixings"], [{"expiry": "2026-11-25", "fixing_id": "synthetic-settlement-fixing-20261125",
                                                      "spot_paise": FIXING_SPOT, "synthetic": True,
                                                      "note": res["settlement_fixings"][0]["note"]}])
        t = res["intents"][0]
        units = 2 * 50
        want = (FIXING_SPOT - 2500000) * units - 14070 * units          # intrinsic 180.00 x 100 - premium 140.70 x 100 = 3,930.00
        self.assertEqual(want, 393000)
        self.assertEqual((t["entry"], t["net_pnl_paise"], t["fees_paise"], t["open_contracts"]), ("full", want, 0, []))
        self.assertEqual(t["settlements"], [{"contract_id": SETTLED, "fixing_id": "synthetic-settlement-fixing-20261125", "method": "cash",
                                             "cash_paise": 18000 * units, "economic_value_paise": 18000 * units,
                                             "available_at": "2026-11-25T10:05:00Z", "synthetic_fixing": True}])
        # a short put at the same strike expires worthless at this fixing and keeps the bid premium
        put = by["NIFTY-20261125-25000-PE"]
        t2 = self.ok("backtest", req([leg("NIFTY-20261125-25000-PE", "sell", 1)]))["result"]["intents"][0]
        self.assertEqual(t2["net_pnl_paise"], put["bid_paise"] * 50)

    def test_faulted_rows_lot_revision_and_projection(self):
        doc, by = chain()
        crossed = self.ok("backtest", req([leg(CROSSED, "buy", 1)]))["result"]["intents"][0]       # quote withheld: never filled off a crossed book
        self.assertEqual((crossed["entry"], crossed["legs"][0]["issue_codes"], crossed["quoted_legs"]), ("blocked", ["MISSING_QUOTE"], 0))
        stale = self.ok("backtest", req([leg(STALE, "buy", 1)]))["result"]["intents"][0]            # 3 h old against max_quote_age_seconds=60
        self.assertEqual((stale["entry"], stale["legs"][0]["issue_codes"]), ("blocked", ["STALE_INPUT"]))
        revised = self.ok("backtest", req([leg(REVISED, "buy", 2)]))["result"]["intents"][0]
        self.assertEqual((revised["legs"][0]["lot_size_units"], revised["legs"][0]["filled_units"], revised["fills"][0]["units"]), (65, 130, 130))
        self.assertEqual(revised["known_cash_change_paise"], -by[REVISED]["ask_paise"] * 130)
        proj, again = self.ok("project"), self.ok("project")
        self.assertEqual(proj["input_files"], again["input_files"])
        self.assertEqual(sorted(f["contract_id"] for f in proj["filtered"]), ["NIFTY-20261119-25000-CE", "NIFTY-20261119-25000-PE", CROSSED])
        self.assertIn("crossed", next(f["reason"] for f in proj["filtered"] if f["contract_id"] == CROSSED))
        self.assertEqual(proj["version_id_to_contract"][REVISED + ".v2"], {"contract_id": REVISED, "lot_size": 65, "expiry": "2026-12-31"})
        self.assertEqual(proj["settlement_fixings"][0]["spot_paise"], FIXING_SPOT)

    def test_early_exit_cannot_fill_on_a_single_snapshot_and_several_intents_run_independently(self):
        res = self.ok("backtest", {"intents": [{"legs": [leg(SETTLED, "buy", 1)]}, {"legs": [leg(THIN, "buy", 1)]}],
                                   "policy": "atomic", "exit": "early"})["result"]
        first, second = res["intents"]
        self.assertEqual([t["index"] for t in res["intents"]], [0, 1])
        self.assertIn({"stage": "exit", "contract_id": SETTLED, "code": "STALE_INPUT"}, first["issues"])
        self.assertEqual([f["stage"] for f in first["fills"]], ["entry"])
        self.assertEqual(first["net_pnl_paise"], (FIXING_SPOT - 2500000 - 14070) * 50)   # rode to expiry
        self.assertIsNone(second["net_pnl_paise"])


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_rejections_surface_with_their_native_code(self):
        expired = self.err("backtest", req([leg("NIFTY-20261119-25000-CE", "buy", 1)]), "INVALID_INPUT")   # expiry before the decision instant
        self.assertEqual((expired["native"]["native_code"], expired["native"]["exit_code"]), ("INVALID_INPUT", 1))
        self.assertIn("episode times", expired["message"])
        policy = self.err("backtest", req([leg(THIN, "buy", 1)], policy="best_effort"), "UNSUPPORTED")
        self.assertEqual(policy["native"]["native_code"], "MISSING_CAPABILITY")
        for bad in (leg(THIN, "BUY", 1), leg(THIN, "buy", 0), leg(THIN, "buy", "1")):
            self.assertEqual(self.err("backtest", req([bad]), "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")
        dup = self.err("backtest", req([leg(THIN, "buy", 1), leg(THIN, "sell", 1)]), "INVALID_INPUT")
        self.assertIn("repeated leg", dup["message"])

    def test_unlisted_and_cross_expiry_legs_are_native_issues_not_fills(self):
        t = self.ok("backtest", req([leg("NIFTY-20261215-25050-CE", "buy", 1)]))["result"]["intents"][0]
        self.assertEqual((t["entry"], t["fills"], t["legs"][0]["issue_codes"]), ("blocked", [], ["NO_ELIGIBLE_CONTRACT"]))
        self.assertIsNone(t["legs"][0]["lot_size_units"])                 # unknown contract: no lot size is invented
        self.assertIsNone(t["legs"][0]["residual_unfilled_units"])
        mixed = self.ok("backtest", req([leg(THIN, "buy", 1), leg("NIFTY-20261231-25500-CE", "sell", 1)], "partial"))["result"]["intents"][0]
        self.assertEqual([l["issue_codes"] for l in mixed["legs"]], [[], ["NO_ELIGIBLE_CONTRACT"]])
        self.assertEqual(mixed["entry"], "partial")

    def test_invalid_requests_and_no_order_ops(self):
        self.err("backtest", {"intents": [], "policy": "atomic", "exit": "expiry"}, "INVALID_INPUT")
        self.err("backtest", {"intents": [{"legs": [leg(THIN, "buy", 1)]}]}, "INVALID_INPUT")
        self.err("backtest", {"intents": [{"legs": [{"contract_id": THIN, "side": "buy", "quantity": 50}]}], "policy": "atomic", "exit": "expiry"}, "INVALID_INPUT")
        self.err("backtest", dict(req([leg(THIN, "buy", 1)]), capital=1), "INVALID_INPUT")
        self.err("backtest", req([leg("FIXCO", "buy", 1)]), "INVALID_INPUT")
        for op in ("place", "order", "execute"):
            self.err(op, {}, "UNSUPPORTED")

    def test_non_fixture_mode_is_refused(self):
        self.err("backtest", req([leg(THIN, "buy", 1)]), "DENIED", env={"TRADING_MODE": "live"})

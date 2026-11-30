import csv
import decimal
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "equity-backtesting-platform"
D = decimal.Decimal
CASH = 100000000          # INR 10,00,000.00
LAST = "2026-11-26"
MICRO = re.compile(r"^-?(0|[1-9][0-9]*)\.[0-9]{4}$")
DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?$")
STEEL, OLD, FIX, BANK = ("fixture:NSE:CASH:EQ:" + s for s in ("DEMOSTEEL", "OLDDEMO", "FIXCO", "DEMOBANK"))


def bars(sc, symbol):
    with open(sc.path("generated/bars.csv"), newline="") as fh:
        return {r["session"]: r for r in csv.DictReader(fh) if r["symbol"] == symbol}


def paise(micro: str) -> D:
    return D(micro) * 100


def half_up_paise(notional_micro: str, ppm: int) -> D:
    """ppm of traded value, rounded half-up to one paisa, as a rupee Decimal."""
    return (D(notional_micro) * ppm / 1000000).quantize(D("0.01"), rounding=decimal.ROUND_HALF_UP)


def schedule(sc, broker, exchange="NSE"):
    s = next(x for x in sc.json("policy.json")["fees"]["schedules"] if x["broker"] == broker and x["exchange"] == exchange)
    return {c["name"]: c for c in s["components"]}, s["schedule_id"]


class Base(AdapterTestCase):
    component = C

    def bt(self, **req):
        req.setdefault("initial_cash_paise", CASH)
        return self.ok("backtest", req)


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.equity-backtesting-platform/v1")
        h = self.ok("health")
        hist = self.scenario().manifest["research_datasets"]["equity_history"]
        self.assertEqual((h["status"], h["native"]["first_session"], h["native"]["last_session"]), ("ok", hist["first_session"], hist["last_session"]))
        caps = self.ok("capabilities")
        self.assertEqual((caps["reads"], caps["writes"], caps["native"]["strategies"]), (["backtest"], [], ["equal_weight_hold", "momentum_rotation"]))
        self.assertEqual(len(caps["native"]["symbols"]), 61)

    def test_job_result_shape_units_and_no_floats(self):
        r = self.bt(strategy_id="equal_weight_hold", symbols=["FIXCO", "DEMOTECH"], start="2026-09-01", end=LAST)
        self.assertEqual(sorted(r), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(r["research_only"], True)
        m, res = r["manifest"], r["result"]
        self.assertEqual(m["result_hash"], lib.canon.hash_value(res))
        self.assertEqual((m["native_schema"], m["seed"]), ("1.0.0", self.scenario().manifest["seed"]))
        self.assertEqual((m["native_run_id"], m["native_result_hash"]), (res["native"]["run_id"], res["native"]["result_hash"]))
        self.assertRegex(m["native_result_hash"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(m["data_manifest_hash"], res["native"]["dataset_content_hash"])
        self.assertEqual(m["temporal_splits"][0], {"name": "backtest_window", "role": "in_sample_single_path", "start": "2026-09-01", "end": LAST,
                                                   "sessions": res["window"]["sessions"]})
        self.assertEqual(m["temporal_splits"][1]["role"], "none")           # no out-of-sample split exists for a single run
        for k in ("total_return", "cagr", "annualised_volatility", "sharpe"):
            self.assertIsInstance(res["metrics"][k], str)
            self.assertRegex(res["metrics"][k], DECIMAL)
        self.assertRegex(res["drawdown"]["max_drawdown"], DECIMAL)

        def walk(node, path=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from walk(v, path + "/" + k)
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    yield from walk(v, "%s[%d]" % (path, i))
            else:
                yield path, node
        money = [(p, v) for p, v in walk(res) if "_micro_inr" in p]
        self.assertGreater(len(money), 300)
        for p, v in money:
            self.assertTrue(v is None or (isinstance(v, str) and MICRO.match(v)), (p, v))
        for p, v in walk(r):
            self.assertNotIsInstance(v, float, p)
        self.assertEqual(res["metrics"]["initial_cash_micro_inr"], "1000000.0000")
        self.assertEqual(len(res["equity_curve"]), res["window"]["sessions"])
        self.assertIs(res["simulated"], True)
        self.assertIs(res["reconciliation"]["reconciled"], True)
        self.assertIn("not a forecast, not advice and never an order", " ".join(r["limitations"]))
        self.assertIn("FEE_RATES_UNVERIFIED", [c["code"] for c in res["caveats"]])

    def test_same_parameters_twice_are_identical(self):
        req = dict(strategy_id="momentum_rotation", symbols=["FIXCO", "DEMOBANK", "DEMOSTEEL", "DEMOTECH", "SYN001", "SYN002", "SYN003"],
                   start="2025-06-02", end=LAST, seed=7)
        a, b = self.bt(**req), self.bt(**req)
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["result"]["native"]["result_hash"], b["result"]["native"]["result_hash"])
        self.assertEqual(a["result"]["native"]["run_id"], b["result"]["native"]["run_id"])
        self.assertEqual(a["result"], b["result"])
        self.assertEqual((a["result"]["seed"], a["manifest"]["seed"]), (7, 7))
        self.assertGreater(a["result"]["trade_count"], 3)                   # a rotation, not a single purchase
        self.assertEqual(a["result"]["trade_count"], len(a["result"]["fills"]))
        self.assertIn("SELL", {f["side"] for f in a["result"]["fills"]})
        # a different window is a different native run
        c = self.bt(**dict(req, start="2025-07-01"))
        self.assertNotEqual(c["result"]["native"]["run_id"], a["result"]["native"]["run_id"])


class ScenarioTest(Base):
    def test_projection_covers_the_scenario_history(self):
        sc = self.scenario()
        proj = json.loads((lib.run_dir(C) / "projection.json").read_text())
        with open(sc.path("generated/bars.csv")) as fh:
            rows = sum(1 for _ in fh) - 1
        self.assertEqual(proj["native_validation"]["bars"], rows)
        self.assertEqual(sum(m["bars"] for m in proj["symbols"].values()), rows)
        self.assertEqual((proj["first_session"], proj["last_session"]), ("2021-11-15", LAST))
        self.assertEqual(proj["scenario_manifest_hash"], sc.manifest_hash)
        self.assertEqual(proj["symbols"]["OLDDEMO"]["delisted_on"], "2026-11-20")       # first non-trading date after the last session 2026-11-19
        self.assertEqual(sorted((a["action_type"], a["ex_date"]) for a in proj["corporate_actions"]),
                         [("DELISTING", "2026-11-20"), ("DIVIDEND", "2026-08-20"), ("SPLIT", "2026-10-15")])
        fm = proj["fee_schedule_mapping"]["zerodha"]["fee-zerodha-nse-delivery"]
        self.assertEqual({k: v["rate_bps"] for k, v in fm["components"].items()},
                         {"brokerage": "0", "stt": "10", "exchange_txn": "0.3", "sebi": "0.01", "stamp_duty": "1.5"})
        self.assertEqual(fm["not_representable"], ["dp_charges (flat 1580 paise on SELL)", "gst base component dp_charges"])
        self.assertIs(fm["components"]["stt"]["rounding_differs"], True)
        for rel, sha in list(proj["input_files"].items())[:12]:
            self.assertEqual(lib.file_sha256(lib.run_dir(C) / rel), sha)

    def test_split_does_not_create_a_fifty_percent_loss(self):
        sc = self.scenario()
        raw = bars(sc, "DEMOSTEEL")
        self.assertEqual((int(raw["2026-10-14"]["close_paise"]), int(raw["2026-10-15"]["close_paise"])), (31700, 15850))   # the raw price halves
        res = self.bt(strategy_id="equal_weight_hold", symbols=["DEMOSTEEL"], start="2026-10-01", end="2026-10-30")["result"]
        self.assertEqual(res["trade_count"], 1)
        buy = res["fills"][0]
        self.assertEqual((buy["side"], buy["session_date"], buy["listing_id"]), ("BUY", "2026-10-05", STEEL))
        # next session's open, moved against the buyer to the listing's 5 paise tick by the component (316.86 -> 316.90)
        tick = next(l["tick_paise"] for l in sc.listings() if l["listing_id"] == STEEL)
        open_paise = int(raw["2026-10-05"]["open_paise"])
        self.assertEqual((tick, open_paise), (5, 31686))
        self.assertEqual(paise(buy["price_micro_inr"]), -(-open_paise // tick) * tick)
        self.assertEqual(paise(buy["slippage_micro_inr"]), buy["quantity"] * (-(-open_paise // tick) * tick - open_paise))
        q = buy["quantity"]
        self.assertEqual(res["corporate_actions"], [{"action_id": "ca_demosteel_split_2026", "listing_id": STEEL, "action_type": "SPLIT",
                                                     "session_date": "2026-10-15", "quantity_before": q, "quantity_after": 2 * q, "ratio": "2:1",
                                                     "pay_date": None, "cash_micro_inr": "0.0000"}])
        self.assertEqual(res["final_positions"], {STEEL: 2 * q})
        curve = {e["session_date"]: e for e in res["equity_curve"]}
        cash = D(curve["2026-10-14"]["cash_micro_inr"])
        self.assertEqual(D(curve["2026-10-14"]["equity_micro_inr"]), cash + q * D(31700) / 100)
        self.assertEqual(D(curve["2026-10-15"]["equity_micro_inr"]), cash + 2 * q * D(15850) / 100)
        self.assertEqual(curve["2026-10-15"]["equity_micro_inr"], curve["2026-10-14"]["equity_micro_inr"])                 # 2 x 158.50 = 317.00
        eq = [D(e["equity_micro_inr"]) for e in res["equity_curve"]]
        worst = min((b - a) / a for a, b in zip(eq, eq[1:]))
        self.assertGreater(worst, D("-0.02"))
        self.assertGreater(D(res["metrics"]["worst_session_return"]), D("-0.02"))
        self.assertLess(D(res["drawdown"]["max_drawdown"]), D("0.1"))

    def test_delisted_holding_is_frozen_at_its_last_mark(self):
        sc = self.scenario()
        last_close = int(bars(sc, "OLDDEMO")["2026-11-19"]["close_paise"])
        self.assertEqual(last_close, 4300)
        res = self.bt(strategy_id="equal_weight_hold", symbols=["OLDDEMO", "FIXCO"], start="2026-11-02", end=LAST)["result"]
        q = next(f for f in res["fills"] if f["listing_id"] == OLD)["quantity"]
        fq = next(f for f in res["fills"] if f["listing_id"] == FIX)["quantity"]
        self.assertEqual(len(res["delistings"]), 1)
        d = res["delistings"][0]
        frozen = q * D(last_close) / 100
        self.assertEqual((d["listing_id"], d["session_date"], d["quantity"], d["resolution"]), (OLD, "2026-11-20", q, "FROZEN_AT_LAST_MARK"))
        self.assertEqual((D(d["last_mark_micro_inr"]), D(d["carried_value_micro_inr"])), (D("43"), frozen))
        self.assertEqual((d["terminal_value_micro_inr"], d["proceeds_micro_inr"], d["realized_pnl_micro_inr"]), (None, None, None))   # nothing invented
        curve = {e["session_date"]: e for e in res["equity_curve"]}
        self.assertEqual(D(curve["2026-11-19"]["frozen_value_micro_inr"]), 0)
        fix = bars(sc, "FIXCO")
        for day in ("2026-11-20", "2026-11-23", LAST):                         # carried unchanged; only FIXCO is still marked to market
            e = curve[day]
            self.assertEqual(D(e["frozen_value_micro_inr"]), frozen)
            self.assertEqual(D(e["positions_value_micro_inr"]), fq * D(int(fix[day]["close_paise"])) / 100)
            self.assertEqual(D(e["equity_micro_inr"]), D(e["cash_micro_inr"]) + D(e["positions_value_micro_inr"]) + frozen)
        self.assertEqual(res["final_positions"], {FIX: fq})                    # no longer a position
        self.assertEqual(D(res["metrics"]["unresolved_delisted_value_micro_inr"]), frozen)
        self.assertEqual(D(res["metrics"]["final_equity_excluding_unresolved_micro_inr"]), D(res["metrics"]["final_equity_micro_inr"]) - frozen)
        self.assertIn("UNRESOLVED_DELISTING", [c["code"] for c in res["caveats"]])

    def test_window_end_is_never_extended_past_the_data(self):
        hist = self.scenario().manifest["research_datasets"]["equity_history"]
        self.assertEqual(hist["last_session"], LAST)
        e = self.err("backtest", {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-02", "end": "2026-11-27",
                                  "initial_cash_paise": CASH}, "INVALID_INPUT")      # the market date itself has no bar
        self.assertEqual(e["native"], {"last_available_session": LAST, "requested_end": "2026-11-27"})
        self.err("backtest", {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-02", "end": "2027-01-15",
                              "initial_cash_paise": CASH}, "INVALID_INPUT")
        e = self.err("backtest", {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2021-11-01", "end": "2021-12-31",
                                  "initial_cash_paise": CASH}, "INVALID_INPUT")
        self.assertEqual(e["native"]["first_available_session"], hist["first_session"])
        ok = self.bt(strategy_id="equal_weight_hold", symbols=["FIXCO"], start="2026-11-02", end=LAST)["result"]
        days = [x["session_date"] for x in ok["equity_curve"]]
        cal = [s for s in self.scenario().json("calendar.json")["sessions"] if "2026-11-02" <= s <= LAST]
        self.assertEqual(days, cal)                                            # exactly the scenario sessions (2026-11-10 is a holiday), none after
        self.assertNotIn("2026-11-10", days)
        self.assertEqual((ok["window"]["first_session"], ok["window"]["last_session"], ok["window"]["sessions"]), ("2026-11-02", LAST, len(cal)))

    def test_fees_reconcile_to_the_projected_schedule(self):
        sc = self.scenario()
        comps, sid = schedule(sc, "zerodha")
        res = self.bt(strategy_id="equal_weight_hold", symbols=["DEMOSTEEL"], start="2026-10-01", end="2026-10-30")["result"]
        f = res["fills"][0]
        n = f["notional_micro_inr"]
        self.assertEqual(D(n), f["quantity"] * D(f["price_micro_inr"]))
        self.assertEqual(n, "979854.8000")                                     # 3092 x 316.90
        want = {"brokerage": half_up_paise(n, comps["brokerage"]["rate_ppm"]), "stt": half_up_paise(n, comps["stt"]["rate_ppm"]),
                "exchange_txn": half_up_paise(n, comps["exchange_txn"]["rate_ppm"]), "sebi": half_up_paise(n, comps["sebi_fee"]["rate_ppm"]),
                "stamp_duty": half_up_paise(n, comps["stamp_duty"]["rate_ppm"])}     # a BUY: stamp duty applies
        want["gst"] = ((want["brokerage"] + want["exchange_txn"] + want["sebi"]) * comps["gst"]["rate_ppm"] / 1000000).quantize(
            D("0.01"), rounding=decimal.ROUND_HALF_UP)
        self.assertEqual({k: D(v) for k, v in f["charges_micro_inr"].items()}, want)
        self.assertEqual(want, {"brokerage": D("0.00"), "stt": D("979.85"), "exchange_txn": D("29.40"), "sebi": D("0.98"), "stamp_duty": D("146.98"),
                                "gst": D("5.47")})                             # worked by hand from the 1000/30/1/150 ppm fixture rates
        self.assertEqual(D(f["charge_total_micro_inr"]), sum(want.values()))
        self.assertEqual(f["fee_schedule_id"], sid)
        self.assertEqual(res["costs"]["charges_micro_inr"], f["charge_total_micro_inr"])
        self.assertGreater(D(res["costs"]["charges_micro_inr"]), 0)
        self.assertEqual((res["costs"]["schedules_used"], res["costs"]["schedules_verified"], res["fee_broker"]), ([sid], False, "zerodha"))
        # cash after the purchase = initial cash - notional - charges
        self.assertEqual(D(res["equity_curve"][-1]["cash_micro_inr"]), D(CASH) / 100 - D(n) - sum(want.values()))
        # another broker's schedule: capped brokerage (0.1 percent, at most INR 20) enters the charges and the GST base
        ucomps, usid = schedule(sc, "upstox")
        up = self.bt(strategy_id="equal_weight_hold", symbols=["DEMOSTEEL"], start="2026-10-01", end="2026-10-30", fee_broker="upstox")["result"]
        uf = up["fills"][0]
        brokerage = min(half_up_paise(uf["notional_micro_inr"], ucomps["brokerage"]["rate_ppm"]), D(ucomps["brokerage"]["cap_paise"]) / 100)
        self.assertEqual((D(uf["charges_micro_inr"]["brokerage"]), brokerage, uf["fee_schedule_id"]), (D("20.00"), D("20.00"), usid))
        gst = ((brokerage + D(uf["charges_micro_inr"]["exchange_txn"]) + D(uf["charges_micro_inr"]["sebi"])) * 18 / 100).quantize(
            D("0.01"), rounding=decimal.ROUND_HALF_UP)
        self.assertEqual(D(uf["charges_micro_inr"]["gst"]), gst)

    def test_sell_side_charges_and_totals_in_a_rotation(self):
        sc = self.scenario()
        comps, _ = schedule(sc, "zerodha")
        res = self.bt(strategy_id="momentum_rotation", symbols=["FIXCO", "DEMOBANK", "DEMOSTEEL", "DEMOTECH", "SYN001", "SYN002", "SYN003"],
                      start="2025-06-02", end=LAST)["result"]
        sells = [f for f in res["fills"] if f["side"] == "SELL"]
        self.assertTrue(sells)
        for f in sells[:5]:
            self.assertEqual(D(f["charges_micro_inr"]["stamp_duty"]), 0)        # stamp duty is BUY only in the scenario schedule
            self.assertEqual(D(f["charges_micro_inr"]["stt"]), half_up_paise(f["notional_micro_inr"], comps["stt"]["rate_ppm"]))
        self.assertEqual(D(res["costs"]["charges_micro_inr"]), sum(D(f["charge_total_micro_inr"]) for f in res["fills"]))
        self.assertEqual(D(res["costs"]["traded_value_micro_inr"]), sum(D(f["notional_micro_inr"]) for f in res["fills"]))
        self.assertEqual(res["strategy_params"], {"invest_fraction": "0.95", "lookback": 60, "rebalance_every": 21, "top_n": 3})   # component defaults
        self.assertEqual(res["benchmark"]["benchmark_id"], "IATP-SCENARIO-INDEX")

    def test_cash_dividend_is_credited(self):
        res = self.bt(strategy_id="equal_weight_hold", symbols=["DEMOBANK"], start="2026-08-03", end="2026-08-31")["result"]
        q = res["fills"][0]["quantity"]
        div = next(a for a in self.scenario().json("instruments.json")["corporate_actions"] if a["kind"] == "cash_dividend")
        want = q * D(div["amount_paise_per_share"]) / 100
        self.assertEqual(D(res["metrics"]["dividends_micro_inr"]), want)
        a = res["corporate_actions"][0]
        self.assertEqual((a["action_type"], a["session_date"], D(a["cash_micro_inr"]), a["quantity_before"], a["quantity_after"]),
                         ("DIVIDEND", div["ex_date"], want, q, q))


class ErrorPathTest(Base):
    def test_unknown_strategy_is_unsupported(self):
        e = self.err("backtest", {"strategy_id": "mean_reversion_ml", "start": "2026-01-01", "end": LAST, "initial_cash_paise": CASH}, "UNSUPPORTED")
        self.assertEqual(e["native"]["registered"], ["equal_weight_hold", "momentum_rotation"])

    def test_native_refusal_is_surfaced_with_its_code(self):
        e = self.err("backtest", {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-07", "end": "2026-11-08",
                                  "initial_cash_paise": CASH}, "INVALID_INPUT")       # a weekend: the component finds no session
        self.assertEqual((e["native"]["native_code"], e["native"]["exit_status"]), ("CONFIG_INVALID", 2))

    def test_invalid_requests(self):
        ok = {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-02", "end": LAST, "initial_cash_paise": CASH}
        self.err("backtest", dict(ok, symbols=["NOSUCH"]), "NOT_FOUND")
        self.err("backtest", dict(ok, symbols=[]), "INVALID_INPUT")
        self.err("backtest", dict(ok, initial_cash_paise=0), "INVALID_INPUT")
        self.err("backtest", dict(ok, initial_cash_paise=1000000.5), "INVALID_INPUT")
        self.err("backtest", dict(ok, start="2026-11-20", end="2026-11-05"), "INVALID_INPUT")
        self.err("backtest", dict(ok, end="2026-13-45"), "INVALID_INPUT")
        self.err("backtest", dict(ok, fee_broker="nobroker"), "INVALID_INPUT")
        self.err("backtest", {k: v for k, v in ok.items() if k != "strategy_id"}, "INVALID_INPUT")
        self.err("backtest", dict(ok, params={"top_n": 1}), "INVALID_INPUT")
        self.err("backtest", dict(ok, mode="live"), "INVALID_INPUT")

    def test_nothing_but_simulation_is_reachable(self):
        ok = {"strategy_id": "equal_weight_hold", "symbols": ["FIXCO"], "start": "2026-11-02", "end": LAST, "initial_cash_paise": CASH}
        self.err("backtest", ok, "DENIED", env={"TRADING_MODE": "live_read_only"})
        for op in ("walk_forward", "verify", "gen_fixtures", "order", "place", "start"):
            self.err(op, {}, "UNSUPPORTED")
        r = self.ok("backtest", ok, env={"TRADING_MODE": "paper", "EBP_RUNS_DIR": "/tmp/should-not-be-used"})
        self.assertIs(r["result"]["simulated"], True)
        work = lib.run_dir(C) / "work"
        self.assertEqual([p.name for p in work.iterdir()] if work.exists() else [], [])
        self.assertFalse(pathlib.Path("/tmp/should-not-be-used").exists())

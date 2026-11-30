import csv
import pathlib
import sys
from fractions import Fraction

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call  # noqa: E402

C = "factor-investing-engine"
BEFORE, AFTER, LAST = "2026-08-31", "2026-09-30", "2026-10-30"     # SYN005 Q1 FY27: revision 0 published 2026-08-14, revision 1 2026-09-23
_cache = {}


def run(case, req):
    key = repr(sorted(req.items()))
    if key not in _cache:
        _cache[key] = case.ok("factor_portfolio", req, timeout=600)
    return _cache[key]


def rows(sc, rel):
    with open(sc.path(rel), newline="") as f:
        return list(csv.DictReader(f))


def closes(sc, symbol):
    return {r["session"]: int(r["close_paise"]) for r in rows(sc, "generated/bars.csv") if r["symbol"] == symbol}


def obs(result, symbol, factor):
    hit = [o for o in result["factor_observations"] if o["symbol"] == symbol and o["factor_id"] == factor]
    assert len(hit) == 1, hit
    return hit[0]


def close_to(test, got, want, rel=Fraction(1, 10 ** 9)):
    got = Fraction(got)
    test.assertLessEqual(abs(got - want), abs(want) * rel, (float(got), float(want)))


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertIn("factor_engine report schema_version 1.0.0", self.ok("contract_version")["native_schemas"])
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["native"]["capabilities"], ["benchmark_levels", "daily_prices", "instruments", "pit_fundamentals", "sessions"])
        self.assertEqual(h["native"]["network_access"], "none (fixture mode)")
        cap = self.ok("capabilities")
        self.assertEqual((cap["writes"], cap["universe_symbols"], cap["signal_dates"]["last"]), ([], 61, LAST))

    def test_job_shape_units_and_native_manifest(self):
        r = run(self, {})
        self.assertEqual(set(r), {"result", "manifest", "limitations", "research_only"})
        self.assertIs(r["research_only"], True)
        self.assertTrue(any("synthetic" in l and "not evidence of real profitability" in l for l in r["limitations"]))
        self.assertTrue(any("never orders" in l for l in r["limitations"]))
        res, m = r["result"], r["manifest"]
        self.assertEqual((res["signal_date"], res["execution_date"]), (LAST, "2026-11-02"))
        self.assertEqual((m["component"], m["seed"], m["native_schema"], m["native_rc"]), (C, None, "factor_engine report 1.0.0", 0))
        meta = m["native_run_metadata"]
        self.assertEqual(meta["report_sha256"], m["report_sha256"])
        self.assertRegex(m["report_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(meta["workload"]["sessions"], 1300)
        self.assertEqual(meta["workload"]["instruments"], 61)
        self.assertEqual(meta["failed_checks"], [])
        self.assertEqual(meta["table_rows"]["rankings.parquet"], 61 * res["nav_summary"]["rebalances"])
        self.assertEqual(m["scenario_manifest_hash"], self.scenario().manifest_hash)
        for w in res["target_weights"]:
            self.assertIs(type(w["weight_ppm"]), int)
        for t in res["trades"]:
            self.assertIs(t["simulated"], True)
            self.assertIs(type(t["notional_paise"]), int)
        for k in res["rankings"][0]["group_scores"].values():
            self.assertIsInstance(k, str)
        self.assertEqual(res["native_checks"]["failed"], [])
        self.assertTrue(all(c["passed"] for c in res["native_checks"]["scenario_checks"]))
        self.assertEqual([(s["train"]["from"], s["test"]["to"], s["validation"]) for s in m["temporal_splits"]],
                         [("2022-12-01", "2025-11-28", None), ("2023-12-01", "2026-11-26", None)])
        for s in m["temporal_splits"]:
            self.assertLess(s["train"]["to"], s["test"]["from"])

    def test_deterministic_report_hash(self):
        a, b = call(C, "factor_portfolio", {"signal_date": AFTER}, timeout=600), call(C, "factor_portfolio", {"signal_date": AFTER}, timeout=600)
        self.assertTrue(a["ok"], a.get("error"))
        self.assertEqual(a["result"]["manifest"]["report_sha256"], b["result"]["manifest"]["report_sha256"])
        self.assertEqual(a["result"]["manifest"]["result_hash"], b["result"]["manifest"]["result_hash"])
        self.assertEqual(a["result"]["result"], b["result"]["result"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_restated_quarter_is_point_in_time(self):
        sc = self.scenario()
        f = [r for r in rows(sc, "generated/fundamentals.csv") if r["symbol"] == "SYN005"]
        q = {(r["period_end"], int(r["revision"])): r for r in f}
        rev0, rev1 = q[("2026-06-30", 0)], q[("2026-06-30", 1)]
        self.assertEqual((rev0["published_at"], rev1["published_at"]), ("2026-08-14T11:00:00Z", "2026-09-23T11:00:00Z"))
        self.assertTrue(rev0["published_at"][:10] < BEFORE < rev1["published_at"][:10] < AFTER)
        self.assertNotEqual(rev0["net_profit_paise"], rev1["net_profit_paise"])
        prior = sum(int(q[(p, 0)]["net_profit_paise"]) for p in ("2025-09-30", "2025-12-31", "2026-03-31"))
        shares = int(rev0["shares_outstanding"])
        px = closes(sc, "SYN005")
        ey = lambda day, latest: Fraction(prior + int(latest["net_profit_paise"]), px[day] * shares)  # noqa: E731  TTM profit / (close x shares)
        before = run(self, {"signal_date": BEFORE})["result"]
        after = run(self, {"signal_date": AFTER})["result"]
        # between the two publish times the engine sees revision 0 only
        o = obs(before, "SYN005", "earnings_yield")
        self.assertEqual((o["status"], o["as_of_utc"]), ("OK", BEFORE + "T10:00:00"))
        close_to(self, o["value"], ey(BEFORE, rev0))
        self.assertGreater(abs(Fraction(o["value"]) - ey(BEFORE, rev1)), ey(BEFORE, rev0) / 100)     # and is clearly not the restated figure
        self.assertEqual(obs(before, "SYN005", "return_on_equity")["available_at_utc"], "2026-08-14T11:00:00")
        # after the restatement is released the engine uses revision 1
        o = obs(after, "SYN005", "earnings_yield")
        close_to(self, o["value"], ey(AFTER, rev1))
        self.assertGreater(abs(Fraction(o["value"]) - ey(AFTER, rev0)), ey(AFTER, rev1) / 100)
        self.assertEqual(obs(after, "SYN005", "return_on_equity")["available_at_utc"], "2026-09-23T11:00:00")
        # return on equity = TTM profit / mean book equity of the same four quarters (book value is unchanged by the restatement)
        book = Fraction(sum(int(q[(p, 0)]["book_value_paise"]) for p in ("2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30")), 4)
        close_to(self, obs(before, "SYN005", "return_on_equity")["value"], (prior + int(rev0["net_profit_paise"])) / book)
        close_to(self, obs(after, "SYN005", "return_on_equity")["value"], (prior + int(rev1["net_profit_paise"])) / book)
        # a name without a restatement is untouched by the rule
        self.assertEqual(obs(after, "SYN004", "return_on_equity")["available_at_utc"], "2026-08-14T11:00:00")

    def test_momentum_and_missing_debt_observations(self):
        sc = self.scenario()
        res = run(self, {})["result"]
        sessions = sorted(closes(sc, "FIXCO"))
        px = closes(sc, "FIXCO")
        i = sessions.index(LAST)
        close_to(self, obs(res, "FIXCO", "momentum_12_1")["value"], Fraction(px[sessions[i - 21]], px[sessions[i - 252]]) - 1)
        self.assertEqual(len(res["factor_observations"]), 61 * 7)
        lev = [o for o in res["factor_observations"] if o["factor_id"] == "low_leverage"]
        self.assertEqual({(o["status"], o["missing_reason"], o["value"]) for o in lev}, {("MISSING", "NULL_INPUT", None)})   # no debt in the scenario: missing, not zero

    def test_rankings_and_weights_respect_default_caps(self):
        sc = self.scenario()
        sector = {u["symbol"]: u["sector"] for u in rows(sc, "generated/universe.csv")}
        res = run(self, {})["result"]
        self.assertEqual(res["parameters"], {"top_n": 20, "buffer_rank": 30, "weighting": "rank_linear", "name_cap_ppm": 80000,
                                             "sector_cap_ppm": 200000, "turnover_cap_ppm": 150000})
        ranked = [r for r in res["rankings"] if r["rank"] is not None]
        self.assertEqual(len(res["rankings"]), 61)
        self.assertEqual([r["rank"] for r in ranked], list(range(1, len(ranked) + 1)))
        comp = [Fraction(r["composite_score"]) for r in ranked]
        self.assertEqual(comp, sorted(comp, reverse=True))
        for r in res["rankings"]:
            self.assertNotEqual(r["rank"] is None, r["unranked_reason"] is None, r)  # ranked, or unranked with the native reason: never both, never neither
        rank = {r["symbol"]: r["rank"] for r in res["rankings"]}
        w = res["target_weights"]
        self.assertEqual(len(w), 20)
        self.assertEqual(sum(x["weight_ppm"] for x in w) + res["cash_ppm"], 1000000)
        self.assertLessEqual(max(x["weight_ppm"] for x in w), 80000)
        self.assertEqual(max(x["weight_ppm"] for x in w), 80000)                    # the name cap binds on this date
        by_sector = {}
        for x in w:
            self.assertEqual(x["sector"], sector[x["symbol"]])
            self.assertGreater(x["weight_ppm"], 0)
            self.assertLessEqual(rank[x["symbol"]], 30)                             # holdings come from the retention buffer
            by_sector[x["sector"]] = by_sector.get(x["sector"], 0) + x["weight_ppm"]
        self.assertLessEqual(max(by_sector.values()), 200000)
        self.assertEqual(by_sector, res["sector_weights_ppm"])
        self.assertEqual(res["constraint_report"]["at_signal_date"]["max_name_weight_ppm"], 80000)
        self.assertEqual(res["constraint_report"]["at_signal_date"]["total_ppm"], 1000000)
        self.assertGreater(res["constraint_report"]["unconstrained_baseline"]["max_name_weight_ppm"], 80000)   # the cap changed the portfolio

    def test_tighter_caps_are_respected_exactly(self):
        res = run(self, {"signal_date": LAST, "top_n": 25, "name_cap_bps": 500, "sector_cap_bps": 1500, "turnover_cap_bps": 10000})["result"]
        self.assertEqual(res["parameters"], {"top_n": 25, "buffer_rank": 37, "weighting": "rank_linear", "name_cap_ppm": 50000,
                                             "sector_cap_ppm": 150000, "turnover_cap_ppm": 1000000})
        w = res["target_weights"]
        self.assertEqual(sum(x["weight_ppm"] for x in w) + res["cash_ppm"], 1000000)
        self.assertEqual(max(x["weight_ppm"] for x in w), 50000)                    # at the cap, never above it
        by_sector = {}
        for x in w:
            by_sector[x["sector"]] = by_sector.get(x["sector"], 0) + x["weight_ppm"]
        self.assertLessEqual(max(by_sector.values()), 150000)
        self.assertGreaterEqual(len(w), 20)                                         # 5% names: at least 20 are needed to be fully invested
        self.assertEqual(res["cash_ppm"], 0)
        default = run(self, {})["result"]
        self.assertNotEqual([x["weight_ppm"] for x in w], [x["weight_ppm"] for x in default["target_weights"]])

    def test_simulated_trades_use_scenario_closes_and_policy_costs(self):
        sc = self.scenario()
        res = run(self, {})["result"]
        self.assertGreater(len(res["trades"]), 0)
        memo = {}
        for t in res["trades"]:
            px = memo.setdefault(t["symbol"], closes(sc, t["symbol"]))
            self.assertEqual(t["price_paise"], px[res["execution_date"]])           # filled at the next session's close
            self.assertEqual(t["notional_paise"], t["shares"] * t["price_paise"])
            self.assertIn(t["direction"], ("BUY", "SELL"))
            parts = ("brokerage_paise", "stt_paise", "exchange_txn_paise", "sebi_fee_paise", "stamp_duty_paise", "gst_paise", "slippage_paise")
            self.assertEqual(t["total_cost_paise"], sum(t[k] for k in parts))
            self.assertGreater(t["total_cost_paise"], 0)
            self.assertEqual(t["brokerage_paise"], 0)                               # policy.json: zerodha delivery brokerage 0 ppm
            self.assertLessEqual(abs(t["stt_paise"] - Fraction(t["notional_paise"] * 1000, 1000000)), 1)     # 1000 ppm
            self.assertLessEqual(abs(t["exchange_txn_paise"] - Fraction(t["notional_paise"] * 30, 1000000)), 1)   # 30 ppm
            stamp = Fraction(t["notional_paise"] * 150, 1000000) if t["direction"] == "BUY" else 0
            self.assertLessEqual(abs(t["stamp_duty_paise"] - stamp), 1)             # 150 ppm, buy side only
        nav = res["nav_summary"]
        self.assertEqual(nav["first"]["nav_paise"], 10000000000)                    # INR 10 crore starting capital, exact
        self.assertEqual(nav["initial_capital_inr"], "100000000.00")
        self.assertEqual(nav["final_nav_inr"], "%d.%02d" % divmod(nav["last"]["nav_paise"], 100))
        self.assertEqual(nav["last"]["trade_date"], "2026-11-26")
        index = {r["session"]: int(r["index_close_paise"]) for r in rows(sc, "generated/index.csv")}
        self.assertEqual(Fraction(nav["last"]["benchmark_level"]), Fraction(index["2026-11-26"], 100))

    def test_projection(self):
        sc = self.scenario()
        a, b = self.ok("project", timeout=600), self.ok("project", timeout=600)
        self.assertEqual(a["content_sha256"], b["content_sha256"])                  # native canonical table hashes
        self.assertEqual(a["dataset_id"], b["dataset_id"])
        self.assertEqual(a["tables"], {"instruments": 61, "sessions": 1300, "prices": len(rows(sc, "generated/bars.csv")),
                                       "fundamentals": len(rows(sc, "generated/fundamentals.csv")), "benchmarks": 1300})
        entry = a["cost_schedule"]["entries"][0]
        self.assertEqual((entry["stt_buy"], entry["exchange_txn"], entry["stamp_duty_buy"], entry["brokerage"], entry["gst_on_fees"]),
                         ("0.001", "0.00003", "0.00015", "0", "0.18"))
        self.assertEqual(a["scenario_manifest_hash"], sc.manifest_hash)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_infeasible_caps_surface_the_native_code_not_an_empty_portfolio(self):
        e = self.err("factor_portfolio", {"top_n": 10, "name_cap_bps": 800}, "INVALID_INPUT", timeout=600)   # 10 names x 8% cannot be fully invested
        self.assertEqual((e["native"]["native_code"], e["native"]["rc"]), ("INFEASIBLE_CONSTRAINTS", 18))
        e = self.err("factor_portfolio", {"sector_cap_bps": 1000}, "INVALID_INPUT", timeout=600)             # 8 sectors x 10% < 100%
        self.assertEqual((e["native"]["native_code"], e["native"]["rc"]), ("INFEASIBLE_CONSTRAINTS", 18))

    def test_signal_date_inside_warm_up_is_refused_natively(self):
        e = self.err("factor_portfolio", {"signal_date": "2022-01-31"}, "INVALID_INPUT", timeout=600)        # a month-end session, but before the 252-session warm-up
        self.assertEqual((e["native"]["native_code"], e["native"]["rc"]), ("CONFIG_INVALID", 12))

    def test_invalid_requests(self):
        self.err("factor_portfolio", {"signal_date": "2026-10-15"}, "INVALID_INPUT")     # not a month-end session
        self.err("factor_portfolio", {"signal_date": "2026-11-26"}, "INVALID_INPUT")     # no execution session after it
        self.err("factor_portfolio", {"top_n": 0}, "INVALID_INPUT")
        self.err("factor_portfolio", {"name_cap_bps": "800"}, "INVALID_INPUT")
        self.err("factor_portfolio", {"sector_cap_bps": 10001}, "INVALID_INPUT")
        self.err("factor_portfolio", {"account_ref": "acct_zerodha_main"}, "INVALID_INPUT")

    def test_non_fixture_mode_refused_and_no_order_ops(self):
        self.err("factor_portfolio", {}, "DENIED", env={"TRADING_MODE": "live_read_only"})
        self.err("factor_portfolio", {}, "DENIED", env={"TRADING_MODE": "sandbox"})
        for op in ("rebalance", "place", "execute", "generate-fixtures", "report"):
            self.err(op, {}, "UNSUPPORTED")

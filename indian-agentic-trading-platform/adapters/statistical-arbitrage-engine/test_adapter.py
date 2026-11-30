import csv
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call  # noqa: E402

C = "statistical-arbitrage-engine"
INDUSTRIALS = ["FIXCO", "SYN002", "SYN010", "SYN018", "SYN026", "SYN034", "SYN042", "SYN050"]
HEALTHCARE = ["SYN005", "SYN013", "SYN021", "SYN029", "SYN037", "SYN045", "SYN053"]
TRAIN, PURGE, TEST = 180, 1, 60
_cache = {}


def run(case, req):
    key = repr(sorted(req.items()))
    if key not in _cache:
        _cache[key] = case.ok("pairs", req, timeout=600)
    return _cache[key]


def rows(sc, rel):
    with open(sc.path(rel), newline="") as f:
        return list(csv.DictReader(f))


def close(sc, symbol, day, _memo={}):
    if not _memo:
        for r in rows(sc, "generated/bars.csv"):
            _memo[(r["symbol"], r["session"])] = int(r["close_paise"])
    return _memo[(symbol, day)]


def half_up(n, d):
    return (2 * n + d) // (2 * d)


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["native_schemas"], ["stat_arb schema_version 1.0.0"])
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["native"]["date_range"], {"start_date": "2021-11-15", "end_date": "2026-11-26", "trading_days": 1300})
        cap = self.ok("capabilities")
        self.assertEqual((cap["writes"], cap["universe_symbols"]), ([], 61))

    def test_job_shape_units_and_manifest(self):
        r = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"})
        self.assertEqual(set(r), {"result", "manifest", "limitations", "research_only"})
        self.assertIs(r["research_only"], True)
        self.assertTrue(any("synthetic" in l and "not evidence of real profitability" in l for l in r["limitations"]))
        self.assertTrue(any("looks ahead" in l for l in r["limitations"]))
        m, res = r["manifest"], r["result"]
        self.assertEqual((m["component"], m["seed"], m["native_schema"]), (C, 20261128, "stat_arb 1.0.0"))
        self.assertEqual(m["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(len(m["temporal_splits"]), len(res["folds"]))
        for s in m["temporal_splits"]:
            self.assertEqual(set(s), {"fold_id", "train", "validation", "test"})
            self.assertIsNone(s["validation"])
        for f in res["folds"]:
            for k in ("gross_pnl_paise", "total_costs_paise", "net_pnl_paise"):
                self.assertIs(type(f[k]), int)
            self.assertIsInstance(f["net_return_pct"], str)
        self.assertEqual(res["walk_forward"], {"train_sessions": 180, "validation_sessions": None, "test_sessions": 60, "step_sessions": 60, "purge_sessions": 1})
        self.assertEqual([b["baseline_name"] for b in res["baselines"]], ["equal_weight_liquid_universe", "naive_correlation_1to1_pairs", "cash_zero_benchmark"])
        self.assertEqual(res["cost_model"]["rates"]["stt_buy_bps"], "10")           # 1000 ppm in policy.json
        self.assertEqual(res["cost_model"]["rates"]["exchange_txn_bps"], "0.3")     # 30 ppm
        self.assertEqual(res["cost_model"]["rates"]["brokerage_bps"], "0")

    def test_deterministic_for_a_fixed_seed(self):
        req = {"symbols": INDUSTRIALS, "borrow_policy": "strict_block", "seed": 7}
        a, b = call(C, "pairs", req, timeout=600), call(C, "pairs", req, timeout=600)
        self.assertTrue(a["ok"], a.get("error"))
        self.assertEqual(a["result"]["manifest"]["result_hash"], b["result"]["manifest"]["result_hash"])
        self.assertEqual(a["result"], b["result"])
        base = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"})
        self.assertNotEqual(a["result"]["manifest"]["result_hash"], base["manifest"]["result_hash"])
        self.assertEqual(a["result"]["result"]["folds"], base["result"]["folds"])                       # the seed moves only the bootstrap
        self.assertEqual(a["result"]["result"]["bootstrap_intervals"][0]["seed"], 7)
        self.assertNotEqual(a["result"]["result"]["bootstrap_intervals"], base["result"]["bootstrap_intervals"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_folds_are_the_scenario_calendar_never_overlap_and_test_follows_train(self):
        sessions = sorted({r["session"] for r in rows(self.scenario(), "generated/index.csv")})
        self.assertEqual(len(sessions), 1300)
        want, k = [], 0
        while k * TEST + TRAIN + PURGE + TEST - 1 < len(sessions):
            s = k * TEST
            want.append((sessions[s], sessions[s + TRAIN - 1], sessions[s + TRAIN + PURGE], sessions[s + TRAIN + PURGE + TEST - 1]))
            k += 1
        self.assertEqual(len(want), 18)
        folds = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"})["result"]["folds"]
        got = [(f["train"]["from"], f["train"]["to"], f["test"]["from"], f["test"]["to"]) for f in folds]
        self.assertEqual(got, want)
        for f in folds:
            self.assertLess(f["train"]["from"], f["train"]["to"])
            self.assertLess(f["train"]["to"], f["test"]["from"])                   # test strictly after train
            self.assertLessEqual(f["test"]["from"], f["test"]["to"])
            self.assertEqual(sessions.index(f["test"]["from"]) - sessions.index(f["train"]["to"]), 2)   # one purged session between them
        for a, b in zip(folds, folds[1:]):
            self.assertLess(a["test"]["to"], b["test"]["from"])                    # test windows never overlap
        other = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block", "walk_forward": {"train": 250, "validation": 0, "test": 125}})["result"]["folds"]
        self.assertEqual((other[0]["train"]["to"], other[0]["test"]["from"], other[0]["test"]["to"]), (sessions[249], sessions[251], sessions[375]))
        self.assertEqual(len(other), 8)

    def test_strict_block_blocks_a_pair_with_no_borrow_row(self):  # E23
        sc = self.scenario()
        have = {r["symbol"] for r in rows(sc, "generated/borrow.csv")}
        self.assertNotIn("SYN034", have)                                            # the scenario has no borrow row for SYN034
        self.assertIn("SYN018", have)
        res = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"})["result"]
        f0 = res["folds"][0]
        self.assertIn("SYN018__SYN034", [c["pair_id"] for c in f0["candidate_pairs"]])
        blocked = {b["pair_id"]: b for b in f0["blocked_pairs"]}
        b = blocked["SYN018__SYN034"]
        self.assertEqual(b["native_code"], "INFEASIBLE_MISSING_BORROW")
        self.assertEqual(b["reason"], "Blocked under strict_block policy: missing borrow assumption for leg(s) X")
        self.assertEqual([(l["leg"], l["symbol"], l["borrow_status"], l["borrow_fee_bps_per_year"]) for l in b["legs"]],
                         [("Y", "SYN018", "available", 364), ("X", "SYN034", "no_row", None)])
        self.assertNotIn("SYN018__SYN034", f0["feasible_pairs"])
        self.assertEqual(f0["hypothetical_pairs"], [])
        self.assertEqual([t for t in res["trades"] if "SYN034" in t["pair_id"]], [])   # contributes no trade
        mine = [t for t in res["trades"] if t["fold_index"] == 0]
        self.assertEqual(len(mine), f0["trades_executed"])
        self.assertGreater(len(mine), 0)
        self.assertEqual(f0["net_pnl_paise"], sum(t["net_pnl_paise"] for t in mine))   # ... and no P&L: the fold is exactly the other pairs' trades
        self.assertEqual(f0["gross_pnl_paise"], sum(t["gross_pnl_paise"] for t in mine))
        self.assertIs(res["aggregate"]["contains_hypothetical_shorts"], False)
        self.assertTrue(all(not t["is_hypothetical"] and t["feasibility"] == "FEASIBLE" for t in res["trades"]))

    def test_flag_hypothetical_flags_the_same_leg(self):
        res = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "flag_hypothetical"})["result"]
        f0 = res["folds"][0]
        self.assertEqual(f0["blocked_pairs"], [])
        self.assertEqual([(h["pair_id"], h["native_code"]) for h in f0["hypothetical_pairs"]], [("SYN018__SYN034", "HYPOTHETICAL_SHORT_UNVERIFIED")])
        leg = [l for l in f0["hypothetical_pairs"][0]["legs"] if l["symbol"] == "SYN034"][0]
        self.assertEqual((leg["borrow_status"], leg["borrow_fee_bps_per_year"]), ("no_row", None))    # the fee stays unknown; the component's 450 bps default is not reported as data
        hyp = [t for t in res["trades"] if t["pair_id"] == "SYN018__SYN034"]
        self.assertGreater(len(hyp), 0)
        for t in hyp:
            self.assertIs(t["is_hypothetical"], True)
            self.assertEqual(t["feasibility"], "HYPOTHETICAL_SHORT_UNVERIFIED")
            self.assertEqual(t["warnings"], ["HYPOTHETICAL_SHORT_UNVERIFIED", "MISSING_BORROW_ASSUMPTION:X"])
            self.assertGreater(t["costs"]["borrow_carry_paise"], 0)
        for t in res["trades"]:
            if t["pair_id"] != "SYN018__SYN034":
                self.assertIs(t["is_hypothetical"], False)
        self.assertIs(res["aggregate"]["contains_hypothetical_shorts"], True)
        self.assertIs(f0["contains_hypothetical_shorts"], True)

    def test_unavailable_borrow_is_blocked_under_both_policies(self):
        sc = self.scenario()
        row = [r for r in rows(sc, "generated/borrow.csv") if r["symbol"] == "SYN045"][0]
        self.assertEqual((row["borrow_available"], row["borrow_fee_bps_per_year"]), ("false", ""))
        for policy in ("strict_block", "flag_hypothetical"):
            res = run(self, {"symbols": HEALTHCARE, "borrow_policy": policy})["result"]
            hits = [(f["fold_index"], b) for f in res["folds"] for b in f["blocked_pairs"] if b["pair_id"] == "SYN045__SYN053"]
            self.assertEqual([i for i, _ in hits], [2])
            b = hits[0][1]
            self.assertEqual((b["native_code"], b["reason"]), ("INFEASIBLE_BORROW_UNAVAILABLE", "SLBM short borrow unavailable for leg(s): Y"))
            self.assertEqual((b["legs"][0]["symbol"], b["legs"][0]["borrow_status"], b["legs"][0]["borrow_fee_bps_per_year"]), ("SYN045", "unavailable", None))
            self.assertEqual([t for t in res["trades"] if "SYN045" in t["pair_id"]], [])   # never traded, never hypothetical
            self.assertEqual(res["folds"][2]["net_pnl_paise"], sum(t["net_pnl_paise"] for t in res["trades"] if t["fold_index"] == 2))

    def test_costs_are_non_zero_and_recompute_from_the_scenario(self):
        sc = self.scenario()
        res = run(self, {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"})["result"]
        self.assertEqual(res["aggregate"]["total_trades"], len(res["trades"]))
        self.assertGreater(len(res["trades"]), 0)
        for t in res["trades"]:
            y, x = t["legs"][0]["symbol"], t["legs"][1]["symbol"]
            # prices are the scenario closes on the entry and exit sessions
            self.assertEqual((t["y_entry_paise"], t["x_entry_paise"]), (close(sc, y, t["entry_date"]), close(sc, x, t["entry_date"])))
            self.assertEqual((t["y_exit_paise"], t["x_exit_paise"]), (close(sc, y, t["exit_date"]), close(sc, x, t["exit_date"])))
            sign = 1 if t["spread_direction"] == "long_Y_short_X" else -1
            gross = sign * (t["y_shares"] * (t["y_exit_paise"] - t["y_entry_paise"]) - t["x_shares"] * (t["x_exit_paise"] - t["x_entry_paise"]))
            self.assertEqual(t["gross_pnl_paise"], gross)
            c = t["costs"]
            parts = [v for k, v in c.items() if k != "total_cost_paise"]
            self.assertEqual(c["total_cost_paise"], sum(parts))
            self.assertGreater(c["total_cost_paise"], 0)
            self.assertEqual(t["net_pnl_paise"], gross - c["total_cost_paise"])
            # STT at the policy.json rate (1000 ppm on both sides) on entry + exit turnover of both legs, half-up to the paisa
            turnover = t["y_shares"] * (t["y_entry_paise"] + t["y_exit_paise"]) + t["x_shares"] * (t["x_entry_paise"] + t["x_exit_paise"])
            self.assertLessEqual(abs(c["stt_paise"] - half_up(turnover * 1000, 1000000)), 2)   # the component rounds per leg
            self.assertEqual(c["brokerage_paise"], 0)                               # zerodha delivery brokerage is 0 ppm in policy.json
            self.assertGreater(c["borrow_carry_paise"], 0)
            self.assertGreater(c["slippage_paise"], 0)
            self.assertLess(t["entry_date"], t["exit_date"])
            fold = res["folds"][t["fold_index"]]
            self.assertTrue(fold["test"]["from"] <= t["entry_date"] and t["exit_date"] <= fold["test"]["to"])   # traded only out of sample
        agg = res["aggregate"]
        self.assertEqual(agg["total_costs_paise"], sum(t["costs"]["total_cost_paise"] for t in res["trades"]))
        self.assertGreater(agg["total_costs_paise"], 0)
        self.assertEqual(agg["net_pnl_paise"], agg["gross_pnl_paise"] - agg["total_costs_paise"])

    def test_projection_mapping(self):
        sc = self.scenario()
        a, b = self.ok("project", timeout=600), self.ok("project", timeout=600)
        self.assertEqual(a["input_files"], b["input_files"])                        # parquet bytes are reproducible
        uni = rows(sc, "generated/universe.csv")
        self.assertEqual(a["instrument_id_by_symbol"], {u["symbol"]: "NSE_EQ:" + u["isin"] for u in uni})
        borrow = {r["symbol"]: r for r in rows(sc, "generated/borrow.csv")}
        self.assertEqual({s for s, v in a["borrow_by_symbol"].items() if v["status"] == "no_row"}, {u["symbol"] for u in uni} - set(borrow))
        self.assertEqual({s for s, v in a["borrow_by_symbol"].items() if v["status"] == "unavailable"},
                         {s for s, r in borrow.items() if r["borrow_available"] == "false"})
        self.assertEqual(a["fixture_files"]["bars.parquet"]["rows"], len(rows(sc, "generated/bars.csv")))
        self.assertEqual(a["fixture_files"]["borrow.parquet"]["rows"], 52)
        self.assertEqual(a["scenario_manifest_hash"], sc.manifest_hash)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_errors_surface_with_native_code(self):
        base = {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"}
        e = self.err("pairs", dict(base, walk_forward={"train": 50, "test": 60}), "INVALID_INPUT", timeout=600)
        self.assertEqual((e["native"]["native_code"], e["native"]["message"]), ("CONFIG_INVALID", "train_window_days must be >= min_train_observations"))
        e = self.err("pairs", dict(base, walk_forward={"train": 1290, "test": 60}), "INVALID_INPUT", timeout=600)
        self.assertEqual(e["native"]["native_code"], "INSUFFICIENT_OBSERVATIONS")
        self.assertEqual(e["native"]["details"], {"trading_days": 1300, "train_window_days": 1290, "test_window_days": 60})

    def test_invalid_requests(self):
        self.err("pairs", {"symbols": INDUSTRIALS}, "INVALID_INPUT")                                  # borrow_policy has no default
        self.err("pairs", {"borrow_policy": "ignore"}, "INVALID_INPUT")
        self.err("pairs", {"borrow_policy": "strict_block", "symbols": ["FIXCO"]}, "INVALID_INPUT")
        self.err("pairs", {"borrow_policy": "strict_block", "symbols": ["FIXCO", "NOSUCH"]}, "NOT_FOUND")
        self.err("pairs", {"borrow_policy": "strict_block", "seed": -1}, "INVALID_INPUT")
        self.err("pairs", {"borrow_policy": "strict_block", "walk_forward": {"train": 180}}, "INVALID_INPUT")
        self.err("pairs", {"borrow_policy": "strict_block", "walk_forward": {"train": 180, "validation": 30, "test": 60}}, "UNSUPPORTED")
        self.err("pairs", {"borrow_policy": "strict_block", "capital": 1}, "INVALID_INPUT")

    def test_non_fixture_mode_refused_and_no_order_path(self):
        self.err("pairs", {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"}, "DENIED", env={"TRADING_MODE": "live_read_only"})
        self.err("pairs", {"symbols": INDUSTRIALS, "borrow_policy": "strict_block"}, "DENIED", env={"TRADING_MODE": "sandbox"})
        for op in ("place_order", "execute", "fetch_bars", "generate-fixtures", "report"):
            self.err(op, {}, "UNSUPPORTED")
        driver = (pathlib.Path(__file__).parent / "driver.py").read_text()
        for word in ("broker_stub", "place_order", "persist_run_to_duckdb", "LIVE", "SANDBOX"):
            self.assertNotIn(word, driver)                                          # the driver cannot reach the blocked broker stub or the ledger

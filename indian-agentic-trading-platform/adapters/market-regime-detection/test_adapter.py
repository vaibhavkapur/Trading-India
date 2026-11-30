import csv
import json
import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call  # noqa: E402

C = "market-regime-detection"
LOOKBACK, TRAIN = 5, 96
ORDER_WORDS = ("order", "buy", "sell", "side", "quantity", "target_weight", "position", "signal")


def rows(sc, rel):
    with open(sc.path(rel), newline="") as f:
        return list(csv.DictReader(f))


def baseline_from_scenario(sc, session):
    """The component's documented threshold rule, recomputed from the scenario CSVs (not from adapter output)."""
    index = rows(sc, "generated/index.csv")
    days = [r["session"] for r in index]
    i = days.index(session)
    px = [int(r["index_close_paise"]) for r in index]
    trend = sum(math.log(px[k] / px[k - 1]) for k in range(i - LOOKBACK + 1, i + 1)) / LOOKBACK
    alive = {u["symbol"] for u in rows(sc, "generated/universe.csv") if not u["last_session"]}
    today, prev = {}, {}
    for r in rows(sc, "generated/bars.csv"):
        if r["symbol"] in alive and r["session"] == session:
            today[r["symbol"]] = int(r["close_paise"])
        elif r["symbol"] in alive and r["session"] == days[i - 1]:
            prev[r["symbol"]] = int(r["close_paise"])
    for a in sc.json("instruments.json")["corporate_actions"]:
        if a["kind"] == "split" and days[i - 1] < a["ex_date"] <= session:
            prev[a["symbol"]] = prev[a["symbol"]] * a["ratio_old"] / a["ratio_new"]
    breadth = sum(today[s] > prev[s] for s in alive) / len(alive)
    if trend > 0.002 and breadth > 0.5:
        return "bull"
    if trend < -0.002 and breadth < 0.5:
        return "bear"
    return "range"


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertIn("rolling-kmeans.v1", self.ok("contract_version")["native_schemas"])
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["models"], h["native"]["holdout_sessions"]), ("ok", 22, 259))   # the component's own fixture run
        cap = self.ok("capabilities")
        self.assertEqual((cap["writes"], cap["members"], cap["labels"]), ([], 60, ["bear", "range", "bull", "unknown"]))

    def test_job_shape_and_decimal_string_probabilities(self):
        r = self.ok("regime", {})
        self.assertEqual(set(r), {"result", "manifest", "limitations", "research_only"})
        self.assertIs(r["research_only"], True)
        res = r["result"]
        self.assertIs(res["not_an_order_trigger"], True)
        self.assertTrue(any("not an order trigger" in l for l in r["limitations"]))
        self.assertTrue(any("synthetic" in l and "not evidence" in l for l in r["limitations"]))
        self.assertEqual(res["as_of"], self.scenario().clock_start)
        m = r["manifest"]
        self.assertEqual((m["component"], m["native_schema"], m["seed"]), (C, "regime-report.v1", None))
        self.assertRegex(m["native_run_id"], r"^run-[0-9a-f]{24}$")
        self.assertEqual(len(m["temporal_splits"]), len(res["models"]))
        from decimal import Decimal
        scored = 0
        for s in res["sessions"]:
            self.assertEqual(set(s), {"session", "available_at", "label", "reason", "probabilities", "model_id", "baseline_label", "feature_status", "estimate_id"})
            self.assertIn(s["label"], ("bear", "range", "bull", "unknown"))
            self.assertEqual(s["available_at"], s["session"] + "T10:05:00Z")
            if s["probabilities"] is not None:
                scored += 1
                self.assertEqual(set(s["probabilities"]), {"bear", "range", "bull"})
                for v in s["probabilities"].values():
                    self.assertIsInstance(v, str)
                self.assertLess(abs(sum(Decimal(v) for v in s["probabilities"].values()) - 1), Decimal("1e-12"))
                top = max(s["probabilities"], key=lambda k: Decimal(s["probabilities"][k]))
                if s["label"] != "unknown":
                    self.assertEqual(s["label"], top)
                    self.assertGreaterEqual(Decimal(s["probabilities"][top]), Decimal("0.7"))
                else:
                    self.assertEqual(s["reason"], "low_confidence")
                    self.assertLess(Decimal(s["probabilities"][top]), Decimal("0.7"))
        self.assertEqual(scored, 1300 - LOOKBACK - TRAIN)

    def test_deterministic(self):
        a, b = call(C, "regime", {"lookback_sessions": 10}), call(C, "regime", {"lookback_sessions": 10})
        self.assertTrue(a["ok"])
        self.assertEqual(a["result"]["manifest"]["result_hash"], b["result"]["manifest"]["result_hash"])
        self.assertEqual(json.dumps(a["result"], sort_keys=True), json.dumps(b["result"], sort_keys=True))
        self.assertEqual(a["result"]["result"]["config"]["lookback"], 10)


class ScenarioTest(AdapterTestCase):
    component = C

    def test_sessions_follow_the_scenario_calendar_and_warm_up_is_unknown(self):
        sc = self.scenario()
        days = [r["session"] for r in rows(sc, "generated/index.csv")]
        self.assertEqual(len(days), 1300)
        res = self.ok("regime", {})["result"]
        self.assertEqual([s["session"] for s in res["sessions"]], days)        # as_of = 09:15 IST on the market date: no 2026-11-27 decision yet
        for s in res["sessions"][:LOOKBACK]:
            self.assertEqual((s["label"], s["reason"], s["probabilities"], s["model_id"]), ("unknown", "warmup", None, None))
        for s in res["sessions"][LOOKBACK:LOOKBACK + TRAIN]:
            self.assertEqual((s["label"], s["reason"], s["probabilities"], s["model_id"]), ("unknown", "training_warmup", None, None))
        first = res["sessions"][LOOKBACK + TRAIN]
        self.assertEqual(first["session"], days[101])
        self.assertIsNotNone(first["model_id"])
        self.assertEqual(res["models"][0]["trained_through"], days[100] + "T10:05:00Z")   # walk-forward: trained strictly before the first scored session
        self.assertEqual(res["models"][0]["training_count"], TRAIN)

    def test_model_id_on_every_estimate(self):
        res = self.ok("regime", {})["result"]
        known = {m["model_id"] for m in res["models"]}
        self.assertEqual(len(known), len(res["models"]))
        trained_through = {m["model_id"]: m["trained_through"] for m in res["models"]}
        for s in res["sessions"]:
            self.assertIn("model_id", s)
            if s["reason"] in ("warmup", "training_warmup") and s["session"] <= res["sessions"][LOOKBACK + TRAIN - 1]["session"]:
                self.assertIsNone(s["model_id"])                                 # no model exists yet: null, not an invented id
            else:
                self.assertRegex(s["model_id"], r"^model-[0-9a-f]{24}$")
                self.assertIn(s["model_id"], known)
                self.assertLess(trained_through[s["model_id"]], s["available_at"])   # never trained on the session it labels
        self.assertTrue(all(m["model_schema"] == "rolling-kmeans.v1" for m in res["models"]))

    def test_threshold_baseline_matches_an_independent_computation(self):
        sc = self.scenario()
        res = self.ok("regime", {})["result"]
        by_day = {s["session"]: s for s in res["sessions"]}
        for day in ("2026-11-26", "2026-11-20", "2026-10-15", "2026-10-16", "2024-03-12", "2022-06-01"):   # includes the DEMOSTEEL split ex-date
            self.assertEqual(by_day[day]["baseline_label"], baseline_from_scenario(sc, day), day)
        seen = {baseline_from_scenario(sc, d) for d in ("2026-11-26", "2026-11-20", "2024-03-12", "2022-06-01", "2026-11-23", "2026-11-12", "2025-01-15")}
        self.assertGreaterEqual(len(seen), 2)                                    # the check is not vacuous

    def test_missing_index_is_unknown_not_carried_forward(self):
        day = "2026-06-10"
        clean = {s["session"]: s for s in self.ok("regime", {})["result"]["sessions"]}
        self.assertIsNotNone(clean[day]["probabilities"])                        # normally scored
        res = self.ok("regime", {"faults": [{"kind": "drop_index", "session": day}]})["result"]
        self.assertEqual(res["injected_faults"], [{"kind": "drop_index", "session": day}])
        sessions = res["sessions"]
        i = [s["session"] for s in sessions].index(day)
        hit = sessions[i]
        self.assertEqual((hit["label"], hit["reason"], hit["probabilities"], hit["feature_status"], hit["baseline_label"]),
                         ("unknown", "missing_index", None, "missing_index", "unknown"))
        self.assertNotEqual(sessions[i - 1]["label"], "unknown")                 # the previous label is not carried into the gap
        self.assertEqual(sessions[i - 1], clean[sessions[i - 1]["session"]])     # history before the gap is unchanged
        for s in sessions[i + 1:i + 1 + LOOKBACK]:                               # the return window restarts: unknown until it refills
            self.assertEqual((s["label"], s["reason"], s["probabilities"]), ("unknown", "warmup", None))
        self.assertEqual(sessions[i + 1 + LOOKBACK]["feature_status"], "ready")
        self.assertEqual(res["diagnostics"]["decision_reason_counts"]["missing_index"], 1)
        # a missing bar is reported with its own native reason
        gone = self.ok("regime", {"faults": [{"kind": "drop_bar", "session": day}]})["result"]["sessions"][i]
        self.assertEqual((gone["label"], gone["reason"], gone["probabilities"]), ("unknown", "source_unavailable", None))

    def test_as_of_bounds_the_replay(self):
        early = self.ok("regime", {"as_of": "2023-01-02T10:04:59Z"})["result"]["sessions"]
        self.assertEqual(early[-1]["session"], "2022-12-30")                     # the 2023-01-02 decision (10:05Z) is not available yet
        at = self.ok("regime", {"as_of": "2023-01-02T10:05:00Z"})["result"]["sessions"]
        self.assertEqual(at[-1]["session"], "2023-01-02")
        self.assertEqual(at[:-1], early)                                         # adding a session never revises earlier estimates
        late = self.ok("regime", {"as_of": "2026-11-27T12:00:00Z"})["result"]["sessions"][-1]
        self.assertEqual((late["session"], late["label"], late["reason"]), ("2026-11-27", "unknown", "source_unavailable"))   # no daily bar for the market date

    def test_projection_mapping(self):
        sc = self.scenario()
        a, b = self.ok("project"), self.ok("project")
        self.assertEqual(a["input_files"], b["input_files"])
        alive = [u["symbol"] for u in rows(sc, "generated/universe.csv") if not u["last_session"]]
        self.assertEqual(a["member_id_by_symbol"], {s: "NSE:SYN-" + s for s in alive})
        self.assertEqual(list(a["excluded_symbols"]), ["OLDDEMO"])
        self.assertEqual(a["split_rescaling"], {"DEMOSTEEL": {"ex_date": "2026-10-15", "multiplier_before": 1, "multiplier_from_ex_date": 2}})
        self.assertEqual(a["scenario_manifest_hash"], sc.manifest_hash)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_errors_surface_with_native_code(self):
        e = self.err("regime", {"as_of": "2026-11-27T12:00:00.5Z"}, "INVALID_INPUT")
        self.assertEqual((e["native"]["native_code"], e["native"]["diagnostic"], e["native"]["rc"]), ("invalid_input", "expected UTC seconds", 1))
        e = self.err("regime", {"as_of": "2020-01-01T00:00:00Z"}, "UNAVAILABLE")
        self.assertEqual((e["native"]["native_code"], e["native"]["diagnostic"]), ("source_unavailable", "no completed decision at cutoff"))
        e = self.err("regime", {"lookback_sessions": 1}, "INVALID_INPUT")
        self.assertEqual(e["native"]["diagnostic"], "invalid feature lookback")

    def test_invalid_requests(self):
        self.err("regime", {"as_of": "2026-11-27"}, "INVALID_INPUT")
        self.err("regime", {"lookback_sessions": "5"}, "INVALID_INPUT")
        self.err("regime", {"symbol": "FIXCO"}, "INVALID_INPUT")
        self.err("regime", {"faults": [{"kind": "drop_index", "session": "2026-11-28"}]}, "NOT_FOUND")
        self.err("regime", {"faults": [{"kind": "set_label", "session": "2026-06-10"}]}, "INVALID_INPUT")

    def test_non_fixture_mode_refused_and_nothing_order_like(self):
        self.err("regime", {}, "DENIED", env={"TRADING_MODE": "live"})
        for op in ("place", "trade", "rebalance", "demo", "export-fixture"):
            self.err(op, {}, "UNSUPPORTED")
        res = self.ok("regime", {"as_of": "2022-06-01T12:00:00Z"})["result"]

        def keys(v):
            if isinstance(v, dict):
                for k, x in v.items():
                    yield k
                    yield from keys(x)
            elif isinstance(v, list):
                for x in v:
                    yield from keys(x)
        bad = [k for k in keys({k: v for k, v in res.items() if k != "not_an_order_trigger"}) if any(w in k.lower() for w in ORDER_WORDS)]
        self.assertEqual(bad, [])

import json
import math
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402
from platform_contracts import canon  # noqa: E402

C = "volatility-surface-engine"
CROSSED, STALE = "NIFTY-20261215-26400-CE", "NIFTY-20261215-23600-PE"


def chain():
    doc = lib.Scenario().json("options_chain.json")
    return doc, {r["contract_id"]: r for r in doc["contracts"]}


class Base(AdapterTestCase):
    component = C
    _cache = {}

    def full(self, model="svi"):
        if model not in Base._cache:
            Base._cache[model] = self.ok("surface", {"model": model})
        return Base._cache[model]

    def private_run(self, d, mutate):
        """A private run dir holding the real projection with its snapshot altered by `mutate`; the real component still does the work."""
        src = lib.run_dir(C)
        run = pathlib.Path(d) / C
        (run / "input").mkdir(parents=True)
        snap = json.loads((src / "input" / "snapshot.json").read_text())
        mutate(snap)
        (run / "input" / "snapshot.json").write_text(json.dumps(snap))
        (run / "projection.json").write_text((src / "projection.json").read_text())
        return {"IATP_RUN_DIR": str(run.parent)}


class ContractTest(Base):
    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.volatility-surface-engine/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"]), ("ok", "fixture"))
        caps = self.ok("capabilities")
        self.assertEqual((caps["writes"], caps["native"]["models"]), ([], ["svi", "pchip"]))

    def test_job_shape_decimal_strings_and_recorded_enforcement(self):
        a = self.full()
        self.assertEqual(sorted(a), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(a["research_only"], True)
        self.assertEqual(a["manifest"]["result_hash"], canon.hash_value(a["result"]))
        self.assertEqual((a["manifest"]["seed"], a["manifest"]["native_schema"]), (42, "vse.india/v1"))
        r = a["result"]
        doc, by = chain()
        self.assertRegex(r["surface_id"], r"^surf-[0-9a-f]{12}$")
        self.assertEqual((r["as_of"], r["spot_paise"], r["model_requested"]), (doc["as_of"], doc["spot_paise"], "svi"))
        self.assertEqual(r["enforce"], {"enforce_freshness": True, "max_quote_age_seconds": 30, "reject_on_arbitrage": False,
                                        "require_tick_alignment": False, "min_slice_quotes": 5, "sparse_slice_threshold": 7,
                                        "bootstrap_samples": 64, "random_seed": 42})
        self.assertIsNone(r["plots"])
        self.assertIn("CDN", r["plots_unavailable_reason"])
        self.assertEqual([e["expiry"] for e in r["expiries"]], ["2026-11-25", "2026-12-15", "2026-12-31"])
        number = re.compile(r"^-?\d+(\.\d+)?$")
        for e in r["expiries"]:
            self.assertEqual(sorted(e["params"]), ["a", "b", "m", "rho", "sigma"])       # raw SVI on total variance
            for v in list(e["params"].values()) + [e["time_to_expiry_years"], e["discount_factor"], e["weighted_rmse_iv"], e["forward_inr"]]:
                self.assertRegex(v, number)
            for p in e["iv_points"]:
                self.assertRegex(p["implied_vol_fraction"], number)
                self.assertIsInstance(p["strike_paise"], int)
                self.assertEqual((p["bid_paise"], p["ask_paise"]), (by[p["contract_id"]]["bid_paise"], by[p["contract_id"]]["ask_paise"]))


class ScenarioTest(Base):
    def test_same_snapshot_twice_gives_the_same_surface_id(self):
        a = self.full()
        b = self.ok("surface", {"model": "svi"})
        self.assertEqual(a["result"]["surface_id"], b["result"]["surface_id"])
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual([e["fit_id"] for e in a["result"]["expiries"]], [e["fit_id"] for e in b["result"]["expiries"]])
        self.assertNotEqual(self.full("pchip")["result"]["surface_id"], a["result"]["surface_id"])

    def test_crossed_quote_is_rejected_natively_not_fitted(self):
        doc, by = chain()
        r = self.full()["result"]
        rej = [x for x in r["rejections"] if x["contract_id"] == CROSSED]
        self.assertEqual(rej, [{"contract_id": CROSSED, "expiry": "2026-12-15", "strike_paise": 2640000, "right": "CE",
                                "native_error_code": "INVALID_PRICE", "reason": "crossed_quote",
                                "detail": "Crossed market: bid=%s > ask=%s." % (lib.paise_to_inr(by[CROSSED]["bid_paise"]), lib.paise_to_inr(by[CROSSED]["ask_paise"]))}])
        fitted = {p["contract_id"] for e in r["expiries"] for p in e["iv_points"]}
        self.assertNotIn(CROSSED, fitted)
        self.assertEqual(r["rejection_counts"]["crossed_quote"], 1)

    def test_stale_quote_is_excluded_by_the_native_freshness_rule(self):
        r = self.full()["result"]
        self.assertEqual((r["enforce"]["enforce_freshness"], r["enforce"]["max_quote_age_seconds"]), (True, 30))
        rej = [x for x in r["rejections"] if x["contract_id"] == STALE]
        self.assertEqual([(x["reason"], x["native_error_code"], x["detail"]) for x in rej],
                         [("stale_quote", "STALE_INPUT", "Quote age 10800.0s exceeds max_quote_age_seconds=30s.")])
        self.assertNotIn(STALE, {p["contract_id"] for e in r["expiries"] for p in e["iv_points"]})
        self.assertEqual(r["rejection_counts"]["stale_quote"], 1)
        live = sum(1 for x in chain()[0]["contracts"] if x["status"] == "live")
        self.assertEqual((r["total_input_quotes"], r["accepted_quotes"] + r["rejected_quotes"]), (live, live))
        self.assertEqual(r["accepted_quotes"], sum(len(e["iv_points"]) for e in r["expiries"]))

    def test_put_call_parity_is_within_native_tolerance_or_natively_diagnosed(self):
        # The surface keeps one (out-of-the-money) quote per strike, so call and put IV are never both present. The component's
        # own parity rule is in price space: residual = (C_mid - P_mid) - DF x (F - K), tolerance = max(5.00, half the two spreads).
        doc, by = chain()
        r = self.full()["result"]
        diagnosed = {(d["expiry"], d["strike_paise"]): d for d in r["arbitrage_diagnostics"] if d["kind"] == "put_call_parity"}
        checked = 0
        for e in r["expiries"]:
            f, df = float(e["forward_inr"]), float(e["discount_factor"])
            self.assertEqual(e["forward_source"], "parity_estimated")
            for strike in range(2350000, 2650001, 10000):
                c = by["NIFTY-%s-%d-CE" % (e["expiry"].replace("-", ""), strike // 100)]
                p = by["NIFTY-%s-%d-PE" % (e["expiry"].replace("-", ""), strike // 100)]
                if c["bid_paise"] > c["ask_paise"] or p["bid_paise"] > p["ask_paise"]:
                    self.assertNotIn((e["expiry"], strike), diagnosed)        # the crossed pair is not parity-checked at all
                    continue
                residual = ((c["bid_paise"] + c["ask_paise"]) - (p["bid_paise"] + p["ask_paise"])) / 200 - df * (f - strike / 100)
                tolerance = max(5.0, ((c["ask_paise"] - c["bid_paise"]) + (p["ask_paise"] - p["bid_paise"])) / 200)
                d = diagnosed.get((e["expiry"], strike))
                if abs(residual) > tolerance + 1e-6:
                    self.assertIsNotNone(d, (e["expiry"], strike, residual, tolerance))
                    self.assertAlmostEqual(float(d["magnitude"]), residual, places=6)
                    self.assertAlmostEqual(float(d["threshold"]), tolerance, places=6)
                    self.assertEqual((d["stage"], d["severity"]), ("market_quotes", "warning"))
                elif abs(residual) < tolerance - 1e-6:
                    self.assertIsNone(d, (e["expiry"], strike, residual, tolerance))
                checked += 1
        self.assertEqual(checked, 3 * 31 - 1)
        self.assertEqual(len(diagnosed), 10)
        self.assertEqual({k[0] for k in diagnosed}, {"2026-12-31"})
        # the synthetic premiums also break static no-arbitrage in places: reported, not hidden
        self.assertIs(r["is_arbitrage_free"], False)
        self.assertTrue(any(d["severity"] == "violation" for d in r["arbitrage_diagnostics"]))

    def test_an_implied_vol_reprices_its_quote_under_an_independent_black76(self):
        e = next(x for x in self.full()["result"]["expiries"] if x["expiry"] == "2026-12-15")
        p = next(x for x in e["iv_points"] if x["contract_id"] == "NIFTY-20261215-24500-PE")
        f, df, t = float(e["forward_inr"]), float(e["discount_factor"]), float(e["time_to_expiry_years"])
        k, vol = p["strike_paise"] / 100, float(p["implied_vol_fraction"])
        self.assertAlmostEqual(t, (lib.parse_utc("2026-12-15T10:00:00Z") - lib.parse_utc(chain()[0]["as_of"])).total_seconds() / (365 * 86400), places=9)
        d1 = (math.log(f / k) + vol * vol * t / 2) / (vol * math.sqrt(t))
        d2 = d1 - vol * math.sqrt(t)
        n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
        put = df * (k * n(-d2) - f * n(-d1))
        self.assertAlmostEqual(put, (p["bid_paise"] + p["ask_paise"]) / 200, places=4)
        self.assertEqual(p["mid_inr"], lib.paise_to_inr((p["bid_paise"] + p["ask_paise"]) // 2))

    def test_expiry_reduced_to_three_strikes_is_flagged_sparse_with_high_uncertainty(self):
        keep = ("24800.00", "25000.00", "25200.00")

        def thin(snap):
            snap["quotes"] = [q for q in snap["quotes"] if q["expiry_date"] != "2026-12-31" or q["strike"] in keep]

        with tempfile.TemporaryDirectory() as d:
            r = self.ok("surface", {"model": "svi", "expiries": ["2026-12-15", "2026-12-31"]}, env=self.private_run(d, thin))["result"]
        full, sparse = r["expiries"]
        self.assertEqual((full["expiry"], full["is_sparse"], full["model"]), ("2026-12-15", False, "svi"))
        self.assertEqual((sparse["expiry"], sparse["is_sparse"], sparse["uncertainty_level"], sparse["quote_count"]), ("2026-12-31", True, "high", 3))
        self.assertEqual(sparse["sparse_reasons"][0], "low_quote_count (3 < 7)")
        self.assertEqual(sparse["model"], "pchip")                               # SVI needs five quotes: native fallback, stated
        self.assertIn("Fallback from SVI to PCHIP", sparse["fallback_note"])
        self.assertIs(r["has_sparse_expiries"], True)
        self.assertEqual([(s["expiry"], s["is_sparse"]) for s in r["sparse_diagnostics"]], [("2026-12-15", False), ("2026-12-31", True)])
        self.assertTrue(any(w.startswith("SPARSE_EXPIRY") for w in r["warnings"]))
        self.assertIs(self.full()["result"]["has_sparse_expiries"], False)       # the unreduced chain is not sparse

    def test_expiry_filter_model_choice_and_projection(self):
        r = self.ok("surface", {"model": "pchip", "expiries": ["2026-12-15"]})["result"]
        self.assertEqual([(e["expiry"], e["model"], e["quote_count"]) for e in r["expiries"]], [("2026-12-15", "pchip", 31)])
        self.assertEqual((r["total_input_quotes"], r["rejection_counts"]), (62, {"crossed_quote": 1, "stale_quote": 1, "itm_wing_superseded": 29}))
        proj, again = self.ok("project"), self.ok("project")
        self.assertEqual(proj["input_files"], again["input_files"])
        self.assertEqual(proj["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual({f["contract_id"]: f["action"] for f in proj["filtered"]},
                         {"NIFTY-20261119-25000-CE": "omitted", "NIFTY-20261119-25000-PE": "omitted",
                          CROSSED: "passed_through_unchanged", STALE: "passed_through_unchanged"})


class ErrorPathTest(Base):
    def test_invalid_requests(self):
        self.err("surface", {"model": "sabr"}, "INVALID_INPUT")
        self.err("surface", {}, "INVALID_INPUT")
        self.err("surface", {"model": "svi", "expiries": []}, "INVALID_INPUT")
        self.err("surface", {"model": "svi", "enforce_freshness": False}, "INVALID_INPUT")     # the freshness rule cannot be switched off by a caller
        self.err("surface", {"model": "svi", "expiries": ["2026-11-19"]}, "NOT_FOUND")          # the expired expiry has no quotes to fit
        for op in ("place", "order", "serve", "query"):
            self.err(op, {}, "UNSUPPORTED")

    def test_native_errors_surface_with_their_native_code(self):
        def late(snap):          # every quote is now ten minutes old against the 30 s rule
            snap["as_of"], snap["ingestion_time"] = "2026-11-23T04:40:02Z", "2026-11-23T04:40:02Z"

        def bad_spot(snap):
            snap["spot"] = "-1.00"

        def early_ingest(snap):  # ingestion more than 5 s before as_of
            snap["ingestion_time"] = "2026-11-23T04:00:00Z"

        with tempfile.TemporaryDirectory() as d:
            stale = self.err("surface", {"model": "pchip", "expiries": ["2026-11-25"]}, "STALE", env=self.private_run(d + "/a", late))
            self.assertEqual((stale["native"]["native_code"], stale["native"]["http_status"]), ("STALE_INPUT", 422))
            self.assertEqual(stale["native"]["details"]["stale_quotes"], 62)
            bad = self.err("surface", {"model": "pchip", "expiries": ["2026-11-25"]}, "INVALID_INPUT", env=self.private_run(d + "/b", bad_spot))
            self.assertEqual(bad["native"]["native_code"], "INVALID_INPUT")
            early = self.err("surface", {"model": "pchip", "expiries": ["2026-11-25"]}, "INVALID_INPUT", env=self.private_run(d + "/c", early_ingest))
            self.assertEqual((early["native"]["native_code"], early["native"]["http_status"]), ("INVALID_INPUT", 422))
            self.assertIn("precedes as_of", early["message"])

    def test_unprojected_and_non_fixture_modes_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.err("surface", {"model": "svi"}, "UNAVAILABLE", env={"IATP_RUN_DIR": d})
        for mode in ("live_read_only", "sandbox", "live"):
            self.err("surface", {"model": "pchip", "expiries": ["2026-11-25"]}, "DENIED", env={"TRADING_MODE": mode})

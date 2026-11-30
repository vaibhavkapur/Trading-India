import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402
from platform_contracts import canon  # noqa: E402

C = "options-intelligence-platform"
CROSSED, STALE, REVISED = "NIFTY-20261215-26400-CE", "NIFTY-20261215-23600-PE", "NIFTY-20261231-25000-CE"
PICK = "NIFTY-20261215-25300-PE"
GREEKS = ["delta_per_unit", "gamma_per_inr", "iv_fraction", "rho_inr_per_rate_point", "theta_inr_per_day", "vega_inr_per_vol_point"]


def chain():
    doc = lib.Scenario().json("options_chain.json")
    return doc, {r["contract_id"]: r for r in doc["contracts"]}


class Base(AdapterTestCase):
    component = C
    _cache = None

    def full(self):
        if Base._cache is None:
            Base._cache = self.ok("chain", {})
        return Base._cache

    def rows(self):
        return {r["contract_id"]: r for r in self.full()["result"]["rows"]}


class ContractTest(Base):
    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.options-intelligence-platform/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["schema_version"]), ("ok", "options-intelligence/v1"))
        self.assertEqual(self.ok("capabilities")["writes"], [])

    def test_job_shape_and_determinism(self):
        a = self.full()
        self.assertEqual(sorted(a), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(a["research_only"], True)
        self.assertEqual(a["manifest"]["result_hash"], canon.hash_value(a["result"]))
        self.assertEqual(self.ok("chain", {})["manifest"]["result_hash"], a["manifest"]["result_hash"])
        doc, by = chain()
        r = a["result"]
        self.assertEqual((r["as_of"], r["spot_paise"], r["native"]["schema_version"]), (doc["as_of"], doc["spot_paise"], "options-intelligence/v1"))
        self.assertEqual(sorted(x["contract_id"] for x in r["rows"]), sorted(by))

    def test_model_fields_are_labelled_and_kept_apart_from_observed_fields(self):
        r = self.full()["result"]
        self.assertIn("model-derived", r["model_basis"])
        for row in r["rows"]:
            self.assertEqual(sorted(row["model"]), sorted(GREEKS + ["origin", "status"]))
            self.assertEqual(row["model"]["origin"], "model_derived")
            self.assertFalse(set(row["observed"]) & set(GREEKS))
            self.assertEqual(sorted(row["observed"]), ["ask_paise", "bid_paise", "chain_iv_pct", "ingested_at", "mid_paise", "observed_at",
                                                        "oi_delta_units", "oi_status", "oi_units"])
            for g in GREEKS:
                v = row["model"][g]
                self.assertEqual(v is None, row["model"]["status"] != "ok", row["contract_id"])
                if v is not None:
                    self.assertIsInstance(v, str)
        # the chain's own IV is carried as an observed/vendor field, never as the model IV
        row = self.rows()[PICK]
        self.assertEqual(row["observed"]["chain_iv_pct"], "%.2f" % (chain()[1][PICK]["iv_bps"] / 100))
        self.assertNotEqual(float(row["model"]["iv_fraction"]) * 100, float(row["observed"]["chain_iv_pct"]))


class ScenarioTest(Base):
    def test_hand_picked_contract_mid_quote_and_lot(self):
        doc, by = chain()
        row, src = self.rows()[PICK], by[PICK]
        self.assertEqual((src["bid_paise"], src["ask_paise"]), (59080, 59670))
        self.assertEqual(row["observed"]["mid_paise"], 59375)                       # (59080 + 59670) / 2
        self.assertEqual((row["observed"]["bid_paise"], row["observed"]["ask_paise"]), (59080, 59670))
        self.assertEqual((row["strike_paise"], row["right"], row["expiry"], row["lot_size_units"]), (2530000, "PE", "2026-12-15", 50))
        self.assertEqual(row["quality_flags"], [])

    def test_model_iv_reprices_the_mid_under_an_independent_bsm(self):
        doc, by = chain()
        row = self.rows()[PICK]
        s, k = doc["spot_paise"] / 100, row["strike_paise"] / 100
        t = (lib.parse_utc("2026-12-15T10:00:00Z") - lib.parse_utc(doc["as_of"])).total_seconds() / (365 * 86400)
        r, q, vol = doc["risk_free_bps"] / 10000, doc["dividend_yield_bps"] / 10000, float(row["model"]["iv_fraction"])
        d1 = (math.log(s / k) + (r - q + vol * vol / 2) * t) / (vol * math.sqrt(t))
        d2 = d1 - vol * math.sqrt(t)
        n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
        put = k * math.exp(-r * t) * n(-d2) - s * math.exp(-q * t) * n(-d1)
        self.assertAlmostEqual(put, row["observed"]["mid_paise"] / 100, places=5)
        self.assertAlmostEqual(float(row["model"]["delta_per_unit"]), -math.exp(-q * t) * n(-d1), places=7)

    def test_crossed_row_has_the_native_flag_and_no_model_greeks(self):
        row = self.rows()[CROSSED]
        self.assertEqual(row["quality_flags"], ["crossed_quote"])
        self.assertEqual(row["model"]["status"], "crossed_quote")
        self.assertTrue(all(row["model"][g] is None for g in GREEKS))
        self.assertIsNone(row["observed"]["mid_paise"])
        self.assertGreater(row["observed"]["bid_paise"], row["observed"]["ask_paise"])
        self.assertIn({"code": "crossed_quote", "contracts": [CROSSED]}, self.full()["result"]["alerts"])

    def test_stale_row_has_the_native_flag(self):
        row = self.rows()[STALE]
        self.assertEqual(row["quality_flags"], ["stale_input"])
        self.assertEqual(row["quote_age_seconds"], "10800.0")                       # 3 h before the chain as-of
        self.assertIsNone(row["model"]["iv_fraction"])
        self.assertIsNone(row["observed"]["oi_delta_units"])                        # a stale observation is not compared
        self.assertNotEqual(row["observed"]["oi_status"], "ok")

    def test_expired_contracts_are_flagged_expired(self):
        doc, by = chain()
        expired = [c for c, r in by.items() if r["status"] == "expired"]
        self.assertEqual(len(expired), 2)
        for cid in expired:
            row = self.rows()[cid]
            self.assertEqual(row["quality_flags"], ["expired", "missing_quote"])
            self.assertEqual(row["model"]["status"], "expired")
            self.assertIsNone(row["observed"]["bid_paise"])
            self.assertIsNone(row["observed"]["oi_units"])                          # unknown stays null, never zero
        self.assertEqual(self.full()["result"]["summary"]["model_status"], {"crossed_quote": 1, "expired": 2, "ok": 184, "stale_input": 1})

    def test_oi_delta_equals_oi_minus_prev_oi(self):
        doc, by = chain()
        compared = 0
        for cid, row in self.rows().items():
            src = by[cid]
            if row["observed"]["oi_status"] == "ok":
                self.assertEqual(row["observed"]["oi_delta_units"], src["oi"] - src["prev_oi"], cid)
                self.assertEqual(row["observed"]["oi_units"], src["oi"])
                compared += 1
            else:
                self.assertIsNone(row["observed"]["oi_delta_units"])
        self.assertEqual(compared, len(by) - 3)                                     # all but two expired rows and the stale row
        self.assertEqual(self.rows()["NIFTY-20261215-25000-CE"]["observed"]["oi_delta_units"], 1350)

    def test_lot_revision_is_reported_from_the_chain_with_the_native_mismatch_visible(self):
        row = self.rows()[REVISED]
        self.assertEqual((row["lot_size_units"], row["native_lot_units"], row["lot_matches_native"]), (65, 50, False))
        self.assertEqual(sum(1 for r in self.rows().values() if not r["lot_matches_native"]), 1)
        proj = self.ok("project")
        self.assertEqual(proj["lot_schedule"]["unrepresentable_per_contract_lots"],
                         [{"contract_id": REVISED, "chain_lot_size": 65, "native_lot": 50}])
        self.assertEqual(sorted(f["contract_id"] for f in proj["filtered"]), ["NIFTY-20261119-25000-CE", "NIFTY-20261119-25000-PE"])
        self.assertEqual(proj["input_files"], self.ok("project")["input_files"])

    def test_expiry_filter_parity_and_term_structure(self):
        doc, by = chain()
        r = self.ok("chain", {"expiry": "2026-12-15"})["result"]
        self.assertEqual(sorted(x["contract_id"] for x in r["rows"]), sorted(c for c, x in by.items() if x["expiry"] == "2026-12-15"))
        self.assertEqual({p["expiry"] for p in r["parity"]}, {"2026-12-15"})
        self.assertEqual(len(r["parity"]), 31)
        self.assertEqual([t["expiry"] for t in r["term_structure"]], ["2026-12-15"])
        # forward = S * exp((r - q) * T), worked out here
        t = (lib.parse_utc("2026-12-15T10:00:00Z") - lib.parse_utc(doc["as_of"])).total_seconds() / (365 * 86400)
        self.assertEqual(r["term_structure"][0]["forward_inr"], "%.4f" % (25000 * math.exp((0.065 - 0.012) * t)))
        # parity interval of one strike from the chain quotes: [C.bid - P.ask, C.ask - P.bid]
        c, p = by["NIFTY-20261215-24300-CE"], by["NIFTY-20261215-24300-PE"]
        par = next(x for x in r["parity"] if x["strike_paise"] == 2430000)
        self.assertEqual(par["call_minus_put_low_inr"], lib.paise_to_inr(c["bid_paise"] - p["ask_paise"]))
        self.assertEqual(par["call_minus_put_high_inr"], lib.paise_to_inr(c["ask_paise"] - p["bid_paise"]))
        self.assertEqual(par["status"], "discrepancy")   # the synthetic premium formula is not parity-consistent; reported, not hidden
        unavailable = [x["strike_paise"] for x in r["parity"] if x["status"] == "unavailable"]
        self.assertEqual(unavailable, [2360000, 2640000])                           # the stale and the crossed strikes


class ErrorPathTest(Base):
    def test_invalid_requests(self):
        self.err("chain", {"expiry": "2027-01-28"}, "NOT_FOUND")
        self.err("chain", {"contract_id": PICK}, "INVALID_INPUT")
        for op in ("place", "order", "payoff", "serve"):
            self.err(op, {}, "UNSUPPORTED")

    def test_native_faults_surface_with_their_native_code(self):
        import json
        import tempfile
        src = lib.run_dir(C) / "input" / "bundle.json"
        bundle = json.loads(src.read_text())
        with tempfile.TemporaryDirectory() as d:
            # same adapter, a private run dir whose projected bundle has been damaged: the component must be the one to reject it
            for name, mutate, code, native in (
                    ("schema", lambda b: b.update(schema_version="options-intelligence/v2"), "CONTRACT_MISMATCH", "unsupported_schema"),
                    ("universe", lambda b: b.update(universe="NSE:BANKNIFTY"), "UNSUPPORTED", "unsupported_capability"),
                    ("number", lambda b: b["current"].update(spot_inr=25000), "INVALID_INPUT", "invalid_input")):
                run = pathlib.Path(d) / name / C
                (run / "input").mkdir(parents=True)
                b = json.loads(json.dumps(bundle))
                mutate(b)
                (run / "input" / "bundle.json").write_text(json.dumps(b))
                (run / "projection.json").write_text((lib.run_dir(C) / "projection.json").read_text())
                err = self.err("chain", {}, code, env={"IATP_RUN_DIR": str(run.parent)})
                self.assertEqual(err["native"]["native_code"], native)

    def test_unprojected_and_non_fixture_mode(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.err("chain", {}, "UNAVAILABLE", env={"IATP_RUN_DIR": d})
        self.err("chain", {}, "DENIED", env={"TRADING_MODE": "live"})
        # paper mode reads the same fixture research data (the component itself only knows fixture mode)
        self.assertEqual(self.ok("chain", {"expiry": "2026-11-25"}, env={"TRADING_MODE": "paper"})["result"]["summary"]["priced"], 184)

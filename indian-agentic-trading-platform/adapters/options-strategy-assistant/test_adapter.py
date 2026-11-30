import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402
from platform_contracts import canon  # noqa: E402

C = "options-strategy-assistant"
CALL = "NIFTY-20261215-25000-CE"
UPPER = "NIFTY-20261215-25200-CE"


def chain():
    doc = lib.Scenario().json("options_chain.json")
    return doc, {r["contract_id"]: r for r in doc["contracts"]}


def mid(row):
    """The premium the native model uses: one premium per contract, projected as the exact chain mid (not the ask)."""
    total = row["bid_paise"] + row["ask_paise"]
    assert total % 2 == 0
    return total // 2


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.options-strategy-assistant/v1")
        doc, by = chain()
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["native"]["listed_contracts"], len(doc["contracts"]))
        # two expired rows, the crossed row and the stale row carry no premium
        self.assertEqual(h["native"]["premiums_available"], len(doc["contracts"]) - 4)
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], [])
        self.assertEqual(caps["reads"], ["analyze", "parse_text"])

    def test_job_shape_units_and_determinism(self):
        req = {"legs": [{"contract_id": CALL, "signed_lots": 2}]}
        a = self.ok("analyze", req)
        b = self.ok("analyze", req)
        self.assertEqual(sorted(a), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(a["research_only"], True)
        self.assertEqual(a["manifest"]["result_hash"], canon.hash_value(a["result"]))
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["manifest"]["component"], C)
        r = a["result"]
        self.assertEqual(r["as_of"], chain()[0]["as_of"])
        self.assertEqual(r["legs"], [{"contract_id": CALL, "expiry": "2026-12-15", "strike_paise": 2500000, "right": "CE", "signed_lots": 2,
                                      "lot_size_units": 50, "signed_units": 100, "entry_premium_paise_per_unit": mid(chain()[1][CALL])}])
        self.assertEqual(sorted(r["position_greeks"]), ["delta_units", "gamma_units_per_inr", "rho_inr_per_rate_point",
                                                         "theta_inr_per_day", "vega_inr_per_vol_point"])
        for v in r["position_greeks"].values():
            self.assertIsInstance(v, str)
            float(v)
        self.assertEqual(r["margin_proxy"]["model_id"], "fixture-gross-v1")
        self.assertIs(r["margin_proxy"]["is_exchange_margin"], False)
        for p in r["payoff"]["points"]:
            self.assertIsInstance(p["pnl_paise"], int)
        self.assertEqual(r["native"]["schema_version"], "1.0")


class ScenarioTest(AdapterTestCase):
    component = C

    def test_long_call_payoff_at_three_settlement_levels(self):
        doc, by = chain()
        row = by[CALL]
        premium, units = mid(row), 1 * row["lot_size"]
        self.assertEqual((premium, units), (47000, 50))
        r = self.ok("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}]})["result"]
        got = {p["settlement_paise"]: p["pnl_paise"] for p in r["payoff"]["points"]}
        for settle in (2500000, 2625000, 2750000):   # at the money, +5 %, +10 %
            want = max(0, settle - row["strike_paise"]) * units - premium * units
            self.assertEqual(got[settle], want, settle)
        self.assertEqual((got[2500000], got[2625000], got[2750000]), (-2350000, 3900000, 10150000))
        self.assertEqual(r["payoff"]["fees_paise"], 0)
        self.assertEqual((r["payoff"]["loss_type"], r["payoff"]["max_loss_paise"]), ("bounded", premium * units))
        self.assertIn("mid", r["premium_basis"])

    def test_bull_call_spread_loss_is_bounded_by_net_debit(self):
        doc, by = chain()
        debit = (mid(by[CALL]) - mid(by[UPPER])) * 50
        self.assertGreater(debit, 0)
        r = self.ok("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}, {"contract_id": UPPER, "signed_lots": -1}]})["result"]
        self.assertEqual(r["payoff"]["net_premium_debit_paise"], debit)
        self.assertEqual((r["payoff"]["loss_type"], r["payoff"]["max_loss_paise"]), ("bounded", debit))
        got = {p["settlement_paise"]: p["pnl_paise"] for p in r["payoff"]["points"]}
        self.assertEqual(got[2520000], (2520000 - 2500000) * 50 - debit)       # capped at the short strike
        self.assertEqual(got[2750000], got[2520000])
        self.assertEqual([l["signed_units"] for l in r["legs"]], [50, -50])

    def test_short_naked_call_is_unbounded_with_hand_computed_margin_proxy(self):
        doc, by = chain()
        r = self.ok("analyze", {"legs": [{"contract_id": CALL, "signed_lots": -1}]})["result"]
        self.assertEqual((r["payoff"]["loss_type"], r["payoff"]["max_loss_paise"]), ("unbounded", None))
        self.assertTrue(any("unbounded" in w for w in r["warnings"]))
        self.assertEqual(r["payoff"]["net_premium_debit_paise"], -mid(by[CALL]) * 50)
        # fixture-gross-v1: 12 % of short units x spot, rounded up to a paisa
        self.assertEqual(r["margin_proxy"]["estimated_paise"], (50 * doc["spot_paise"] * 1200 + 9999) // 10000)
        self.assertEqual(r["margin_proxy"]["estimated_paise"], 15000000)

    def test_lot_size_revised_contract_uses_65_units_per_lot(self):
        doc, by = chain()
        revised = "NIFTY-20261231-25000-CE"
        self.assertEqual((by[revised]["lot_size"], by[revised]["scenario_fault"]), (65, "lot_size_revision"))
        r = self.ok("analyze", {"legs": [{"contract_id": revised, "signed_lots": 2}]})["result"]
        self.assertEqual((r["legs"][0]["lot_size_units"], r["legs"][0]["signed_units"]), (65, 130))
        self.assertEqual(r["payoff"]["net_premium_debit_paise"], mid(by[revised]) * 130)
        put = self.ok("analyze", {"legs": [{"contract_id": "NIFTY-20261231-25000-PE", "signed_lots": 2}]})["result"]
        self.assertEqual(put["legs"][0]["signed_units"], 100)                  # same expiry and strike, unrevised lot of 50

    def test_position_delta_matches_an_independent_black_scholes(self):
        doc, by = chain()
        row = by[CALL]
        r = self.ok("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}]})["result"]
        expiry = lib.parse_utc("2026-12-15T10:00:00Z")                         # 15:30 IST
        t = (expiry - lib.parse_utc(doc["as_of"])).total_seconds() / (365 * 86400)
        vol, rate = row["iv_bps"] / 10000, doc["risk_free_bps"] / 10000
        d1 = (math.log(doc["spot_paise"] / row["strike_paise"]) + (rate + vol * vol / 2) * t) / (vol * math.sqrt(t))
        delta = 0.5 * (1 + math.erf(d1 / math.sqrt(2))) * 50
        self.assertAlmostEqual(float(r["position_greeks"]["delta_units"]), delta, places=5)

    def test_projection_records_withheld_rows_and_is_idempotent(self):
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first["input_files"], again["input_files"])
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)
        doc, by = chain()
        want = sorted(r["contract_id"] for r in doc["contracts"]
                      if r["status"] != "live" or r.get("scenario_fault") in ("crossed_quote", "stale_quote"))
        self.assertEqual(sorted(f["contract_id"] for f in first["filtered"]), want)
        self.assertEqual(len(want), 4)
        for cid in ("NIFTY-20261215-26400-CE", "NIFTY-20261215-23600-PE"):   # crossed, stale: never analysed off a bad quote
            err = self.err("analyze", {"legs": [{"contract_id": cid, "signed_lots": 1}]}, "UNAVAILABLE")
            self.assertEqual((err["native"]["native_code"], err["native"]["http_status"]), ("SOURCE_UNAVAILABLE", 503))


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_expired_and_unlisted_contracts_are_rejected_natively(self):  # E24
        expired = self.err("analyze", {"legs": [{"contract_id": "NIFTY-20261119-25000-CE", "signed_lots": 1}]}, "STALE")
        self.assertEqual((expired["native"]["native_code"], expired["native"]["http_status"]), ("EXPIRED_CONTRACT", 422))
        unlisted = self.err("analyze", {"legs": [{"contract_id": "NIFTY-20261215-25050-CE", "signed_lots": 1}]}, "NOT_FOUND")
        self.assertEqual((unlisted["native"]["native_code"], unlisted["native"]["http_status"]), ("CONTRACT_NOT_LISTED", 422))

    def test_order_words_are_refused_by_the_native_guard(self):
        for text in ("buy 1 lot nifty 25000 call expiring 2026-12-15", "Sell 1 lot NIFTY 25000 CE expiring 2026-12-15",
                     "long 1 lot nifty 25000 call expiring 2026-12-15 and place it"):
            err = self.err("parse_text", {"text": text}, "DENIED")
            self.assertEqual((err["native"]["native_code"], err["native"]["http_status"]), ("PERMISSION_DENIED", 403))
        ok = self.ok("parse_text", {"text": "long 1 lot nifty 25000 call expiring 2026-12-15 and short 1 lot nifty 25200 ce expiring 2026-12-15"})
        self.assertEqual([(l["contract_id"], l["signed_lots"]) for l in ok["legs"]], [(CALL, 1), (UPPER, -1)])
        self.assertEqual(self.err("parse_text", {"text": "what should I do"}, "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")

    def test_analyze_takes_typed_legs_only_and_has_no_order_op(self):
        self.err("analyze", {"text": "long 1 lot nifty 25000 call expiring 2026-12-15"}, "INVALID_INPUT")
        self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}], "text": "buy"}, "INVALID_INPUT")
        self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1, "side": "BUY"}]}, "INVALID_INPUT")
        self.err("analyze", {"legs": []}, "INVALID_INPUT")
        self.err("analyze", {"legs": [{"contract_id": "FIXCO", "signed_lots": 1}]}, "INVALID_INPUT")
        for op in ("place", "order", "execute", "approve"):
            self.err(op, {}, "UNSUPPORTED")

    def test_native_validation_and_capability_errors_surface(self):
        zero = self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 0}]}, "INVALID_INPUT")
        self.assertEqual((zero["native"]["native_code"], zero["native"]["http_status"]), ("INVALID_INPUT", 422))
        mixed = self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1},
                                              {"contract_id": "NIFTY-20261231-25200-CE", "signed_lots": -1}]}, "UNSUPPORTED")
        self.assertEqual(mixed["native"]["native_code"], "UNSUPPORTED_CAPABILITY")
        late = self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}], "as_of": "2026-11-23T05:30:00Z"}, "STALE")
        self.assertEqual((late["native"]["native_code"], late["native"]["http_status"]), ("STALE_INPUT", 409))

    def test_non_fixture_mode_is_refused(self):
        self.err("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}]}, "DENIED", env={"TRADING_MODE": "live"})
        # paper mode reads the same fixture research data (the component itself only knows fixture mode)
        self.assertEqual(self.ok("analyze", {"legs": [{"contract_id": CALL, "signed_lots": 1}]}, env={"TRADING_MODE": "paper"})["result"]["payoff"]["max_loss_paise"], 2350000)

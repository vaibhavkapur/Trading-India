import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402
from platform_contracts import canon  # noqa: E402

C = "fo-margin-optimization"
CALL, HEDGE = "NIFTY-20261215-25000-CE", "NIFTY-20261215-25200-CE"
CROSSED, STALE, REVISED = "NIFTY-20261215-26400-CE", "NIFTY-20261215-23600-PE", "NIFTY-20261231-25000-CE"
LABEL = "synthetic preview fixture authored by the flagship"
WIDE = {"max_added_lots": 1, "max_added_premium_paise": 3000000, "max_gross_units": 100}
AUTHORED = json.loads(pathlib.Path(__file__).with_name("previews.demo.json").read_text())


def chain():
    doc = lib.Scenario().json("options_chain.json")
    return doc, {r["contract_id"]: r for r in doc["contracts"]}


def mid(row):
    return (row["bid_paise"] + row["ask_paise"]) // 2


def leg(cid, side, units):
    return {"contract_id": cid, "side": side, "quantity_units": units}


def stress_model(legs, doc, by):
    """synthetic-stress-v1 as defined in the audit: long premium + 50 INR/unit short add-on + worst expiry-intrinsic loss over five spot shocks."""
    premium = sum(mid(by[c]) * u for c, s, u in legs if s == "BUY")
    addon = sum(5000 * u for c, s, u in legs if s == "SELL")
    grid = []
    for bps in (-500, -250, 0, 250, 500):
        stressed = (doc["spot_paise"] * (10000 + bps) + 5000) // 10000
        loss = 0
        for c, s, u in legs:
            k = by[c]["strike_paise"]
            intrinsic = max(0, stressed - k if by[c]["right"] == "CE" else k - stressed)
            loss += intrinsic * u * (1 if s == "SELL" else -1)
        grid.append(loss)
    return {"long_premium_paise": premium, "short_addon_paise": addon, "stress_loss_paise": max(0, max(grid))}, grid


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.fo-margin-optimization/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["contracts"]), ("ok", "fixture", 62))
        self.assertEqual(self.ok("capabilities")["writes"], [])

    def test_job_shape_units_and_determinism(self):
        req = {"legs": [leg(CALL, "SELL", 100)]}
        a, b = self.ok("margin", req), self.ok("margin", req)
        self.assertEqual(sorted(a), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(a["research_only"], True)
        self.assertEqual(a["manifest"]["result_hash"], canon.hash_value(a["result"]))
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        r = a["result"]
        self.assertEqual(r["as_of"], chain()[0]["as_of"])
        self.assertEqual(r["legs"], [{"contract_id": CALL, "side": "SELL", "quantity_units": 100, "lot_size_units": 50, "lots": 2}])
        self.assertEqual(r["model"]["model_id"], "synthetic-stress-v1")
        self.assertEqual(sum(r["model"]["components"].values()), r["model"]["required_paise"])
        self.assertEqual(sorted(r["broker_preview"]), ["available_paise", "basket_name", "components", "difference_components_paise", "initial_paise",
                                                       "is_broker_response", "label", "native_error_code", "preview_minus_model_paise",
                                                       "required_paise", "status"])
        self.assertEqual((r["broker_preview"]["label"], r["broker_preview"]["is_broker_response"]), (LABEL, False))
        self.assertEqual(r["native"]["schema_version"], "1.0")


class ScenarioTest(AdapterTestCase):
    component = C

    def test_short_call_stress_grid_margin_matches_a_hand_computation(self):
        doc, by = chain()
        cid = "NIFTY-20261215-25300-CE"
        parts, grid = stress_model([(cid, "SELL", 100)], doc, by)
        # +5 %: (26250.00 - 25300.00) x 100 units = 95,000.00; +2.5 %: (25625.00 - 25300.00) x 100 = 32,500.00; add-on 50.00 x 100
        self.assertEqual(grid, [0, 0, 0, 3250000, 9500000])
        self.assertEqual(parts, {"long_premium_paise": 0, "short_addon_paise": 500000, "stress_loss_paise": 9500000})
        m = self.ok("margin", {"legs": [leg(cid, "SELL", 100)]})["result"]["model"]
        self.assertEqual(m["components"], parts)
        self.assertEqual(m["required_paise"], 10000000)
        self.assertEqual(m["signed_loss_by_expiry_paise"], {"2026-12-15": grid})
        self.assertEqual(m["spot_shocks_bps"], [-500, -250, 0, 250, 500])
        self.assertEqual((m["gross_paise"], m["offset_paise"], m["peak_paise"]), (10000000, 0, 10000000))

    def test_named_demo_baskets_compare_against_the_authored_preview_fixture(self):
        doc, by = chain()
        self.assertEqual((AUTHORED["label"], len(AUTHORED["baskets"])), (LABEL, 2))
        short, spread = AUTHORED["baskets"]
        r = self.ok("margin", {"legs": short["legs"]})["result"]
        self.assertEqual(r["status"], "ok")
        pv = r["broker_preview"]
        self.assertEqual((pv["status"], pv["label"], pv["basket_name"]), ("ok", LABEL, "demo-short-call-25000"))
        self.assertEqual((pv["required_paise"], pv["initial_paise"], pv["components"]), (6700000, 6700000, short["components"]))
        self.assertIsNone(pv["available_paise"])                       # no option account in the scenario: unknown, not zero
        self.assertEqual(r["model"]["required_paise"], 6500000)        # (26250 - 25000) x 50 + 50 x 50, in rupees 62,500 + 2,500
        self.assertEqual(pv["preview_minus_model_paise"], 200000)
        self.assertEqual(pv["difference_components_paise"], {"long_premium_paise": 0, "short_addon_paise": 200000, "stress_loss_paise": 0})
        r2 = self.ok("margin", {"legs": spread["legs"]})["result"]
        parts, _ = stress_model([(CALL, "SELL", 50), (HEDGE, "BUY", 50)], doc, by)
        self.assertEqual(parts, {"long_premium_paise": mid(by[HEDGE]) * 50, "short_addon_paise": 250000, "stress_loss_paise": 1000000})
        self.assertEqual(r2["model"]["components"], parts)
        self.assertEqual(r2["broker_preview"]["basket_name"], "demo-bear-call-spread-25000-25200")
        self.assertEqual(r2["broker_preview"]["preview_minus_model_paise"], spread["required_paise"] - sum(parts.values()))
        self.assertEqual(r2["model"]["peak_paise"], 6500000)           # the short leg alone, before the hedge is added

    def test_preview_is_reported_unavailable_for_any_other_basket(self):
        for legs in ([leg(CALL, "SELL", 100)],                                      # same contract, other size
                     [leg(HEDGE, "BUY", 50), leg(CALL, "SELL", 50)],                # the demo spread in another order
                     [leg("NIFTY-20261231-25000-PE", "SELL", 50)]):                 # an expiry with no preview book at all
            r = self.ok("margin", {"legs": legs})["result"]
            pv = r["broker_preview"]
            self.assertEqual((r["status"], pv["status"], pv["native_error_code"]), ("partial", "unavailable", "SOURCE_UNAVAILABLE"), legs)
            for k in ("required_paise", "initial_paise", "components", "preview_minus_model_paise", "difference_components_paise", "basket_name"):
                self.assertIsNone(pv[k], k)
            self.assertEqual(r["coverage"], {"available": 1, "requested": 2})
            self.assertGreater(r["model"]["required_paise"], 0)                     # the model estimate is still returned

    def test_adding_the_top_ranked_hedge_lowers_required_margin(self):
        doc, by = chain()
        base = self.ok("margin", {"legs": [leg(CALL, "SELL", 50)], "constraint": WIDE})["result"]
        sc = base["hedge_scenarios"]
        self.assertEqual([s["rank"] for s in sc], list(range(1, len(sc) + 1)))
        self.assertEqual([s["required_paise"] for s in sc], sorted(s["required_paise"] for s in sc))
        top = sc[0]
        self.assertEqual(top["added_leg"], {"contract_id": "NIFTY-20261215-25100-CE", "side": "BUY", "quantity_units": 50, "lot_size_units": 50, "lots": 1})
        self.assertEqual(top["added_premium_paise"], mid(by["NIFTY-20261215-25100-CE"]) * 50)
        baseline = next(s for s in sc if s["added_leg"] is None)
        self.assertEqual((baseline["required_paise"], baseline["change_from_baseline_paise"]), (base["model"]["required_paise"], 0))
        self.assertLess(top["required_paise"], baseline["required_paise"])
        self.assertEqual(top["change_from_baseline_paise"], top["required_paise"] - base["model"]["required_paise"])
        hedged = self.ok("margin", {"legs": [leg(CALL, "SELL", 50), {k: top["added_leg"][k] for k in ("contract_id", "side", "quantity_units")}]})["result"]
        self.assertEqual(hedged["model"]["required_paise"], top["required_paise"])
        self.assertLess(hedged["model"]["required_paise"], base["model"]["required_paise"])
        parts, _ = stress_model([(CALL, "SELL", 50), ("NIFTY-20261215-25100-CE", "BUY", 50)], doc, by)
        self.assertEqual(hedged["model"]["required_paise"], sum(parts.values()))
        # the crossed row has no usable premium and is never offered as a hedge
        self.assertNotIn(CROSSED, [s["added_leg"]["contract_id"] for s in sc if s["added_leg"]])
        # under the component's default 5,000.00 premium cap no hedge on this chain qualifies: only the baseline is ranked
        default = self.ok("margin", {"legs": [leg(CALL, "SELL", 50)]})["result"]
        self.assertEqual([s["added_leg"] for s in default["hedge_scenarios"]], [None])

    def test_lot_size_revised_contract_and_projection(self):
        r = self.ok("margin", {"legs": [leg(REVISED, "SELL", 130)]})["result"]
        self.assertEqual(r["legs"], [{"contract_id": REVISED, "side": "SELL", "quantity_units": 130, "lot_size_units": 65, "lots": 2}])
        self.assertEqual(r["model"]["components"], {"long_premium_paise": 0, "short_addon_paise": 650000, "stress_loss_paise": 125000 * 130})
        proj, again = self.ok("project"), self.ok("project")
        self.assertEqual(proj["input_files"], again["input_files"])
        doc, by = chain()
        self.assertEqual(sorted(f["contract_id"] for f in proj["filtered"]),
                         sorted(c for c, x in by.items() if x["status"] != "live" or x.get("scenario_fault") in ("crossed_quote", "stale_quote")))
        self.assertEqual({e: m["contracts"] for e, m in proj["markets"].items()}, {"2026-11-25": 62, "2026-12-15": 60, "2026-12-31": 62})
        self.assertEqual([e for e, m in proj["markets"].items() if m["preview_book"]], ["2026-12-15"])
        self.assertEqual(proj["preview_fixture"]["label"], LABEL)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_quantity_that_is_not_a_lot_multiple_is_rejected_natively(self):
        for cid, units in ((CALL, 75), (CALL, 1), (REVISED, 50), (REVISED, 100)):   # the revised contract trades in 65s, not 50s
            err = self.err("margin", {"legs": [leg(cid, "SELL", units)]}, "INVALID_INPUT")
            self.assertEqual((err["native"]["native_code"], err["native"]["http_status"]), ("INVALID_LOT", 422), (cid, units))

    def test_contracts_outside_the_projected_universe_are_rejected_natively(self):
        for cid in ("NIFTY-20261119-25000-CE", "NIFTY-20261215-25050-CE", CROSSED, STALE):   # expired, unlisted, crossed, stale
            err = self.err("margin", {"legs": [leg(cid, "SELL", 50)]}, "UNSUPPORTED")
            self.assertEqual(err["native"]["native_code"], "UNSUPPORTED_CAPABILITY", cid)

    def test_invalid_requests(self):
        bad_side = self.err("margin", {"legs": [leg(CALL, "sell", 50)]}, "INVALID_INPUT")
        self.assertEqual(bad_side["native"]["native_code"], "INVALID_INPUT")
        dup = self.err("margin", {"legs": [leg(CALL, "SELL", 50), leg(CALL, "BUY", 50)]}, "INVALID_INPUT")
        self.assertEqual(dup["native"]["native_code"], "INVALID_INPUT")
        cons = self.err("margin", {"legs": [leg(CALL, "SELL", 50)], "constraint": {"max_added_lots": 9}}, "INVALID_INPUT")
        self.assertEqual(cons["native"]["native_code"], "INVALID_INPUT")
        self.assertIsNone(self.err("margin", {"legs": [{"contract_id": CALL, "side": "SELL", "lots": 1}]}, "INVALID_INPUT")["native"])
        self.err("margin", {"legs": []}, "INVALID_INPUT")
        self.err("margin", {"legs": [leg("FIXCO", "SELL", 50)]}, "INVALID_INPUT")
        self.err("margin", {"legs": [leg(CALL, "SELL", 50), leg("NIFTY-20261231-25200-CE", "BUY", 50)]}, "UNSUPPORTED")
        for op in ("place", "order", "execute", "preview_live"):
            self.err(op, {}, "UNSUPPORTED")

    def test_live_read_only_kite_path_is_unreachable(self):
        env = {"TRADING_MODE": "live_read_only", "KITE_PREVIEW_AUTHORIZED": "yes", "KITE_API_KEY": "abcd1234", "KITE_ACCESS_TOKEN": "abcd1234"}
        self.err("margin", {"legs": [leg(CALL, "SELL", 50)]}, "DENIED", env=env)
        # in paper mode the adapter still pins the component to its fixture engine: same model, same preview fixture, no network source
        r = self.ok("margin", {"legs": [leg(CALL, "SELL", 50)]}, env=dict(env, TRADING_MODE="paper"))["result"]
        self.assertEqual((r["model"]["model_id"], r["broker_preview"]["label"], r["model"]["required_paise"]), ("synthetic-stress-v1", LABEL, 6500000))

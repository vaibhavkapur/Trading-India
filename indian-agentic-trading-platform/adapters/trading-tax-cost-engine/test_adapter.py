import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib, serve  # noqa: E402

C = "trading-tax-cost-engine"
DAY = "2026-11-27"


def half_up(n: int, d: int) -> int:
    """round-half-up of n/d for non-negative integers."""
    return (2 * n + d) // (2 * d)


def by_hand(policy: dict, broker: str, exchange: str, side: str, qty: int, price_paise: int) -> dict:
    """Every fee component in integer paise, from the policy.json rates and each component's stated rounding rule."""
    sched = next(s for s in policy["fees"]["schedules"] if (s["broker"], s["exchange"]) == (broker, exchange))
    turnover = qty * price_paise
    out = {}
    for c in sched["components"]:
        if side not in c["sides"] or c["name"] == "gst":
            continue
        if "flat_paise" in c:
            amount = c["flat_paise"]
            assert c["rounding"] == "none"
        elif c["rounding"] == "half_up_paise":
            amount = half_up(turnover * c["rate_ppm"], 10 ** 6)
        elif c["rounding"] == "half_up_rupee":
            amount = half_up(turnover * c["rate_ppm"], 10 ** 8) * 100
        else:
            raise AssertionError("unknown rounding %r" % c["rounding"])
        if "cap_paise" in c and c["rate_ppm"]:
            amount = min(amount, c["cap_paise"])
        out[c["name"]] = amount
    gst = next(c for c in sched["components"] if c["name"] == "gst")
    assert gst["rounding"] == "half_up_paise"
    out["gst"] = half_up(sum(out.get(n, 0) for n in gst["base"]) * gst["rate_ppm"], 10 ** 6)
    return {"schedule_id": sched["schedule_id"], "effective_from": sched["effective_from"], "components": out, "total": sum(out.values())}


def micro(paise: int) -> str:
    return "%d.%02d00" % (paise // 100, paise % 100)


class ContractTest(AdapterTestCase):
    component = C

    def test_contract_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.trading-tax-cost-engine/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["schema_version"], h["native"]["fee_schedules_count"], h["native"]["storage"]["enabled"]),
                         ("ok", "1.0.0", 16, False))
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], [])
        self.assertEqual(caps["schedules"], sorted(s["schedule_id"] for s in self.scenario().json("policy.json")["fees"]["schedules"]))
        self.assertEqual(len(caps["native"]["schedule_ids"]), 16)

    def test_estimate_shape_units_and_schedule_identity(self):
        r = self.ok("estimate", {"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 10, "price_paise": 12345, "trade_date": DAY})
        self.assertEqual(sorted(r), ["components", "currency", "fee_schedules_sha256", "fees_revision", "is_estimate", "native",
                                     "schedule_effective_date", "schedule_id", "total_paise", "turnover_paise"])
        self.assertIs(r["is_estimate"], True)
        self.assertIsInstance(r["total_paise"], int)
        self.assertEqual(r["turnover_paise"], 123450)
        for c in r["components"]:
            self.assertRegex(c["amount_micro_inr"], r"^(0|[1-9][0-9]*)\.[0-9]{4}$")
        self.assertEqual((r["schedule_id"], r["schedule_effective_date"], r["fees_revision"]),
                         ("fee-zerodha-nse-delivery", "2026-11-01", "fees-fixture-2026-11-01"))
        proj = self.ok("project")
        self.assertEqual(r["fee_schedules_sha256"], "sha256:" + proj["fee_schedules_sha256"])
        on_disk = lib.file_sha256(lib.run_dir(C) / "fixtures" / "fee_schedules.v1.json")
        self.assertEqual(proj["fee_schedules_sha256"], on_disk)
        self.assertEqual(r["native"]["schedule_id"], "fee-zerodha-nse-delivery-buy")

    def test_persistent_driver_gives_the_same_estimates_as_a_fresh_process(self):
        # Inside the coordinator's worker the engine driver stays alive between calls; results must not depend on that.
        reqs = [{"broker": b, "exchange": x, "side": side, "quantity": q, "price_paise": px, "trade_date": DAY}
                for b, x, side, q, px in (("zerodha", "NSE", "BUY", 10, 12345), ("upstox", "BSE", "SELL", 25, 12400), ("zerodha", "NSE", "BUY", 10, 12345))]
        served = serve(C, [("estimate", r) for r in reqs] + [("estimate", dict(reqs[0], quantity=0)), ("estimate", reqs[1])])
        for r, got in zip(reqs, served):
            one = call(C, "estimate", r)
            self.assertTrue(got["ok"], got.get("error"))
            self.assertEqual((got["result"], got["evidence"]["output_hash"]), (one["result"], one["evidence"]["output_hash"]))
        self.assertFalse(served[3]["ok"])                                    # a rejected trade does not poison the driver
        self.assertEqual(served[4]["result"], served[1]["result"])

    def test_projection_covers_all_eight_schedules_on_both_sides(self):
        p = self.ok("project")
        policy = self.scenario().json("policy.json")
        want = {"%s-%s" % (s["schedule_id"], side) for s in policy["fees"]["schedules"] for side in ("buy", "sell")}
        self.assertEqual(set(p["native_schedule_to_policy"]), want)
        self.assertEqual(len(want), 16)
        self.assertEqual(p["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(self.ok("project")["input_files"], p["input_files"])


class ScenarioTest(AdapterTestCase):
    component = C

    def check(self, policy, broker, exchange, side, qty, price):
        want = by_hand(policy, broker, exchange, side, qty, price)
        got = self.ok("estimate", {"broker": broker, "exchange": exchange, "side": side, "quantity": qty, "price_paise": price, "trade_date": DAY})
        label = (broker, exchange, side, qty, price)
        self.assertEqual({c["name"]: c["amount_micro_inr"] for c in got["components"]},
                         {n: micro(v) for n, v in want["components"].items()}, label)
        self.assertEqual(got["total_paise"], want["total"], label)
        self.assertEqual((got["schedule_id"], got["schedule_effective_date"]), (want["schedule_id"], want["effective_from"]), label)
        return got, want

    def test_named_cases_match_hand_computation_exactly(self):
        policy = self.scenario().json("policy.json")
        # zerodha NSE BUY 10 @ 123.45: zero brokerage, STT 1.2345 -> Rs 1, stamp duty 18.5 p -> 19 p
        got, want = self.check(policy, "zerodha", "NSE", "BUY", 10, 12345)
        self.assertEqual(want["components"], {"brokerage": 0, "stt": 100, "exchange_txn": 4, "sebi_fee": 0, "stamp_duty": 19, "gst": 1})
        self.assertEqual(got["total_paise"], 124)
        # upstox BSE SELL 20 @ 123.40: 0.1 % brokerage, DP 18.50, GST on brokerage + exchange + sebi + DP
        got, want = self.check(policy, "upstox", "BSE", "SELL", 20, 12340)
        self.assertEqual(want["components"], {"brokerage": 247, "stt": 200, "exchange_txn": 9, "sebi_fee": 0, "dp_charges": 1850, "gst": 379})
        self.assertEqual(got["total_paise"], 2685)
        # groww NSE SELL 300 @ 156.00
        got, want = self.check(policy, "groww", "NSE", "SELL", 300, 15600)
        self.assertEqual(want["components"]["dp_charges"], 1650)
        # dhan BSE BUY 50 @ 122.20
        self.check(policy, "dhan", "BSE", "BUY", 50, 12220)
        # upstox NSE BUY 1000 @ 123.45: brokerage 0.1 % = Rs 123.45 is capped at Rs 20
        got, want = self.check(policy, "upstox", "NSE", "BUY", 1000, 12345)
        self.assertEqual(want["components"]["brokerage"], 2000)
        # half-way rounding: turnover Rs 500 -> STT 0.50 -> Rs 1; exchange 1.5 p -> 2 p; stamp 7.5 p -> 8 p
        got, want = self.check(policy, "zerodha", "NSE", "BUY", 4, 12500)
        self.assertEqual(want["components"], {"brokerage": 0, "stt": 100, "exchange_txn": 2, "sebi_fee": 0, "stamp_duty": 8, "gst": 0})
        self.assertEqual(got["total_paise"], 110)

    def test_every_schedule_and_side_matches_hand_computation(self):
        policy = self.scenario().json("policy.json")
        for s in policy["fees"]["schedules"]:
            for side in ("BUY", "SELL"):
                self.check(policy, s["broker"], s["exchange"], side, 75, 84215)

    def test_sell_has_dp_charges_and_no_stamp_duty_buy_the_reverse(self):
        req = {"broker": "groww", "exchange": "BSE", "quantity": 20, "price_paise": 84200, "trade_date": DAY}
        buy = self.ok("estimate", dict(req, side="BUY"))
        sell = self.ok("estimate", dict(req, side="SELL"))
        b, s = {c["name"]: c["amount_micro_inr"] for c in buy["components"]}, {c["name"]: c["amount_micro_inr"] for c in sell["components"]}
        self.assertEqual(sorted(b), ["brokerage", "exchange_txn", "gst", "sebi_fee", "stamp_duty", "stt"])
        self.assertEqual(sorted(s), ["brokerage", "dp_charges", "exchange_txn", "gst", "sebi_fee", "stt"])
        self.assertEqual(s["dp_charges"], "16.5000")
        self.assertEqual(b["stamp_duty"], "2.5300")               # 1,684,000 p x 150 ppm = 252.6 p -> 253 p
        native_sell = {ln["component"]: ln for ln in sell["native"]["lines"]}
        native_buy = {ln["component"]: ln for ln in buy["native"]["lines"]}
        self.assertEqual((native_sell["stamp_duty"]["amount"], native_sell["stamp_duty"]["status"]), ("0.00", "NOT_APPLICABLE"))
        self.assertEqual((native_buy["dp_charges"]["amount"], native_buy["dp_charges"]["status"]), ("0.00", "NOT_APPLICABLE"))
        self.assertEqual(native_sell["stt"]["rounding_rule"], {"precision": 0, "mode": "ROUND_HALF_UP"})

    def test_same_request_same_result_and_nothing_persisted(self):
        from adapter_testing import call
        req = {"broker": "dhan", "exchange": "NSE", "side": "SELL", "quantity": 50, "price_paise": 12285, "trade_date": DAY}
        a, b = call(C, "estimate", req), call(C, "estimate", req)
        self.assertTrue(a["ok"] and b["ok"])
        self.assertEqual(a["evidence"]["output_hash"], b["evidence"]["output_hash"])
        rd = lib.run_dir(C)
        self.assertEqual([p for p in rd.rglob("*") if p.suffix in (".sqlite3", ".sqlite", ".db")], [])


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_date_before_effective_from_is_not_found_with_native_code(self):
        req = {"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 10, "price_paise": 12345}
        err = self.err("estimate", dict(req, trade_date="2026-10-31"), "NOT_FOUND")
        self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("SCHEDULE_NOT_FOUND", 404))
        self.assertEqual(err["native"]["details"]["trade_date_ist"], "2026-10-31")
        self.assertEqual(self.ok("estimate", dict(req, trade_date="2026-11-01"))["schedule_effective_date"], "2026-11-01")   # first effective day
        unknown = self.err("estimate", dict(req, broker="icici", trade_date=DAY), "NOT_FOUND")
        self.assertEqual(unknown["native"]["native_code"], "SCHEDULE_NOT_FOUND")

    def test_float_and_sub_paise_prices_are_rejected(self):
        req = {"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 10, "trade_date": DAY}
        self.err("estimate", dict(req, price_paise=12345.5), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise=12345.0), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise="12345.5"), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise="123.455"), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise=0), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise=12345, quantity=1.5), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise=12345, quantity=-1), "INVALID_INPUT")
        self.err("estimate", dict(req, price_paise=True), "INVALID_INPUT")

    def test_invalid_requests_and_undisclosed_native_paths(self):
        req = {"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 10, "price_paise": 12345, "trade_date": DAY}
        self.err("estimate", {k: v for k, v in req.items() if k != "trade_date"}, "INVALID_INPUT")   # never defaults to today
        self.err("estimate", dict(req, trade_date="2026-13-45"), "INVALID_INPUT")
        self.err("estimate", dict(req, exchange="MCX"), "INVALID_INPUT")
        self.err("estimate", dict(req, side="SHORT"), "INVALID_INPUT")
        self.err("estimate", {}, "INVALID_INPUT")
        for op in ("serve", "demo", "realize_pnl", "reconcile", "fy_report"):   # persisting / ledger paths are not reachable
            self.err(op, req, "UNSUPPORTED")

    def test_non_fixture_mode_is_refused(self):
        req = {"broker": "zerodha", "exchange": "NSE", "side": "BUY", "quantity": 10, "price_paise": 12345, "trade_date": DAY}
        self.err("estimate", req, "DENIED", env={"TRADING_MODE": "live"})
        self.err("estimate", req, "DENIED", env={"TRADING_MODE": "sandbox"})

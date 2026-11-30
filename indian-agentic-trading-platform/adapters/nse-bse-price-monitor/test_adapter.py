import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call  # noqa: E402

C = "nse-bse-price-monitor"
T0 = "2026-11-27T03:45:00Z"
T90 = "2026-11-27T03:46:30Z"
NSE = "fixture:NSE:CASH:EQ:FIXCO"
BSE = "fixture:BSE:CASH:A:FIXCO"
FORBIDDEN_KEYS = ("order", "buy", "sell", "side", "quantity", "limit", "instruction", "product", "dispatch", "route")
FORBIDDEN_VALUES = ("BUY", "SELL", "LIMIT", "MARKET", "DELIVERY", "INTRADAY")


def quotes(sc, listing, broker):
    out, seen = [], set()
    for e in sc.jsonl("quotes.jsonl"):
        if e["event_type"] == "quote.observed" and e["payload"]["listing_id"] == listing and e["source"]["broker"] == broker and e["event_id"] not in seen:
            seen.add(e["event_id"])
            out.append(e)
    return out


def ceil_fee(notional, bps):
    return -(-notional * bps // 10000)


def flat_bps(sc, schedule_ids):
    """Independent derivation of the flat bps from policy.json, in exact fractions."""
    from fractions import Fraction
    out = {}
    for side in ("BUY", "SELL"):
        worst = Fraction(0)
        for s in sc.json("policy.json")["fees"]["schedules"]:
            if s["schedule_id"] not in schedule_ids:
                continue
            comps = [c for c in s["components"] if side in c["sides"]]
            prop = {c["name"]: Fraction(c.get("rate_ppm", 0)) for c in comps if "base" not in c}
            ppm = sum(prop.values())
            for c in comps:
                if "base" in c:
                    ppm += Fraction(c["rate_ppm"], 1000000) * sum(prop.get(b, 0) for b in c["base"])
            worst = max(worst, ppm)
        bps = worst / 100
        out[side] = int(bps) + (1 if bps != int(bps) else 0)
    return out


def walk(v, path=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield "key", k
            yield from walk(x, path + "/" + k)
    elif isinstance(v, list):
        for x in v:
            yield from walk(x, path)
    else:
        yield "value", v


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertIn("monitor.report/v1", self.ok("contract_version")["native_schemas"])
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["rows"], h["native"]["aligned_pairs"], h["native"]["status"]), ("ok", 12, 4, "partial"))
        cap = self.ok("capabilities")
        self.assertEqual((cap["writes"], cap["symbols"]), ([], ["DEMOBANK", "FIXCO"]))

    def test_job_shape_units_and_recorded_sources(self):
        r = self.ok("discrepancy", {"symbol": "FIXCO", "from": T0, "to": "2026-11-27T03:45:10Z"})
        self.assertEqual(set(r), {"result", "manifest", "limitations", "research_only"})
        self.assertIs(r["research_only"], True)
        res = r["result"]
        self.assertEqual(res["sources"], {"NSE": "zerodha", "BSE": "zerodha"})
        self.assertEqual(res["listings"], {"NSE": NSE, "BSE": BSE})
        self.assertEqual(res["parameters"], {"target_shares": 100, "max_age_ms": 5000, "max_skew_ms": 1000})
        self.assertEqual(res["fees"]["schedules"], ["fee-zerodha-nse-delivery", "fee-zerodha-bse-delivery"])
        self.assertIn("flat", res["fees"]["simplification"])
        self.assertIs(res["executable"], False)
        m = r["manifest"]
        self.assertEqual((m["component"], m["native_schema"], m["seed"], m["temporal_splits"]), (C, "monitor.report/v1", None, []))
        self.assertEqual(m["native_job_id"], res["native"]["job_id"])
        self.assertRegex(m["native_job_id"], r"^[0-9a-f]{64}$")
        for o in res["observations"]:
            self.assertEqual([d["direction"] for d in o["directions"]], ["NSE_ask_vs_BSE_bid", "BSE_ask_vs_NSE_bid"])
            for d in o["directions"]:
                for k in ("gross_paise", "fee_paise", "estimated_net_paise", "matched_shares"):
                    self.assertIs(type(d[k]), int)
                self.assertEqual(d["estimated_net_paise"], d["gross_paise"] - d["fee_paise"])
                self.assertIn("settlement_unverified", d["feasibility_flags"])
                self.assertIn("inventory_unknown", d["feasibility_flags"])
        self.assertTrue(any("not executable arbitrage" in l for l in r["limitations"]))
        self.assertTrue(any("synthetic" in l and "not evidence of real profitability" in l for l in r["limitations"]))

    def test_output_is_byte_stable(self):
        req = {"symbol": "DEMOBANK", "from": T0, "to": T90, "nse_source": "groww", "bse_source": "dhan"}
        a, b = call(C, "discrepancy", req), call(C, "discrepancy", req)
        self.assertTrue(a["ok"])
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        self.assertEqual(a["evidence"]["output_hash"], b["evidence"]["output_hash"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_hand_picked_aligned_pair_gross_and_fee_adjusted(self):
        sc = self.scenario()
        n = quotes(sc, NSE, "zerodha")[0]
        b = quotes(sc, BSE, "zerodha")[0]
        self.assertEqual((n["occurred_at"], b["occurred_at"]), (T0, T0))        # same source second: skew 0
        np_, bp = n["payload"], b["payload"]
        self.assertEqual((np_["bid_paise"], np_["bid_qty"], np_["ask_paise"], np_["ask_qty"]), (12345, 56, 12360, 133))
        self.assertEqual((bp["bid_paise"], bp["bid_qty"], bp["ask_paise"], bp["ask_qty"]), (12340, 123, 12370, 93))
        bps = flat_bps(sc, ["fee-zerodha-nse-delivery", "fee-zerodha-bse-delivery"])
        self.assertEqual(bps, {"BUY": 12, "SELL": 11})                          # 1196.02 ppm and 1046.02 ppm, rounded up
        res = self.ok("discrepancy", {"symbol": "FIXCO", "from": T0, "to": "2026-11-27T03:45:03Z"})["result"]
        self.assertEqual((res["fees"]["ask_leg_fee_bps"], res["fees"]["bid_leg_fee_bps"]), (12, 11))
        obs = [o for o in res["observations"] if o["nse_quote_event_id"] == n["event_id"] and o["bse_quote_event_id"] == b["event_id"]]
        self.assertEqual(len(obs), 1)
        self.assertEqual((obs[0]["exchange_skew_ms"], obs[0]["oldest_age_ms"], obs[0]["observed_at"]), (0, 53, "2026-11-27T03:45:00.053Z"))
        d1, d2 = obs[0]["directions"]
        # NSE ask against BSE bid: 100 shares (target), 100 * (12340 - 12360) = -2000 paise gross
        shares = min(100, np_["ask_qty"], bp["bid_qty"])
        gross = shares * bp["bid_paise"] - shares * np_["ask_paise"]
        fee = ceil_fee(shares * np_["ask_paise"], 12) + ceil_fee(shares * bp["bid_paise"], 11)
        self.assertEqual((shares, gross, fee), (100, -2000, 1484 + 1358))
        self.assertEqual((d1["matched_shares"], d1["gross_paise"], d1["fee_paise"], d1["estimated_net_paise"]), (100, -2000, 2842, -4842))
        self.assertEqual((d1["ask_leg"]["listing_id"], d1["ask_leg"]["price_paise"], d1["ask_leg"]["fee_paise"]), (NSE, 12360, 1484))
        self.assertEqual((d1["bid_leg"]["listing_id"], d1["bid_leg"]["price_paise"], d1["bid_leg"]["fee_paise"]), (BSE, 12340, 1358))
        # BSE ask against NSE bid: limited to the 56 shares displayed on the NSE bid
        shares = min(100, bp["ask_qty"], np_["bid_qty"])
        gross = shares * np_["bid_paise"] - shares * bp["ask_paise"]
        fee = ceil_fee(shares * bp["ask_paise"], 12) + ceil_fee(shares * np_["bid_paise"], 11)
        self.assertEqual((shares, gross, fee), (56, -1400, 832 + 761))
        self.assertEqual((d2["matched_shares"], d2["gross_paise"], d2["fee_paise"], d2["estimated_net_paise"]), (56, -1400, 1593, -2993))
        self.assertIn("displayed_size_limited", d2["feasibility_flags"])
        self.assertNotIn("displayed_size_limited", d1["feasibility_flags"])

    def test_every_direction_recomputes_from_the_scenario(self):
        sc = self.scenario()
        book = {e["event_id"]: e["payload"] for l in (NSE, BSE) for e in quotes(sc, l, "zerodha")}
        res = self.ok("discrepancy", {"symbol": "FIXCO", "from": T0, "to": T90, "target_shares": 40})["result"]
        self.assertEqual(res["status"], "complete")
        self.assertEqual(res["statistics"]["input_rows"], 180)                  # 90 + 90 after the duplicate is dropped
        self.assertEqual(res["duplicate_event_ids_dropped"], ["evt_indiademov1_000011"])
        self.assertEqual(len(res["observations"]), res["statistics"]["aligned_pairs"])
        self.assertEqual(len(res["observations"]), 179)
        positive_net = 0
        for o in res["observations"]:
            for d in o["directions"]:
                a, b = book[d["ask_leg"]["quote_event_id"]], book[d["bid_leg"]["quote_event_id"]]
                shares = min(40, a["ask_qty"], b["bid_qty"])
                gross = shares * (b["bid_paise"] - a["ask_paise"])
                fee = ceil_fee(shares * a["ask_paise"], 12) + ceil_fee(shares * b["bid_paise"], 11)
                self.assertEqual((d["matched_shares"], d["gross_paise"], d["fee_paise"], d["estimated_net_paise"]), (shares, gross, fee, gross - fee))
                positive_net += gross - fee > 0
        self.assertEqual(res["statistics"]["positive_net_directions"], positive_net)

    def test_null_side_row_is_dropped_with_native_diagnostic_and_partial_status(self):
        sc = self.scenario()
        victim = quotes(sc, BSE, "zerodha")[2]["event_id"]
        base = {"symbol": "FIXCO", "from": T0, "to": "2026-11-27T03:45:06Z"}
        clean = self.ok("discrepancy", base)["result"]
        self.assertEqual((clean["status"], clean["injected_faults"]), ("complete", []))
        res = self.ok("discrepancy", dict(base, faults=[{"kind": "null_side", "event_id": victim, "null_side": "ask"}]))["result"]
        self.assertEqual(res["injected_faults"], [{"kind": "null_side", "event_id": victim, "null_side": "ask"}])
        self.assertEqual(res["status"], "partial")
        hit = [d for d in res["diagnostics"] if d["quote_event_id"] == victim]
        self.assertEqual([(d["code"], d["venue"]) for d in hit], [("unsupported_capability", "BSE")])
        self.assertEqual(res["statistics"]["diagnostics_by_code"]["unsupported_capability"], 1)
        self.assertEqual(res["statistics"]["venue_coverage"]["BSE"]["accepted_quotes"], clean["statistics"]["venue_coverage"]["BSE"]["accepted_quotes"] - 1)
        used = {d[leg]["quote_event_id"] for o in res["observations"] for d in o["directions"] for leg in ("ask_leg", "bid_leg")}
        self.assertNotIn(victim, used)                                          # no observation was built from the half-quote
        self.assertLess(len(res["observations"]), len(clean["observations"]))

    def test_delayed_dhan_bse_source_is_rejected_as_stale(self):
        sc = self.scenario()
        delayed = [e["event_id"] for e in quotes(sc, BSE, "dhan") if e["payload"].get("scenario_fault") == "delayed"]
        self.assertEqual(len(delayed), 50)
        res = self.ok("discrepancy", {"symbol": "FIXCO", "from": "2026-11-27T03:45:40Z", "to": T90, "bse_source": "dhan"})["result"]
        self.assertEqual(res["sources"], {"NSE": "zerodha", "BSE": "dhan"})
        self.assertEqual(res["fees"]["schedules"], ["fee-zerodha-nse-delivery", "fee-dhan-bse-delivery"])
        stale = [d["quote_event_id"] for d in res["diagnostics"] if d["code"] == "stale_input"]
        self.assertEqual(stale, delayed)                                        # every delayed BSE row, 45 s behind, is rejected
        self.assertEqual((res["status"], res["observations"], res["unmatched"]), ("partial", [], ["INE000F01003"]))
        self.assertEqual(res["statistics"]["venue_coverage"]["BSE"], {"rows": 50, "accepted_quotes": 0, "max_observed_age_ms": 45230})
        # over the whole stream no delayed row is ever accepted either (native code is out_of_order or stale_input)
        full = self.ok("discrepancy", {"symbol": "FIXCO", "from": T0, "to": T90, "bse_source": "dhan"})["result"]
        rejected = {d["quote_event_id"]: d["code"] for d in full["diagnostics"] if d["venue"] == "BSE"}
        self.assertEqual(set(rejected), set(delayed))
        self.assertEqual(set(rejected.values()), {"out_of_order", "stale_input"})
        self.assertEqual(full["statistics"]["venue_coverage"]["BSE"]["accepted_quotes"], 40)
        used = {d[leg]["quote_event_id"] for o in full["observations"] for d in o["directions"] for leg in ("ask_leg", "bid_leg")}
        self.assertFalse(used & set(delayed))
        # the same window with the undelayed zerodha BSE source aligns normally
        good = self.ok("discrepancy", {"symbol": "FIXCO", "from": "2026-11-27T03:45:40Z", "to": T90})["result"]
        self.assertEqual((good["status"], good["statistics"]["diagnostics_by_code"]), ("complete", {"awaiting_counterpart": 1}))

    def test_never_an_order_instruction(self):
        r = self.ok("discrepancy", {"symbol": "FIXCO", "from": T0, "to": T90})
        for kind, v in walk(r["result"]):
            if kind == "key":
                self.assertFalse(any(w in v.lower() for w in FORBIDDEN_KEYS), v)
            elif isinstance(v, str):
                self.assertNotIn(v, FORBIDDEN_VALUES)
        self.assertGreater(r["result"]["statistics"]["positive_net_directions"], 0)   # even with positive observations present
        self.assertIs(r["result"]["executable"], False)

    def test_projection_is_idempotent(self):
        a, b = self.ok("project"), self.ok("project")
        self.assertEqual(a["input_files"], b["input_files"])
        self.assertEqual(len(a["input_files"]), 16)                             # 2 securities x 2 venues x 4 sources
        self.assertEqual(a["native_listing_to_listing_id"]["BSE/FIXCO"], BSE)
        self.assertEqual(a["scenario_manifest_hash"], self.scenario().manifest_hash)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_errors_surface(self):
        e = self.err("discrepancy", {"symbol": "FIXCO", "from": "2026-11-27T03:50:00Z", "to": "2026-11-27T03:51:00Z"}, "UNAVAILABLE")   # no quotes: empty feed
        self.assertEqual((e["native"]["native_code"], e["native"]["rc"], e["native"]["status"]), ("source_unavailable", 1, "failed"))

    def test_invalid_requests(self):
        ok = {"symbol": "FIXCO", "from": T0, "to": T90}
        self.err("discrepancy", {"symbol": "FIXCO", "from": T0}, "INVALID_INPUT")
        self.err("discrepancy", dict(ok, **{"from": T90, "to": T0}), "INVALID_INPUT")
        self.err("discrepancy", dict(ok, target_shares=0), "INVALID_INPUT")
        self.err("discrepancy", dict(ok, max_age_ms=60001), "INVALID_INPUT")
        self.err("discrepancy", dict(ok, max_skew_ms="100"), "INVALID_INPUT")
        self.err("discrepancy", dict(ok, side="BUY"), "INVALID_INPUT")
        self.err("discrepancy", dict(ok, symbol="DEMOSTEEL"), "NOT_FOUND")          # listed on NSE only
        self.err("discrepancy", dict(ok, bse_source="nobroker"), "NOT_FOUND")
        self.err("discrepancy", dict(ok, faults=[{"kind": "null_side", "event_id": "evt_nope", "null_side": "ask"}]), "NOT_FOUND")
        self.err("discrepancy", dict(ok, faults=[{"kind": "reprice", "event_id": "x", "null_side": "ask"}]), "INVALID_INPUT")

    def test_non_fixture_mode_refused_and_no_order_ops(self):
        self.err("discrepancy", {"symbol": "FIXCO", "from": T0, "to": T90}, "DENIED", env={"TRADING_MODE": "live"})
        for op in ("place", "execute", "arbitrage", "route", "serve"):
            self.err(op, {}, "UNSUPPORTED")

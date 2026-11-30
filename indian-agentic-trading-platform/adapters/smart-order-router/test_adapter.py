import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "smart-order-router"
NSE, BSE = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO"
SEC = {"isin": "INE000F01003", "symbol": "FIXCO"}
AS_OF = "2026-11-27T03:45:12.500Z"
MAX_AGE_MS = 5000


def _ms(a: str, b: str) -> int:
    d = lib.parse_utc(a) - lib.parse_utc(b)
    return d.days * 86400000 + d.seconds * 1000 + d.microseconds // 1000


def snapshot(sc, listing_id: str, as_of: str, brokers=None) -> dict:
    """MarketSnapshot/v1 from the scenario quote stream: latest quote per broker source received by as_of."""
    latest = {}
    for e in sc.jsonl("quotes.jsonl"):
        if e["event_type"] != "quote.observed" or e["payload"]["listing_id"] != listing_id or e["received_at"] > as_of:
            continue
        b = e["source"]["broker"]
        if brokers is not None and b not in brokers:
            continue
        if b not in latest or e["received_at"] >= latest[b]["received_at"]:
            latest[b] = e
    quotes = []
    for b in sorted(latest):
        e, p = latest[b], latest[b]["payload"]
        age = _ms(as_of, e["occurred_at"])
        quotes.append({"source": {"component": "market-data-aggregator", "broker": b, "native_schema": None},
                       "bid_paise": p["bid_paise"], "ask_paise": p["ask_paise"], "bid_qty": p["bid_qty"], "ask_qty": p["ask_qty"],
                       "last_paise": p["last_paise"], "source_time": e["occurred_at"], "received_at": e["received_at"],
                       "exchange_sequence": None, "age_ms": age, "quality": "fresh" if age <= MAX_AGE_MS else "stale"})
    return {"schema_version": "platform.market_snapshot/v1", "snapshot_id": "snap_%s" % listing_id.split(":")[1].lower(), "mode": "fixture",
            "listing_id": listing_id, "as_of": as_of, "quotes": quotes, "data_rights": "synthetic", "source_checksum": None}


def funds(sc, refs, override=None) -> list:
    accts = {a["account_ref"]: a for a in sc.json("accounts.json")["accounts"]}
    return [{"account_ref": r, "broker": accts[r]["broker"], "available_paise": (override or {}).get(r, accts[r]["opening_cash_paise"])} for r in refs]


def request(sc, refs=("acct_zerodha_main", "acct_upstox_main"), side="BUY", qty=10, limit=12400, as_of=AS_OF, listings=(NSE, BSE), fund_override=None):
    return {"as_of": as_of, "order": {"account_refs": list(refs), "side": side, "quantity": qty, "limit_paise": limit, "security": SEC},
            "snapshots": [snapshot(sc, l, as_of) for l in listings], "funds": funds(sc, refs, fund_override)}


def half_up(n: int, d: int) -> int:
    return (2 * n + d) // (2 * d)


def router_fee(policy: dict, broker: str, exchange: str, side: str, price: int, qty: int) -> int:
    """The router's own fee model applied to the policy.json rates (every component half-up to the paise;
    GST on brokerage + exchange_txn + sebi). Worked out here independently of the adapter."""
    s = next(x for x in policy["fees"]["schedules"] if (x["broker"], x["exchange"]) == (broker, exchange))
    c = {x["name"]: x for x in s["components"]}
    notional = price * qty
    brokerage = min(half_up(notional * c["brokerage"]["rate_ppm"], 10**6), c["brokerage"]["cap_paise"]) if c["brokerage"]["rate_ppm"] else 0
    stt = half_up(notional * c["stt"]["rate_ppm"], 10**6)
    exch = half_up(notional * c["exchange_txn"]["rate_ppm"], 10**6)
    sebi = half_up(notional * c["sebi_fee"]["rate_ppm"], 10**6)
    stamp = half_up(notional * c["stamp_duty"]["rate_ppm"], 10**6) if side == "BUY" else 0
    gst = half_up((brokerage + exch + sebi) * c["gst"]["rate_ppm"], 10**6)
    dp = c["dp_charges"]["flat_paise"] if side == "SELL" else 0
    return brokerage + stt + exch + sebi + stamp + gst + dp


class ContractTest(AdapterTestCase):
    component = C

    def test_contract_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.smart-order-router/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["schema_version"], h["native"]["fees_count"], h["native"]["live_execution_enabled"]),
                         ("ok", "sor.v1", 8, False))
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], [])
        self.assertEqual(caps["native_paths_used"], ["GET /healthz", "POST /v1/route"])

    def test_route_result_shape_and_units(self):
        sc = self.scenario()
        r = self.ok("route", request(sc))
        self.assertEqual(sorted(r), ["as_of", "decision_only", "native", "no_route_code", "ranked", "rationale", "selected", "status"])
        self.assertEqual(r["status"], "ROUTED")
        self.assertEqual(sorted(r["selected"]), ["account_ref", "broker", "exchange", "listing_id"])
        self.assertEqual(len(r["ranked"]), 4)                      # 2 accounts x 2 venues
        for row in r["ranked"]:
            self.assertEqual(sorted(row), ["account_ref", "broker", "eligible", "exchange", "listing_id", "rank", "reasons", "score_evidence"])
            self.assertIn(row["listing_id"], (NSE, BSE))
            self.assertEqual(row["listing_id"].split(":")[1], row["exchange"])
        ev = r["ranked"][0]["score_evidence"]
        for k in ("total_score", "reference_price_paise", "estimated_fees_paise", "estimated_all_in_paise", "quote_age_ms", "required_margin_paise"):
            self.assertIsInstance(ev[k], int, k)
        self.assertEqual(sum(ev["weights_bps"].values()), 10000)
        self.assertIn("not measured", ev["broker_health"]["basis"])   # fixture health is never presented as measured
        self.assertEqual(r["native"]["decision"]["schema_version"], "sor.v1")
        self.assertEqual(r["native"]["request"]["evaluation_time_utc"], AS_OF)
        self.assertEqual(r["native"]["decision"]["decided_at_utc"], AS_OF.replace(".500Z", ".5Z"))

    def test_projection_maps_all_eight_fee_schedules(self):
        p = self.ok("project")
        want = sorted(s["schedule_id"] for s in self.scenario().json("policy.json")["fees"]["schedules"])
        self.assertEqual(p["fee_schedule_ids"], want)
        self.assertEqual(len(want), 8)
        self.assertEqual(p["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(len(p["fee_differences"]), 16)             # STT rounding + GST base, per schedule
        self.assertEqual(self.ok("project")["input_files"], p["input_files"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_fresh_quotes_on_both_venues_rank_and_select_with_reasons(self):
        sc = self.scenario()
        policy = sc.json("policy.json")
        req = request(sc)
        r = self.ok("route", req)
        self.assertEqual(r["status"], "ROUTED")
        self.assertTrue(all(row["eligible"] for row in r["ranked"]))
        self.assertEqual([row["rank"] for row in r["ranked"]], [1, 2, 3, 4])
        totals = [row["score_evidence"]["total_score"] for row in r["ranked"]]
        self.assertEqual(totals, sorted(totals, reverse=True))
        top = r["ranked"][0]
        self.assertEqual(r["selected"], {k: top[k] for k in ("broker", "exchange", "listing_id", "account_ref")})
        # every candidate's reference price is that broker's own ask on that venue, and its fee is the
        # router model applied to the policy.json rates at min(ask, limit)
        snaps = {s["listing_id"]: s for s in req["snapshots"]}
        all_in = {}
        for row in r["ranked"]:
            q = next(x for x in snaps[row["listing_id"]]["quotes"] if x["source"]["broker"] == row["broker"])
            ev = row["score_evidence"]
            self.assertEqual(ev["reference_price_paise"], q["ask_paise"])
            self.assertEqual(ev["quote_age_ms"], _ms(AS_OF, q["source_time"]))
            price = min(q["ask_paise"], 12400)
            fee = router_fee(policy, row["broker"], row["exchange"], "BUY", price, 10)
            self.assertEqual(ev["estimated_fees_paise"], fee, row)
            self.assertEqual(ev["estimated_all_in_paise"], price * 10 + fee)
            self.assertEqual(ev["fee_schedule_id"], "fee-%s-%s-delivery" % (row["broker"], row["exchange"].lower()))
            all_in[(row["account_ref"], row["exchange"])] = price * 10 + fee
        cheapest = min(all_in, key=all_in.get)
        best = next(row for row in r["ranked"] if (row["account_ref"], row["exchange"]) == cheapest)
        self.assertEqual(best["score_evidence"]["cost_score"], 100000)
        self.assertTrue(r["rationale"][0].startswith("Selected %s (%s) on %s for BUY 10 FIXCO" % (top["broker"], top["account_ref"], top["exchange"])))

    def test_stale_snapshot_makes_that_venue_ineligible_with_native_reason(self):
        sc = self.scenario()
        req = request(sc)
        bse = next(s for s in req["snapshots"] if s["listing_id"] == BSE)
        for q in bse["quotes"]:                                    # the BSE snapshot is 7 s old
            q["source_time"] = "2026-11-27T03:45:05.500Z"
            q["age_ms"], q["quality"] = 7000, "stale"
        r = self.ok("route", req)
        self.assertEqual((r["status"], r["selected"]["exchange"]), ("ROUTED", "NSE"))
        bse_rows = [row for row in r["ranked"] if row["exchange"] == BSE.split(":")[1]]
        self.assertEqual(len(bse_rows), 2)
        for row in bse_rows:
            self.assertFalse(row["eligible"])
            self.assertEqual([(x["code"], x["origin"]) for x in row["reasons"]], [("ERR_STALE_QUOTE", "native")])
            self.assertIn("age 7000ms exceeds max_quote_age_ms 5000ms", row["reasons"][0]["message"])
            self.assertIsNone(row["score_evidence"])

    def test_scenario_delayed_dhan_bse_quote_is_stale(self):      # faults.json delayed_quote
        sc = self.scenario()
        as_of = "2026-11-27T03:45:56Z"
        req = request(sc, refs=("acct_dhan_main",), as_of=as_of)
        dhan_bse = next(q for s in req["snapshots"] if s["listing_id"] == BSE for q in s["quotes"] if q["source"]["broker"] == "dhan")
        self.assertEqual(dhan_bse["age_ms"], 45000)                # faults.json: source time 45 s behind
        r = self.ok("route", req)
        by_ex = {row["exchange"]: row for row in r["ranked"]}
        self.assertEqual([x["code"] for x in by_ex["BSE"]["reasons"]], ["ERR_STALE_QUOTE"])
        self.assertTrue(by_ex["NSE"]["eligible"])
        self.assertEqual(r["selected"], {"broker": "dhan", "exchange": "NSE", "listing_id": NSE, "account_ref": "acct_dhan_main"})

    def test_account_with_insufficient_funds_is_ineligible(self):
        sc = self.scenario()
        r = self.ok("route", request(sc, fund_override={"acct_upstox_main": 100000}))    # Rs 1,000 against ~Rs 1,235
        self.assertEqual(r["selected"]["account_ref"], "acct_zerodha_main")
        up = [row for row in r["ranked"] if row["account_ref"] == "acct_upstox_main"]
        self.assertEqual(len(up), 2)
        for row in up:
            self.assertFalse(row["eligible"])
            self.assertEqual([x["code"] for x in row["reasons"]], ["ERR_INSUFFICIENT_MARGIN"])
        # unknown funds stay unknown: no funds row -> native ERR_UNKNOWN_VALUE, never treated as zero or as enough
        req = request(sc)
        req["funds"] = [f for f in req["funds"] if f["account_ref"] != "acct_upstox_main"]
        r2 = self.ok("route", req)
        for row in r2["ranked"]:
            if row["account_ref"] == "acct_upstox_main":
                self.assertEqual([x["code"] for x in row["reasons"]], ["ERR_UNKNOWN_VALUE"])

    def test_bse_lot_of_five_is_respected(self):
        sc = self.scenario()
        seven = self.ok("route", request(sc, qty=7))
        self.assertEqual(seven["selected"]["exchange"], "NSE")
        self.assertEqual(seven["native"]["request"]["instrument"]["allowed_venues"], ["NSE"])
        bse = [row for row in seven["ranked"] if row["exchange"] == "BSE"]
        self.assertEqual(len(bse), 2)
        for row in bse:
            self.assertFalse(row["eligible"])
            self.assertEqual([(x["code"], x["origin"]) for x in row["reasons"]], [("LOT_SIZE_INVALID", "adapter")])
        ten = self.ok("route", request(sc, qty=10))
        self.assertEqual(ten["native"]["request"]["instrument"], {"symbol": "FIXCO", "isin": "INE000F01003", "segment": "EQ_CASH",
                                                                  "allowed_venues": ["BSE", "NSE"], "lot_size": 5, "tick_size_paise": 10})
        self.assertTrue(all(row["eligible"] for row in ten["ranked"] if row["exchange"] == "BSE"))
        # limit 12405 is on the NSE tick (5) but not the BSE tick (10)
        tick = self.ok("route", request(sc, qty=10, limit=12405))
        self.assertEqual({x["code"] for row in tick["ranked"] if row["exchange"] == "BSE" for x in row["reasons"]}, {"PRICE_TICK_INVALID"})
        self.assertEqual(tick["selected"]["exchange"], "NSE")

    def test_no_eligible_candidate_is_no_route_not_an_error(self):
        sc = self.scenario()
        r = self.ok("route", request(sc, fund_override={"acct_zerodha_main": 5, "acct_upstox_main": 5}))
        self.assertEqual((r["status"], r["selected"], r["no_route_code"]), ("NO_ROUTE", None, "ERR_INSUFFICIENT_MARGIN"))
        self.assertEqual(len(r["ranked"]), 4)
        self.assertFalse(any(row["eligible"] for row in r["ranked"]))
        self.assertTrue(r["rationale"][0].startswith("No eligible route available for BUY 10 FIXCO"))
        # quantity 3 on BSE only: no venue accepts it, the router is not called, still NO_ROUTE
        r2 = self.ok("route", request(sc, qty=3, listings=(BSE,)))
        self.assertEqual((r2["status"], r2["no_route_code"], r2["native"]["decision"]), ("NO_ROUTE", "ADAPTER_NO_VENUE", None))

    def test_same_request_gives_identical_result(self):
        sc = self.scenario()
        req = request(sc, side="SELL", qty=20, limit=12300)
        a = lib_call(self, req)
        b = lib_call(self, req)
        self.assertEqual(a["result"], b["result"])
        self.assertEqual(a["evidence"]["output_hash"], b["evidence"]["output_hash"])
        policy = sc.json("policy.json")
        snaps = {s["listing_id"]: s for s in req["snapshots"]}
        for row in a["result"]["ranked"]:                          # SELL: bid side, DP charge, no stamp duty
            q = next(x for x in snaps[row["listing_id"]]["quotes"] if x["source"]["broker"] == row["broker"])
            price = max(q["bid_paise"], 12300)
            self.assertEqual(row["score_evidence"]["estimated_fees_paise"], router_fee(policy, row["broker"], row["exchange"], "SELL", price, 20))
            self.assertEqual(row["score_evidence"]["fee_breakdown_paise"]["stamp_duty"], 0)


def lib_call(case, req):
    from adapter_testing import call
    res = call(C, "route", req)
    case.assertTrue(res["ok"], res.get("error"))
    return res


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_execute_is_unreachable_and_journal_holds_only_decisions(self):
        sc = self.scenario()
        self.ok("route", request(sc))
        desc = json.loads((pathlib.Path(__file__).parent / "adapter.json").read_text())
        self.assertNotIn("execute", desc["ops"])
        self.assertTrue(any("/v1/execute" in p for p in desc["disabled_native_paths"]))
        for op in ("execute", "v1/execute", "dispatch", "demo"):
            self.err(op, request(sc), "UNSUPPORTED")
        source = (pathlib.Path(__file__).parent / "adapter.py").read_text()
        self.assertEqual(source.count('"/v1/'), 1)                 # ROUTE_PATH is the only native POST path in the adapter
        self.assertIn('ROUTE_PATH = "/v1/route"', source)
        journals = sorted((lib.run_dir(C) / "calls").glob("*/journal.jsonl"))
        self.assertTrue(journals)
        kinds = set()
        for j in journals:
            for line in j.read_text().splitlines():
                rec = json.loads(line)
                kinds.add(rec["kind"])
                self.assertNotIn("dispatch", rec)
        self.assertEqual(kinds, {"decision"})
        # no server is left behind
        import subprocess
        ps = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout
        self.assertFalse([ln for ln in ps.splitlines() if ln.startswith(str(lib.build_dir(C) / "bin" / "sor"))])

    def test_native_validation_error_is_surfaced(self):
        sc = self.scenario()
        req = request(sc, listings=(NSE,), limit=12400)
        req["as_of"] = "2026-11-27T03:45:12.500Z"
        req["order"]["side"] = "HOLD"
        self.err("route", req, "INVALID_INPUT")
        # a quote with no source time: the router itself rejects that candidate (native code preserved)
        req = request(sc, refs=("acct_zerodha_main",), listings=(NSE,))
        req["snapshots"][0]["quotes"] = [dict(q, source_time=None, age_ms=None, quality="unknown") for q in req["snapshots"][0]["quotes"]]
        r = self.ok("route", req)
        self.assertEqual((r["status"], r["no_route_code"]), ("NO_ROUTE", "ERR_NO_ELIGIBLE_ROUTE"))
        self.assertEqual([x["code"] for x in r["ranked"][0]["reasons"]], ["ERR_INVALID_INPUT"])
        self.assertIn("invalid exchange_time_utc", r["ranked"][0]["reasons"][0]["message"])
        # missing ask: unknown stays unknown
        req = request(sc, refs=("acct_zerodha_main",), listings=(NSE,))
        for q in req["snapshots"][0]["quotes"]:
            q["ask_paise"], q["quality"] = None, "missing_side"
        r = self.ok("route", req)
        self.assertEqual((r["status"], r["no_route_code"]), ("NO_ROUTE", "ERR_UNKNOWN_VALUE"))

    def test_invalid_requests_are_rejected(self):
        sc = self.scenario()
        self.err("route", {}, "INVALID_INPUT")
        bad = request(sc)
        bad["as_of"] = "2026-11-27 09:15"
        self.err("route", bad, "INVALID_INPUT")
        bad = request(sc)
        bad["order"]["quantity"] = 0
        self.err("route", bad, "INVALID_INPUT")
        bad = request(sc)
        bad["order"]["limit_paise"] = 124.5                         # float money is not canonical
        self.err("route", bad, "INVALID_INPUT")
        bad = request(sc)
        bad["order"]["account_refs"] = ["acct_nobody"]
        bad["funds"] = []
        self.err("route", bad, "CONTRACT_MISMATCH")
        bad = request(sc)
        bad["snapshots"][0]["listing_id"] = "fixture:NSE:CASH:EQ:DEMOBANK"   # not the ordered security
        self.err("route", bad, "INVALID_INPUT")
        bad = request(sc)
        bad["funds"][0]["broker"] = "dhan"                          # broker does not match the account
        self.err("route", bad, "INVALID_INPUT")
        bad = request(sc)
        bad["snapshots"] = []
        self.err("route", bad, "INVALID_INPUT")

    def test_non_fixture_mode_is_refused(self):
        self.err("route", request(self.scenario()), "DENIED", env={"TRADING_MODE": "live"})
        self.err("route", request(self.scenario()), "DENIED", env={"TRADING_MODE": "sandbox"})

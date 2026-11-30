import hashlib
import pathlib
import sys
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "multi-broker-trading-gateway"
NSE = "fixture:NSE:CASH:EQ:FIXCO"
BSE = "fixture:BSE:CASH:A:FIXCO"
RUN = uuid.uuid4().hex[:8]
T0 = "2026-11-27T03:46:00Z"


def native_order_id(client_id, account="demo", mode="fixture"):
    """The gateway's documented derivation: hex of the first 12 bytes of sha256(mode NUL account NUL client_id)."""
    return hashlib.sha256(("%s\x00%s\x00%s" % (mode, account, client_id)).encode()).hexdigest()[:24]


class Base(AdapterTestCase):
    component = C
    n = 0

    # integration_test.py loads this file without registering the module, so module-level fixtures never run.
    @classmethod
    def setUpClass(cls):
        assert call(C, "reset")["ok"]
        res = call(C, "start")
        assert res["ok"], res

    @classmethod
    def tearDownClass(cls):
        call(C, "stop")

    def client(self):
        Base.n += 1
        return "c-%s-%d" % (RUN, Base.n)

    def dispatch(self, quantity=50, limit_paise=12300, listing=NSE, broker="zerodha", side="BUY"):
        req = {"client_id": self.client(), "listing_id": listing, "broker": broker, "side": side, "quantity": quantity, "limit_paise": limit_paise}
        return req, self.ok("dispatch", req)

    def report(self, d, state, filled, as_of):
        return self.ok("report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": state,
                                  "filled_quantity": filled, "as_of": as_of})


class ContractTest(Base):
    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.trading-gateway/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["provider_requests"], h["native"]["instrument_count"]), ("ok", "fixture", 0, 2))
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], ["dispatch", "report", "cancel"])
        self.assertEqual((caps["brokers"], caps["listings"], caps["native_account"]), (["dhan", "groww", "upstox", "zerodha"], [BSE, NSE], "demo"))
        self.assertEqual({c["place_modify_cancel"] for c in caps["native"]}, {"simulated"})
        self.assertEqual(self.ok("selftest")["provider_requests"], 0)

    def test_dispatch_shape_and_synthetic_ack(self):
        before = self.ok("health")["native"]["event_cursor"]
        req, d = self.dispatch(quantity=50, limit_paise=12300)
        oid = native_order_id(req["client_id"])
        self.assertEqual({k: d[k] for k in ("order_id", "broker_order_id", "state", "native_state", "cursor")},
                         {"order_id": oid, "broker_order_id": "sim-" + oid, "state": "SUBMITTED", "native_state": "ACCEPTED", "cursor": before + 2})
        n = d["native"]
        self.assertEqual((n["source"], n["mode"], n["effective_date"], n["order"]["filled_quantity"]), ("synthetic", "fixture", "2026-11-27", 0))
        self.assertEqual(n["order"]["intent"], {"version": 1, "client_id": req["client_id"], "account": "demo", "broker": "zerodha",
                                                "instrument": "NSE:CASH:FIXCO", "side": "BUY", "quantity": 50, "price_paise": 12300, "product": "DELIVERY"})
        got = self.ok("get_order", {"order_id": oid})["order"]
        self.assertEqual((got["listing_id"], got["state"], got["quantity"], got["limit_paise"], got["filled_quantity"], got["cursor"]),
                         (NSE, "SUBMITTED", 50, 12300, 0, before + 2))

    def test_projection_maps_both_execution_listings(self):
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first, again)
        self.assertEqual({k: (v["native_instrument"], v["lot_units"], v["tick_paise"]) for k, v in first["listing_to_native"].items()},
                         {NSE: ("NSE:CASH:FIXCO", 1, 5), BSE: ("BSE:CASH:FIXCO", 5, 10)})
        for l in self.scenario().listings():
            if l["listing_id"] in first["listing_to_native"]:
                m = first["listing_to_native"][l["listing_id"]]
                self.assertEqual((m["lot_units"], m["tick_paise"]), (l["lot_size"], l["tick_paise"]))
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)


class ScenarioTest(Base):
    def test_dispatch_is_idempotent_on_client_id_and_conflicts_on_changed_terms(self):
        req, first = self.dispatch()
        cursor = self.ok("health")["native"]["event_cursor"]
        again = self.ok("dispatch", req)
        self.assertEqual(again, first)
        self.assertEqual(self.ok("health")["native"]["event_cursor"], cursor)                    # no second dispatch was journaled
        err = self.err("dispatch", dict(req, quantity=51), "CONFLICT")
        self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("CONFLICT", 409))
        self.err("dispatch", dict(req, limit_paise=12305), "CONFLICT")
        self.assertEqual(self.ok("get_order", {"order_id": first["order_id"]})["order"]["quantity"], 50)
        self.assertEqual(self.ok("health")["native"]["event_cursor"], cursor)

    def test_reports_accepted_stale_duplicate_and_terminal(self):
        _, d = self.dispatch(quantity=50)
        r1 = self.report(d, "PARTIALLY_FILLED", 30, T0)
        self.assertEqual((r1["accepted"], r1["cursor"], r1["state"], r1["native_state"], r1["filled_quantity"]),
                         (True, d["cursor"] + 1, "PARTIALLY_FILLED", "PARTIAL", 30))
        self.assertEqual(r1["native"]["previous_cursor"], d["cursor"])
        call_env = call(C, "report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": "PARTIALLY_FILLED",
                                      "filled_quantity": 30, "as_of": T0})
        self.assertEqual(call_env["evidence"]["clock_translation"]["scenario_anchor"], T0)      # as_of was translated, and says so
        dup = call_env["result"]
        self.assertEqual((dup["accepted"], dup["cursor"], dup["filled_quantity"]), (False, r1["cursor"], 30))
        self.assertIn("without a new event", dup["ignored_reason"])
        stale = self.report(d, "PARTIALLY_FILLED", 40, "2026-11-27T03:45:59Z")                 # one second before the accepted report
        self.assertEqual((stale["accepted"], stale["cursor"], stale["filled_quantity"]), (False, r1["cursor"], 30))
        regress = self.report(d, "PARTIALLY_FILLED", 10, "2026-11-27T03:46:02Z")
        self.assertEqual((regress["accepted"], regress["filled_quantity"]), (False, 30))
        r2 = self.report(d, "FILLED", 50, "2026-11-27T03:46:03Z")
        self.assertEqual((r2["accepted"], r2["cursor"], r2["state"], r2["filled_quantity"]), (True, r1["cursor"] + 1, "FILLED", 50))
        # the wall-clock distance between the two accepted reports equals the scenario distance (3 s)
        w1, w2 = lib.parse_utc(r1["native"]["sent_observed_at"]), lib.parse_utc(r2["native"]["sent_observed_at"])
        self.assertEqual((w2 - w1).total_seconds(), 3.0)
        after = self.report(d, "PARTIALLY_FILLED", 45, "2026-11-27T03:46:04Z")                 # terminal order absorbs everything
        self.assertEqual((after["accepted"], after["state"], after["filled_quantity"]), (False, "FILLED", 50))
        states = [(e["native_state"], e["filled_quantity"]) for e in self.ok("events", {"after": d["cursor"] - 2})["events"] if e["order_id"] == d["order_id"]]
        self.assertEqual(states, [("UNKNOWN", None), ("ACCEPTED", 0), ("PARTIAL", 30), ("FILLED", 50)])

    def test_cursor_is_dense_and_resumable_across_restart(self):
        start = self.ok("health")["native"]["event_cursor"]
        _, d1 = self.dispatch(quantity=10)
        self.report(d1, "PARTIALLY_FILLED", 4, T0)
        _, d2 = self.dispatch(quantity=5, listing=BSE, limit_paise=12350, broker="upstox", side="SELL")
        first = self.ok("events", {"after": start})
        self.assertEqual([e["cursor"] for e in first["events"]], list(range(start + 1, start + 6)))
        self.assertEqual((first["next"], first["end"]), (start + 5, True))
        self.assertEqual([(e["source"], e["action"], e["native_state"]) for e in first["events"]],
                         [("intent_journal", "place", "UNKNOWN"), ("synthetic", "place", "ACCEPTED"), ("synthetic", "place", "PARTIAL"),
                          ("intent_journal", "place", "UNKNOWN"), ("synthetic", "place", "ACCEPTED")])
        self.assertEqual((first["events"][4]["listing_id"], first["events"][4]["broker"], first["events"][4]["side"]), (BSE, "upstox", "SELL"))
        page = self.ok("events", {"after": start, "limit": 2})
        self.assertEqual((len(page["events"]), page["next"], page["end"]), (2, start + 2, False))
        self.assertTrue(self.ok("stop")["stopped"])
        self.err("events", {"after": start}, "UNAVAILABLE")
        self.assertTrue(self.ok("start")["running"])
        replayed = self.ok("events", {"after": start})
        self.assertEqual(replayed, first)                                                        # same events, same cursors after replay
        resumed = self.ok("events", {"after": page["next"]})
        self.assertEqual([e["cursor"] for e in resumed["events"]], [start + 3, start + 4, start + 5])
        r = self.report(d1, "FILLED", 10, "2026-11-27T03:46:05Z")                               # the clock anchor survived the restart too
        self.assertEqual((r["accepted"], r["cursor"]), (True, start + 6))
        tail = self.ok("events", {"after": start + 5})
        self.assertEqual(([(e["cursor"], e["native_state"], e["filled_quantity"]) for e in tail["events"]], tail["next"], tail["end"]),
                         ([(start + 6, "FILLED", 10)], start + 6, True))
        self.assertEqual(self.ok("dispatch", {"client_id": d2["native"]["command"]["client_id"], "listing_id": BSE, "broker": "upstox", "side": "SELL",
                                              "quantity": 5, "limit_paise": 12350}), d2)       # idempotency keys are replayed from the journal

    def test_cancel(self):
        _, d = self.dispatch(quantity=50)
        self.report(d, "PARTIALLY_FILLED", 30, T0)
        cid = self.client()
        c = self.ok("cancel", {"client_id": cid, "order_id": d["order_id"]})
        self.assertEqual({k: c[k] for k in ("order_id", "state", "native_state", "filled_quantity", "cursor")},
                         {"order_id": d["order_id"], "state": "CANCELLED", "native_state": "CANCELLED", "filled_quantity": 30, "cursor": d["cursor"] + 3})
        self.assertEqual((c["native"]["command"]["action"], c["native"]["source"]), ("cancel", "synthetic"))
        self.assertEqual(self.ok("cancel", {"client_id": cid, "order_id": d["order_id"]}), c)   # idempotent on the cancel client_id
        self.assertEqual(self.err("cancel", {"client_id": self.client(), "order_id": d["order_id"]}, "CONFLICT")["native"]["native_code"], "CONFLICT")
        late = self.report(d, "FILLED", 50, "2026-11-27T03:46:09Z")
        self.assertEqual((late["accepted"], late["state"], late["filled_quantity"]), (False, "CANCELLED", 30))


class ErrorPathTest(Base):
    def test_native_rejections_keep_their_native_code(self):
        base = {"client_id": self.client(), "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12300}
        cursor = self.ok("health")["native"]["event_cursor"]
        acct = self.err("dispatch", dict(base, account="acct_zerodha_main"), "DENIED")
        self.assertEqual((acct["native"]["native_code"], acct["native"]["native_status"]), ("PERMISSION_DENIED", 403))
        self.assertEqual(self.err("dispatch", dict(base, quantity=1001), "DENIED")["native"]["native_code"], "PERMISSION_DENIED")
        unknown = self.err("dispatch", dict(base, listing_id="fixture:NSE:CASH:EQ:DEMOBANK"), "UNSUPPORTED")
        self.assertEqual((unknown["native"]["native_code"], unknown["native"]["native_status"]), ("UNSUPPORTED_CAPABILITY", 422))
        self.assertEqual(self.err("dispatch", dict(base, listing_id=BSE, quantity=7, limit_paise=12350), "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")
        self.assertEqual(self.err("dispatch", dict(base, listing_id=BSE, quantity=10, limit_paise=12355), "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")
        self.assertEqual(self.err("dispatch", dict(base, broker="fyers"), "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")
        self.assertEqual(self.ok("health")["native"]["event_cursor"], cursor)                    # none of them reached the journal
        self.err("get_order", {"order_id": native_order_id(base["client_id"])}, "NOT_FOUND")

    def test_report_errors(self):
        _, d = self.dispatch(quantity=50)
        missing = self.err("report", {"order_id": "0" * 24, "broker_order_id": "sim-" + "0" * 24, "state": "FILLED", "filled_quantity": 50, "as_of": T0}, "NOT_FOUND")
        self.assertEqual(missing["native"]["native_code"], "NOT_FOUND")
        wrong = self.err("report", {"order_id": d["order_id"], "broker_order_id": "sim-other", "state": "PARTIALLY_FILLED", "filled_quantity": 5, "as_of": T0}, "CONFLICT")
        self.assertEqual(wrong["native"]["native_code"], "CONFLICT")
        over = self.err("report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": "FILLED", "filled_quantity": 49, "as_of": T0}, "INVALID_INPUT")
        self.assertEqual(over["native"]["native_code"], "INVALID_INPUT")
        self.err("report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": "EXPIRED", "filled_quantity": 0, "as_of": T0}, "INVALID_INPUT")
        self.err("report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": "FILLED", "filled_quantity": 50, "as_of": "2026-11-27 03:46"}, "INVALID_INPUT")
        self.err("report", {"order_id": d["order_id"], "broker_order_id": d["broker_order_id"], "state": "FILLED", "filled_quantity": 50}, "INVALID_INPUT")
        got = self.ok("get_order", {"order_id": d["order_id"]})["order"]
        self.assertEqual((got["state"], got["filled_quantity"], got["cursor"]), ("SUBMITTED", 0, d["cursor"]))  # nothing was applied

    def test_invalid_requests_and_cursor_bounds(self):
        base = {"client_id": self.client(), "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12300}
        self.err("dispatch", dict(base, client_id="x" * 41), "INVALID_INPUT")
        self.err("dispatch", dict(base, client_id="has.dot"), "INVALID_INPUT")
        self.err("dispatch", dict(base, listing_id="NSE:CASH:FIXCO"), "INVALID_INPUT")
        self.err("dispatch", dict(base, side="SHORT"), "INVALID_INPUT")
        self.err("dispatch", dict(base, quantity=10.5), "INVALID_INPUT")
        head = self.ok("health")["native"]["event_cursor"]
        beyond = self.err("events", {"after": head + 1000}, "INVALID_INPUT")
        self.assertEqual(beyond["native"]["native_code"], "INVALID_INPUT")
        self.err("events", {"after": -1}, "INVALID_INPUT")
        self.err("cancel", {"client_id": self.client(), "order_id": "f" * 24}, "NOT_FOUND")

    def test_disabled_native_paths_and_modes_are_unreachable(self):
        for op in ("modify", "reconcile", "stream", "demo", "profile"):
            self.err(op, {}, "UNSUPPORTED")
        for m in ("sandbox", "live_read_only", "live"):
            self.err("dispatch", {"client_id": "x"}, "DENIED", env={"TRADING_MODE": m})
            self.err("start", {}, "DENIED", env={"TRADING_MODE": m, "BROKER_ACCESS_CONFIRMED": "yes", "UPSTOX_SANDBOX_TOKEN": "t"})
        h = self.ok("health")["native"]
        self.assertEqual((h["mode"], h["provider_requests"]), ("fixture", 0))                    # still the offline daemon, no outbound call

    def test_ops_fail_unavailable_when_the_daemon_is_down(self):
        self.assertTrue(self.ok("stop")["stopped"])
        try:
            self.err("dispatch", {"client_id": self.client(), "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12300}, "UNAVAILABLE")
            self.err("health", {}, "UNAVAILABLE")
        finally:
            self.assertTrue(self.ok("start")["running"])

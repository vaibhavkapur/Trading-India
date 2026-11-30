import hashlib
import pathlib
import sys
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "order-management-system"
NSE = "fixture:NSE:CASH:EQ:FIXCO"
BSE = "fixture:BSE:CASH:A:FIXCO"
RUN = uuid.uuid4().hex[:8]
WORKER = "oms.internal_fixture_worker_ack"
EXTERNAL = "coordinator.execution_evidence"


def thin_window_asks():
    """Ask prices of the scenario's thin-ask window (zerodha NSE FIXCO, seconds 60 and 61)."""
    rows = [e for e in lib.Scenario().jsonl("quotes.jsonl")
            if e["event_type"] == "quote.observed" and e["source"]["broker"] == "zerodha" and e["payload"]["listing_id"] == NSE
            and e["occurred_at"] in ("2026-11-27T03:46:00Z", "2026-11-27T03:46:01Z")]
    assert [r["payload"]["ask_qty"] for r in rows] == [30, 30], rows
    return [(r["occurred_at"], r["payload"]["ask_paise"]) for r in rows]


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

    def new_ids(self):
        Base.n += 1
        return "ord_%s_%d" % (RUN, Base.n), "req_%s_%d" % (RUN, Base.n)

    def place(self, quantity=50, limit_paise=12500, listing=NSE, broker="zerodha", side="BUY", **extra):
        oid, rid = self.new_ids()
        req = {"order_id": oid, "request_id": rid, "listing_id": listing, "broker": broker, "side": side,
               "quantity": quantity, "limit_paise": limit_paise, **extra}
        return req, self.ok("place", req)

    def evidence(self, oid, seq, state, cumulative, at="2026-11-27T03:46:00Z", fill=None, event_id=None):
        req = {"order_id": oid, "event_id": event_id or "ev_%s_%d" % (oid, seq), "sequence": seq, "observed_at": at,
               "state": state, "cumulative_quantity": cumulative}
        if fill:
            req["fill"] = {"fill_id": fill[0], "quantity": fill[1], "price_paise": fill[2]}
        return self.ok("evidence", req)


class ContractTest(Base):
    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.order-management/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["effective_date"]), ("ok", "fixture", self.scenario().manifest["market_date"]))
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], ["place", "cancel", "evidence"])
        self.assertEqual((caps["brokers"], caps["listings"], caps["max_quantity"]), (["upstox", "zerodha"], [BSE, NSE], 1000))
        st = self.ok("selftest")
        self.assertEqual((st["health"], st["verify_ok"], st["instrument_coverage"]), ("ok", True, 2))

    def test_place_returns_observed_state_and_labels_the_internal_worker_ack(self):
        req, res = self.place(quantity=20, limit_paise=12500)
        ev, order = res["event"], res["order"]
        self.assertValid("platform.order_event/v1", ev)
        ack_id = "ack-" + hashlib.sha256(req["request_id"].encode()).hexdigest()[:32]   # the OMS worker's own id scheme
        self.assertEqual({k: ev[k] for k in ("order_id", "mode", "state", "previous_state", "version", "expected_version",
                                              "cumulative_quantity", "remaining_quantity", "native_state", "reason")},
                         {"order_id": req["order_id"], "mode": "fixture", "state": "SUBMITTED", "previous_state": "QUEUED", "version": 2,
                          "expected_version": 1, "cumulative_quantity": 0, "remaining_quantity": 20, "native_state": "OPEN", "reason": None})
        self.assertEqual((ev["broker_evidence"]["kind"], ev["broker_evidence"]["id"]), (WORKER, ack_id))
        self.assertEqual(res["native"]["acknowledged_by"], WORKER)
        self.assertEqual((order["instrument"], order["broker"], order["product"], order["side"], order["quantity"], order["price_paise"]),
                         ("NSE:CASH:FIXCO", "zerodha", "DELIVERY", "BUY", 20, 12500))
        listing = [l for l in self.scenario().listings() if l["listing_id"] == NSE][0]
        self.assertEqual((order["tick_paise"], order["lot_units"]), (listing["tick_paise"], listing["lot_size"]))
        self.assertEqual(res["listing_id"], NSE)
        self.assertEqual(self.ok("outbox")["jobs"], [])

    def test_place_without_waiting_reports_queued_not_a_broker_ack(self):
        req, res = self.place(quantity=10, wait_ms=0)
        ev = res["event"]
        self.assertEqual((ev["state"], ev["native_state"], ev["previous_state"], ev["version"], ev["broker_evidence"]),
                         ("QUEUED", "PENDING", None, 1, None))
        self.assertEqual(res["native"], {"acknowledged_by": None, "pending_request_id": req["request_id"]})
        deadline = time.time() + 3
        while time.time() < deadline:
            got = self.ok("get_order", {"order_id": req["order_id"]})
            if got["event"]["state"] != "QUEUED":
                break
            time.sleep(0.1)
        self.assertEqual((got["event"]["state"], got["event"]["broker_evidence"]["kind"]), ("SUBMITTED", WORKER))
        self.assertEqual([e["status"] for e in got["native"]["journal"]], ["PENDING", "OPEN"])
        self.assertEqual(got["native"]["journal"][1]["broker_event"]["source"], "fixture_gateway")

    def test_projection_maps_both_execution_listings(self):
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first, again)
        self.assertEqual(first["listing_to_native"], {NSE: {"native_instrument": "NSE:CASH:FIXCO", "lot_units": 1, "tick_paise": 5},
                                                      BSE: {"native_instrument": "BSE:CASH:FIXCO", "lot_units": 5, "tick_paise": 10}})
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)


class ScenarioTest(Base):
    def test_replay_is_idempotent_and_changed_body_conflicts(self):
        req, first = self.place(quantity=20)
        again = self.ok("place", req)
        self.assertEqual(again["order"], first["order"])
        self.assertEqual(again["event"], first["event"])
        self.assertEqual(len(self.ok("get_order", {"order_id": req["order_id"]})["native"]["journal"]), 2)
        err = self.err("place", dict(req, quantity=21), "CONFLICT")
        self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("CONFLICT", 409))
        self.assertEqual(self.ok("get_order", {"order_id": req["order_id"]})["native"]["order"]["quantity"], 20)

    def test_partial_then_final_fill_from_the_thin_ask_window(self):
        (t1, p1), (t2, p2) = thin_window_asks()
        req, _ = self.place(quantity=50, limit_paise=12300)
        oid = req["order_id"]
        a = self.evidence(oid, 1, "PARTIALLY_FILLED", 30, at=t1, fill=("FILL-A", 30, p1))
        ev = a["event"]
        self.assertValid("platform.order_event/v1", ev)
        self.assertEqual((ev["state"], ev["previous_state"], ev["native_state"], ev["cumulative_quantity"], ev["remaining_quantity"], ev["version"]),
                         ("PARTIALLY_FILLED", "SUBMITTED", "PARTIAL", 30, 20, 3))
        self.assertEqual((ev["broker_evidence"]["kind"], ev["broker_evidence"]["id"], ev["occurred_at"]), (EXTERNAL, "ev_%s_1" % oid, t1))
        self.assertEqual((a["reconciliation_reason"], a["native"]["native_sequence"], a["native"]["duplicate"]), (None, 16, False))
        b = self.evidence(oid, 2, "FILLED", 50, at=t2, fill=("FILL-B", 20, p2))
        ev = b["event"]
        self.assertEqual((ev["state"], ev["previous_state"], ev["native_state"], ev["cumulative_quantity"], ev["remaining_quantity"], ev["version"]),
                         ("FILLED", "PARTIALLY_FILLED", "COMPLETE", 50, 0, 4))
        fills = [e["broker_event"]["fill"] for e in self.ok("get_order", {"order_id": oid})["native"]["journal"] if (e.get("broker_event") or {}).get("fill")]
        self.assertEqual(fills, [{"fill_id": "FILL-A", "quantity": 30, "price_paise": p1}, {"fill_id": "FILL-B", "quantity": 20, "price_paise": p2}])
        self.assertEqual(sum(f["quantity"] for f in fills), 50)

    def test_duplicate_evidence_is_not_double_counted(self):
        req, _ = self.place(quantity=50)
        oid = req["order_id"]
        first = self.evidence(oid, 1, "PARTIALLY_FILLED", 30, fill=("FILL-D", 30, 12270))
        same_event = self.evidence(oid, 1, "PARTIALLY_FILLED", 30, fill=("FILL-D", 30, 12270))
        self.assertEqual((same_event["native"]["duplicate"], same_event["event"]), (True, first["event"]))
        # the same execution arriving under a new event id and sequence is recognised by fill_id
        same_fill = self.evidence(oid, 2, "PARTIALLY_FILLED", 30, fill=("FILL-D", 30, 12270), event_id="ev_redelivery_%s" % oid)
        self.assertEqual((same_fill["native"]["duplicate"], same_fill["event"]["cumulative_quantity"], same_fill["event"]["version"]), (True, 30, 3))
        self.assertEqual(len(self.ok("get_order", {"order_id": oid})["native"]["journal"]), 3)
        # the same event id with a different body is a conflict, never a silent overwrite
        err = self.err("evidence", {"order_id": oid, "event_id": "ev_%s_1" % oid, "sequence": 1, "observed_at": "2026-11-27T03:46:00Z",
                                    "state": "PARTIALLY_FILLED", "cumulative_quantity": 31, "fill": {"fill_id": "FILL-D", "quantity": 31, "price_paise": 12270}}, "CONFLICT")
        self.assertEqual(err["native"]["native_code"], "CONFLICT")

    def test_out_of_order_and_contradictory_evidence(self):
        req, _ = self.place(quantity=50)
        oid = req["order_id"]
        self.evidence(oid, 3, "PARTIALLY_FILLED", 30, fill=("FILL-O1", 30, 12270))
        stale = self.err("evidence", {"order_id": oid, "event_id": "ev_late_%s" % oid, "sequence": 2, "observed_at": "2026-11-27T03:45:59Z",
                                      "state": "PARTIALLY_FILLED", "cumulative_quantity": 10, "fill": {"fill_id": "FILL-O0", "quantity": 10, "price_paise": 12270}}, "STALE")
        self.assertEqual(stale["native"]["native_code"], "STALE_INPUT")
        self.assertEqual(self.ok("get_order", {"order_id": oid})["event"]["cumulative_quantity"], 30)       # the late report changed nothing
        bad = self.evidence(oid, 4, "PARTIALLY_FILLED", 10)                                                     # newer sequence, quantity regressed
        ev = bad["event"]
        self.assertValid("platform.order_event/v1", ev)
        self.assertEqual((bad["reconciliation_reason"], ev["state"], ev["native_state"], ev["previous_state"], ev["reason"]),
                         ("conflicting_broker_evidence", "UNKNOWN", "UNKNOWN", "PARTIALLY_FILLED", "conflicting_broker_evidence"))
        self.assertEqual((ev["cumulative_quantity"], ev["remaining_quantity"]), (30, 20))                       # last confirmed, not zero
        self.assertIsNone(bad["native"]["order"]["cumulative_qty"])
        self.assertEqual(bad["native"]["order"]["last_confirmed_status"], "PARTIAL")
        healed = self.evidence(oid, 5, "PARTIALLY_FILLED", 40, fill=("FILL-O2", 10, 12275))                     # consistent snapshot clears it
        self.assertEqual((healed["reconciliation_reason"], healed["event"]["state"], healed["event"]["previous_state"], healed["event"]["cumulative_quantity"]),
                         (None, "PARTIALLY_FILLED", "UNKNOWN", 40))
        twin = self.evidence(oid, 6, "FILLED", 50, fill=("FILL-O2", 10, 12280))                                 # known fill id, different price
        self.assertEqual((twin["reconciliation_reason"], twin["event"]["state"], twin["event"]["cumulative_quantity"]),
                         ("conflicting_fill_identity", "UNKNOWN", 40))

    def test_cancel_after_partial_fill(self):
        req, _ = self.place(quantity=50)
        oid = req["order_id"]
        part = self.evidence(oid, 1, "PARTIALLY_FILLED", 30, fill=("FILL-C", 30, 12270))
        version = part["event"]["version"]
        self.assertEqual(self.err("cancel", {"order_id": oid, "request_id": "cxl_stale_%s" % oid, "expected_version": version - 1}, "CONFLICT")["native"]["native_code"], "CONFLICT")
        creq = {"order_id": oid, "request_id": "cxl_%s" % oid, "expected_version": version}
        res = self.ok("cancel", creq)
        ev = res["event"]
        self.assertValid("platform.order_event/v1", ev)
        self.assertEqual((ev["state"], ev["native_state"], ev["cumulative_quantity"], ev["remaining_quantity"], ev["version"]),
                         ("CANCELLED", "CANCELED", 30, 20, version + 2))
        self.assertEqual((ev["broker_evidence"]["kind"], ev["broker_evidence"]["id"]),
                         (WORKER, "ack-" + hashlib.sha256(creq["request_id"].encode()).hexdigest()[:32]))
        self.assertEqual(self.ok("cancel", creq)["event"], ev)                                                  # idempotent replay
        journal = self.ok("get_order", {"order_id": oid})["native"]["journal"]
        self.assertEqual([e["status"] for e in journal], ["PENDING", "OPEN", "PARTIAL", "PARTIAL", "CANCELED"])
        self.assertEqual(journal[3]["command"]["action"], "cancel")
        # a partial fill after the OMS's own CANCELED is surfaced as UNKNOWN, a completing fill wins the race
        late = self.evidence(oid, 5, "PARTIALLY_FILLED", 40, fill=("FILL-C2", 10, 12270))
        self.assertEqual((late["event"]["state"], late["reconciliation_reason"], late["event"]["cumulative_quantity"]), ("UNKNOWN", "conflicting_broker_evidence", 30))
        self.err("cancel", {"order_id": oid, "request_id": "cxl2_%s" % oid, "expected_version": late["event"]["version"]}, "CONFLICT")

    def test_restart_preserves_orders_and_verify_passes(self):
        req, _ = self.place(quantity=50)
        oid = req["order_id"]
        self.evidence(oid, 1, "PARTIALLY_FILLED", 30, fill=("FILL-R", 30, 12270))
        before = self.ok("get_order", {"order_id": oid})
        self.assertTrue(self.ok("stop")["stopped"])
        self.err("get_order", {"order_id": oid}, "UNAVAILABLE")
        offline = self.ok("verify")
        self.assertTrue(offline["ok"])
        self.assertTrue(self.ok("start")["running"])
        after = self.ok("get_order", {"order_id": oid})
        self.assertEqual(after["event"], before["event"])
        self.assertEqual(after["native"]["journal"], before["native"]["journal"])
        v = self.ok("verify")
        self.assertEqual((v["ok"], v["native"]["operation"], v["native"]["orders"]), (True, "verify", offline["native"]["orders"]))
        done = self.evidence(oid, 2, "FILLED", 50, fill=("FILL-R2", 20, 12270))                                # lifecycle continues after restart
        self.assertEqual((done["event"]["state"], done["event"]["cumulative_quantity"]), ("FILLED", 50))

    def test_bse_lot_and_tick_rules(self):
        bse = [l for l in self.scenario().listings() if l["listing_id"] == BSE][0]
        self.assertEqual((bse["lot_size"], bse["tick_paise"]), (5, 10))
        oid, rid = self.new_ids()
        base = {"order_id": oid, "request_id": rid, "listing_id": BSE, "broker": "upstox", "side": "SELL"}
        lot = self.err("place", dict(base, quantity=7, limit_paise=12350), "INVALID_INPUT")
        self.assertEqual((lot["native"]["native_code"], lot["native"]["native_status"]), ("INVALID_INPUT", 400))
        tick = self.err("place", dict(base, quantity=10, limit_paise=12355), "INVALID_INPUT")
        self.assertEqual(tick["native"]["native_code"], "INVALID_INPUT")
        self.err("get_order", {"order_id": oid}, "NOT_FOUND")                                                   # rejected placements leave no order
        good = self.ok("place", dict(base, quantity=10, limit_paise=12350))
        self.assertEqual((good["order"]["instrument"], good["order"]["lot_units"], good["order"]["tick_paise"], good["order"]["broker_product"], good["event"]["state"]),
                         ("BSE:CASH:FIXCO", 5, 10, "D", "SUBMITTED"))
        self.assertEqual(self.ok("evidence", {"order_id": oid, "event_id": "ev_lot_%s" % oid, "sequence": 1, "observed_at": "2026-11-27T03:46:00Z",
                                              "state": "PARTIALLY_FILLED", "cumulative_quantity": 3})["reconciliation_reason"], "conflicting_broker_evidence")


class ErrorPathTest(Base):
    def test_native_rejections_keep_their_native_code(self):
        oid, rid = self.new_ids()
        base = {"order_id": oid, "request_id": rid, "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12500}
        self.assertEqual(self.err("place", dict(base, quantity=1001), "INVALID_INPUT")["native"]["native_code"], "INVALID_INPUT")
        for broker in ("groww", "dhan"):
            err = self.err("place", dict(base, broker=broker), "UNSUPPORTED")
            self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("UNSUPPORTED_CAPABILITY", 422))
        other = self.err("place", dict(base, listing_id="fixture:NSE:CASH:EQ:DEMOBANK"), "UNSUPPORTED")
        self.assertEqual(other["native"]["native_code"], "UNSUPPORTED_CAPABILITY")
        self.err("get_order", {"order_id": oid}, "NOT_FOUND")
        missing = self.err("evidence", {"order_id": "ord_%s_missing" % RUN, "event_id": "e1", "sequence": 1, "observed_at": "2026-11-27T03:46:00Z",
                                        "state": "SUBMITTED", "cumulative_quantity": 0}, "NOT_FOUND")
        self.assertEqual(missing["native"]["native_code"], "NOT_FOUND")
        self.assertEqual(self.err("cancel", {"order_id": "ord_%s_missing" % RUN, "request_id": "c1", "expected_version": 1}, "NOT_FOUND")["native"]["native_code"], "NOT_FOUND")

    def test_evidence_from_another_session_day_is_stale(self):
        req, _ = self.place(quantity=10)
        err = self.err("evidence", {"order_id": req["order_id"], "event_id": "ev_wrong_day", "sequence": 1, "observed_at": "2026-11-28T03:46:00Z",
                                    "state": "PARTIALLY_FILLED", "cumulative_quantity": 5, "fill": {"fill_id": "F", "quantity": 5, "price_paise": 12500}}, "STALE")
        self.assertEqual(err["native"]["native_code"], "STALE_INPUT")
        self.assertEqual(self.ok("get_order", {"order_id": req["order_id"]})["event"]["cumulative_quantity"], 0)

    def test_invalid_requests_are_rejected_before_the_component(self):
        oid, rid = self.new_ids()
        base = {"order_id": oid, "request_id": rid, "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12500}
        self.err("place", dict(base, order_id="has.dot_1"), "INVALID_INPUT")
        self.err("place", dict(base, order_id="NOPREFIX"), "INVALID_INPUT")
        self.err("place", dict(base, listing_id="NSE:CASH:FIXCO"), "INVALID_INPUT")
        self.err("place", dict(base, side="HOLD"), "INVALID_INPUT")
        self.err("place", dict(base, quantity="10"), "INVALID_INPUT")
        self.err("place", dict(base, limit_paise=125.5), "INVALID_INPUT")
        self.err("evidence", {"order_id": oid, "event_id": "ack-" + "0" * 32, "sequence": 1, "observed_at": "2026-11-27T03:46:00Z",
                              "state": "SUBMITTED", "cumulative_quantity": 0}, "INVALID_INPUT")                 # reserved for the internal worker
        self.err("evidence", {"order_id": oid, "event_id": "e1", "sequence": 1, "observed_at": "2026-11-27T03:46:00Z", "state": "EXPIRED", "cumulative_quantity": 0}, "INVALID_INPUT")
        self.err("evidence", {"order_id": oid, "event_id": "e1", "sequence": 0, "observed_at": "2026-11-27T03:46:00Z", "state": "SUBMITTED", "cumulative_quantity": 0}, "INVALID_INPUT")
        self.err("evidence", {"order_id": oid, "event_id": "e1", "sequence": 1, "observed_at": "2026-11-27 03:46", "state": "SUBMITTED", "cumulative_quantity": 0}, "INVALID_INPUT")
        self.err("get_order", {"order_id": oid}, "NOT_FOUND")

    def test_disabled_native_paths_and_modes_are_unreachable(self):
        for op in ("amend", "basket", "baskets", "sandbox_receipt", "serve_demo", "demo", "dispatch", "claim"):
            self.err(op, {}, "UNSUPPORTED")
        req, _ = self.place(quantity=10)
        self.assertEqual([e["command"]["action"] for e in self.ok("get_order", {"order_id": req["order_id"]})["native"]["journal"] if e.get("command")], ["place"])
        for m in ("live", "sandbox", "live_read_only"):
            self.err("place", {"order_id": "ord_x", "request_id": "r"}, "DENIED", env={"TRADING_MODE": m})

    def test_ops_fail_unavailable_when_the_daemon_is_down(self):
        self.assertTrue(self.ok("stop")["stopped"])
        try:
            oid, rid = self.new_ids()
            self.err("place", {"order_id": oid, "request_id": rid, "listing_id": NSE, "broker": "zerodha", "side": "BUY", "quantity": 10, "limit_paise": 12500}, "UNAVAILABLE")
            self.err("health", {}, "UNAVAILABLE")
            self.err("outbox", {}, "UNAVAILABLE")
        finally:
            self.assertTrue(self.ok("start")["running"])
        self.err("get_order", {"order_id": oid}, "NOT_FOUND")                                                   # nothing was placed while down

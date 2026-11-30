import datetime
import json
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "tick-data-replay-engine"
PRICE_KEYS = ("bid_paise", "ask_paise", "bid_qty", "ask_qty", "last_paise")


def plus_ms(ts: str, ms: int) -> str:
    return lib.format_utc(lib.parse_utc(ts) + datetime.timedelta(milliseconds=ms))


class Model:
    """The delivery order the scenario file implies, worked out here without the adapter.

    Recording ordinal = 1-based line number of quotes.jsonl. The engine orders by the chosen axis
    (event_ts falls back to receive_ts when the source time is unknown), then the other timestamp, source,
    instrument and ordinal, and delivers a repeated event once.
    """

    def __init__(self, scenario):
        self.lines = scenario.jsonl("quotes.jsonl")
        self.by_ordinal = {n: e for n, e in enumerate(self.lines, start=1)}
        listings = {l["listing_id"]: "%s:CASH:%s" % (l["exchange"], l["symbol"]) for l in scenario.listings()}
        self.instrument = lambda e: listings[e["payload"]["listing_id"]]
        seen, self.duplicate_ordinals = set(), []
        for n, e in self.by_ordinal.items():
            if e["event_type"] == "quote.observed" and e["event_id"] in seen:
                self.duplicate_ordinals.append(n)
            seen.add(e["event_id"])
        self.gap_ordinals = [n for n, e in self.by_ordinal.items() if e["event_type"] == "quote.gap"]

    def order(self, axis: str) -> list:
        """Ordinals in delivery order, the skipped duplicate removed."""
        return [n for n in self.schedule(axis) if n not in self.duplicate_ordinals]

    def schedule(self, axis: str) -> list:
        """Ordinals in the engine's schedule order (what pause_after and the cursor index count)."""
        far = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)

        def key(n):
            e = self.by_ordinal[n]
            recv = lib.parse_utc(e["received_at"])
            evt = lib.parse_utc(e["occurred_at"]) if e["occurred_at"] else None
            if axis == "event_ts":
                return (evt or recv, recv, e["source"]["broker"], self.instrument(e), n)
            return (recv, evt is None, evt or far, e["source"]["broker"], self.instrument(e), n)
        return sorted(self.by_ordinal, key=key)

    def axis_time(self, n: int, axis: str) -> str:
        e = self.by_ordinal[n]
        return e["occurred_at"] if axis == "event_ts" and e["occurred_at"] else e["received_at"]


class Base(AdapterTestCase):
    component = C

    @classmethod
    def setUpClass(cls):
        cls.model = Model(lib.Scenario())

    def assertItemIsScenarioLine(self, item: dict, ordinal: int, axis: str):
        sc = self.model.by_ordinal[ordinal]
        self.assertEqual(item["ordinal"], ordinal)
        self.assertEqual(item["scheduled_ts"], lib.format_utc(lib.parse_utc(self.model.axis_time(ordinal, axis))), ordinal)
        if sc["event_type"] == "quote.gap":
            g = item["gap"]
            self.assertIsNone(item["event"])
            self.assertEqual((g["event_id"], g["recorded"], g["reason"], g["source"], g["listing_id"]),
                             (sc["event_id"], True, "source_disconnect", sc["source"]["broker"], sc["payload"]["listing_id"]))
            self.assertEqual((g["gap_start_ts"], g["gap_end_ts"]),
                             (sc["received_at"], plus_ms(sc["received_at"], sc["payload"]["expected_resume_after_ms"])))
            return
        ev = item["event"]
        self.assertIsNone(item["gap"])
        self.assertEqual((ev["event_id"], ev["event_type"], ev["occurred_at"], ev["received_at"], ev["source"]["broker"]),
                         (sc["event_id"], "quote.observed", sc["occurred_at"], sc["received_at"], sc["source"]["broker"]))
        self.assertEqual(ev["payload"], {k: v for k, v in sc["payload"].items() if k != "scenario_fault"}, ordinal)


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.tick-data-replay-engine/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["manifest_status"], h["native"]["manifest_id"], h["native"]["network_enabled"]),
                         ("ok", "verified", "mf_india-demo-v1", False))
        caps = self.ok("capabilities")
        self.assertEqual((caps["writes"], caps["axes"], caps["clock"]), ([], ["event_ts", "receive_ts"], "virtual"))
        self.assertEqual(caps["fault_kinds"], ["drop", "delay", "duplicate", "disconnect_gap"])
        live = [c for c in caps["native"]["capabilities"] if c["name"] == "broker_live_capture"][0]
        self.assertEqual((live["implemented"], caps["native"]["network_enabled"]), (False, False))

    def test_replay_items_have_the_contract_shape(self):
        r = self.ok("replay", {"axis": "receive_ts", "pause_after": 5})
        self.assertEqual([i["delivery_seq"] for i in r["items"]], [1, 2, 3, 4, 5])
        for n, item in zip(self.model.order("receive_ts"), r["items"]):
            self.assertEqual(sorted(item), ["delivery_seq", "event", "gap", "injected_fault", "ordinal", "scheduled_ts", "used_receive_fallback", "virtual_clock_ts"])
            self.assertValid("platform.event/v1", item["event"])
            self.assertEqual((item["event"]["source"]["component"], item["event"]["source"]["native_schema"]), (C, "trec.event/v1"))
            self.assertEqual((item["gap"], item["injected_fault"], item["used_receive_fallback"]), (None, None, False))
            self.assertEqual(item["virtual_clock_ts"], item["scheduled_ts"])          # speed 0: the virtual clock sits on the schedule
            self.assertItemIsScenarioLine(item, n, "receive_ts")
            for k in PRICE_KEYS:
                self.assertTrue(item["event"]["payload"][k] is None or type(item["event"]["payload"][k]) is int)
        self.assertEqual((r["cursor"]["schema_version"], r["cursor"]["next_schedule_index"], r["cursor"]["time_axis"]), ("trec.cursor/v1", 5, "receive_ts"))
        self.assertEqual((r["metrics"]["paused"], r["metrics"]["completed"], r["metrics"]["events_delivered"], r["metrics"]["speed_factor"]),
                         (True, False, 5, 0))
        self.assertNotIn("wall_elapsed_ns", r["metrics"])            # wall-clock and scheduling-dependent values are evidence
        self.assertNotIn("queue_high_watermark", r["metrics"])
        self.assertEqual(r["recording"]["total_events"], len(self.model.lines))

    def test_stock_verify_accepts_the_recording(self):
        v = self.ok("verify")
        self.assertEqual((v["ok"], v["total_events"], v["native"]["status"], v["native"]["synthetic"]), (True, len(self.model.lines), "verified", True))
        self.assertEqual(v["native"]["sources"], ["dhan", "groww", "upstox", "zerodha"])
        self.assertEqual(v["native"]["instruments"], sorted({self.model.instrument(e) for e in self.model.lines}))
        st = self.ok("selftest")
        first = self.model.by_ordinal[self.model.order("receive_ts")[0]]
        self.assertEqual((st["verified"], st["items"], st["paused"], st["first_event"]["event_id"], st["first_event"]["last_paise"]),
                         (True, 3, True, first["event_id"], first["payload"]["last_paise"]))


class ScenarioTest(Base):
    def test_full_replay_returns_every_scenario_quote_in_order_with_identical_paise(self):
        for axis in ("receive_ts", "event_ts"):
            r = self.ok("replay", {"axis": axis})
            want = self.model.order(axis)
            self.assertEqual(len(want), len(self.model.lines) - 1)
            self.assertEqual([i["ordinal"] for i in r["items"]], want, axis)
            self.assertEqual([i["delivery_seq"] for i in r["items"]], list(range(1, len(want) + 1)))
            for item, ordinal in zip(r["items"], want):
                self.assertItemIsScenarioLine(item, ordinal, axis)
                self.assertEqual(item["virtual_clock_ts"], item["scheduled_ts"])
            events = [i["event"] for i in r["items"] if i["event"]]
            scenario_ids = {e["event_id"] for e in self.model.lines if e["event_type"] == "quote.observed"}
            self.assertEqual(len(events), len(scenario_ids))
            self.assertEqual({e["event_id"] for e in events}, scenario_ids)
            self.assertEqual([i["ordinal"] for i in r["items"] if i["gap"]], [n for n in want if n in self.model.gap_ordinals])
            m = r["metrics"]
            self.assertEqual((m["total_input_events"], m["events_delivered"], m["gaps_emitted"], m["duplicates_skipped"], m["faults_injected"]),
                             (len(self.model.lines), len(scenario_ids), len(self.model.gap_ordinals), 1, 0))
            self.assertEqual((m["completed"], m["paused"], m["time_axis"], m["virtual_elapsed_ms"]), (True, False, axis, 0))
            self.assertEqual(r["cursor"]["next_schedule_index"], len(self.model.lines))
            # the missing ask stays null, never zero
            no_ask = [e for e in events if e["payload"]["ask_paise"] is None]
            self.assertEqual(len(no_ask), sum(1 for e in self.model.lines if e["payload"].get("scenario_fault") == "missing_ask"))
            self.assertEqual({(e["source"]["broker"], e["payload"]["listing_id"], e["payload"]["ask_qty"]) for e in no_ask},
                             {("groww", "fixture:NSE:CASH:EQ:DEMOSTEEL", None)})
            self.assertTrue(all(e["payload"]["bid_paise"] > 0 for e in no_ask))

    def test_event_time_axis_puts_the_delayed_dhan_quotes_at_their_source_time(self):
        r = self.ok("replay", {"axis": "event_ts", "pause_after": 6})
        first = r["items"][0]
        sc = self.model.by_ordinal[first["ordinal"]]
        self.assertEqual((sc["source"]["broker"], sc["payload"]["listing_id"], sc["payload"]["scenario_fault"]), ("dhan", "fixture:BSE:CASH:A:FIXCO", "delayed"))
        self.assertEqual((first["scheduled_ts"], first["event"]["occurred_at"]), ("2026-11-27T03:44:55Z", "2026-11-27T03:44:55Z"))
        self.assertEqual(first["event"]["received_at"], sc["received_at"])
        self.assertEqual(lib.parse_utc(sc["received_at"]) - lib.parse_utc(sc["occurred_at"]) > datetime.timedelta(seconds=45), True)
        # on the receive axis the same event is delivered at its receipt, after 40 s of other quotes
        by_receive = self.ok("replay", {"axis": "receive_ts"})["items"]
        pos = [i["ordinal"] for i in by_receive].index(first["ordinal"])
        self.assertEqual(pos, self.model.order("receive_ts").index(first["ordinal"]))
        self.assertGreater(pos, 900)

    def test_two_replays_are_byte_identical(self):
        for req in ({"axis": "event_ts"}, {"axis": "receive_ts", "faults": [{"kind": "delay", "ordinal": 77, "delay_ms": 40}]}):
            a, b = call(C, "replay", req), call(C, "replay", req)
            self.assertTrue(a["ok"] and b["ok"])
            self.assertEqual(json.dumps(a["result"], sort_keys=True), json.dumps(b["result"], sort_keys=True))
            self.assertEqual(a["evidence"]["output_hash"], b["evidence"]["output_hash"])
            self.assertEqual(a["result"]["metrics"]["stream_sha256"], b["result"]["metrics"]["stream_sha256"])
            self.assertEqual(a["evidence"]["clock"], "virtual")
            self.assertGreater(a["evidence"]["wall_elapsed_ns"], 0)
            self.assertGreaterEqual(a["evidence"]["queue_high_watermark"], 1)
        # the stock `replay run` (which prints no items) reports the same running stream hash as the shim delivered
        checks = self.ok("project")["replay_checks"]
        self.assertEqual(checks["event_ts"]["stream_sha256"], self.ok("replay", {"axis": "event_ts"})["metrics"]["stream_sha256"])

    def test_pause_and_resume_yield_the_same_remaining_items(self):
        for axis, pauses in (("receive_ts", [246]), ("event_ts", [700]), ("receive_ts", [300, 300, 300])):
            full = self.ok("replay", {"axis": axis})
            items, cursor, hops = [], None, []
            for n in pauses + [None]:
                req = {"axis": axis}
                if n is not None:
                    req["pause_after"] = n
                if cursor is not None:
                    req["resume"] = cursor
                part = self.ok("replay", req)
                items += part["items"]
                cursor = part["cursor"]
                hops.append((part["metrics"]["paused"], part["metrics"]["completed"], cursor["next_schedule_index"]))
            steps = [sum(pauses[:i + 1]) for i in range(len(pauses))]
            self.assertEqual(hops, [(True, False, s) for s in steps] + [(False, True, len(self.model.lines))], (axis, pauses))
            self.assertEqual(items, full["items"], (axis, pauses))
            self.assertEqual(part["metrics"]["stream_sha256"], full["metrics"]["stream_sha256"])
            self.assertEqual((part["metrics"]["events_delivered"], part["metrics"]["duplicates_skipped"]),
                             (full["metrics"]["events_delivered"], 1))
        # pausing exactly before the duplicated line: the dedup state travels in the cursor
        self.assertEqual(self.model.duplicate_ordinals, [247])
        schedule = self.model.schedule("receive_ts")
        k = schedule.index(247)
        self.assertEqual(k, 246)
        first = self.ok("replay", {"axis": "receive_ts", "pause_after": k})
        self.assertEqual((first["items"][-1]["ordinal"], first["metrics"]["duplicates_skipped"]), (schedule[k - 1], 0))
        rest = self.ok("replay", {"axis": "receive_ts", "resume": first["cursor"]})
        self.assertEqual((rest["items"][0]["ordinal"], rest["items"][0]["delivery_seq"], rest["metrics"]["duplicates_skipped"]),
                         (schedule[k + 1], k + 1, 1))

    def test_each_fault_kind_is_observable_at_the_requested_ordinal(self):
        axis = "receive_ts"
        base = self.ok("replay", {"axis": axis})["items"]
        base_by_ordinal = {i["ordinal"]: i for i in base}
        faults = [{"kind": "drop", "ordinal": 10}, {"kind": "delay", "ordinal": 20, "delay_ms": 250},
                  {"kind": "duplicate", "ordinal": 30}, {"kind": "disconnect_gap", "ordinal": 40}]
        r = self.ok("replay", {"axis": axis, "faults": faults})
        items = r["items"]
        self.assertEqual(len(items), len(base) + 2)        # drop: event -> gap (0), duplicate +1, disconnect gap +1
        self.assertEqual((r["metrics"]["faults_injected"], r["metrics"]["virtual_elapsed_ms"], r["metrics"]["gaps_emitted"]), (4, 250, 6 + 2))
        self.assertEqual([x["target_ordinal"] for x in r["fault_plan"]["rules"]], [10, 20, 30, 40])
        at = lambda n: [i for i in items if i["ordinal"] == n]  # noqa: E731

        dropped = at(10)                                     # drop: the event is gone, a fault gap stands in its place
        self.assertEqual(len(dropped), 1)
        self.assertEqual((dropped[0]["event"], dropped[0]["injected_fault"], dropped[0]["gap"]["reason"], dropped[0]["gap"]["recorded"]),
                         (None, "drop:f0", "fault_injected_drop", False))
        self.assertEqual((dropped[0]["gap"]["listing_id"], dropped[0]["gap"]["source"]),
                         (self.model.by_ordinal[10]["payload"]["listing_id"], self.model.by_ordinal[10]["source"]["broker"]))
        self.assertNotIn(self.model.by_ordinal[10]["event_id"], [i["event"]["event_id"] for i in items if i["event"]])

        delayed = at(20)                                     # delay: same event, virtual clock 250 ms past its schedule
        self.assertEqual(len(delayed), 1)
        self.assertEqual((delayed[0]["injected_fault"], delayed[0]["event"]), ("delay:f1", base_by_ordinal[20]["event"]))
        self.assertEqual(delayed[0]["scheduled_ts"], base_by_ordinal[20]["scheduled_ts"])
        self.assertEqual(lib.parse_utc(delayed[0]["virtual_clock_ts"]) - lib.parse_utc(delayed[0]["scheduled_ts"]), datetime.timedelta(milliseconds=250))
        self.assertEqual(base_by_ordinal[20]["virtual_clock_ts"], base_by_ordinal[20]["scheduled_ts"])

        doubled = at(30)                                     # duplicate: delivered twice, back to back
        self.assertEqual([d["injected_fault"] for d in doubled], ["duplicate:f2", "duplicate:f2"])
        self.assertEqual(doubled[0]["event"], doubled[1]["event"])
        self.assertEqual(doubled[0]["event"], base_by_ordinal[30]["event"])
        self.assertEqual(doubled[1]["delivery_seq"], doubled[0]["delivery_seq"] + 1)

        cut = at(40)                                         # disconnect_gap: a source_disconnect gap right before the event
        self.assertEqual([(c["injected_fault"], c["gap"] is not None) for c in cut], [("disconnect_gap:f3", True), (None, False)])
        self.assertEqual((cut[0]["gap"]["reason"], cut[0]["gap"]["recorded"], cut[0]["gap"]["event_id"]), ("source_disconnect", False, None))
        self.assertEqual(cut[0]["gap"]["source"], self.model.by_ordinal[40]["source"]["broker"])
        self.assertEqual((cut[1]["event"], cut[1]["delivery_seq"]), (base_by_ordinal[40]["event"], cut[0]["delivery_seq"] + 1))

        untouched = [i["event"] for i in items if i["injected_fault"] is None and i["event"]]
        self.assertEqual(untouched, [i["event"] for i in base if i["event"] and i["ordinal"] not in (10, 20, 30)])
        self.assertEqual([i["delivery_seq"] for i in items], list(range(1, len(items) + 1)))

        # the ordinal is honoured wherever it falls in the schedule, on the other axis too
        moved = self.ok("replay", {"axis": "event_ts", "faults": [{"kind": "drop", "ordinal": 1500}]})
        hit = [i for i in moved["items"] if i["injected_fault"]]
        self.assertEqual([(i["ordinal"], i["injected_fault"], i["gap"]["reason"]) for i in hit], [(1500, "drop:f0", "fault_injected_drop")])
        self.assertEqual(moved["items"].index(hit[0]), self.model.order("event_ts").index(1500))

    def test_projection_is_idempotent(self):
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first["input_files"], again["input_files"])
        self.assertEqual(first["manifest"], again["manifest"])
        self.assertEqual((first["scenario_manifest_hash"], first["total_events"]), (self.scenario().manifest_hash, len(self.model.lines)))
        self.assertEqual(first["native_verify"]["status"], "verified")
        self.assertEqual(sorted(int(k) for k in first["unfaultable_ordinals"]), sorted(self.model.gap_ordinals + self.model.duplicate_ordinals))
        self.assertEqual(sorted(first["native_gap_id_to_event_id"].values()), sorted(self.model.by_ordinal[n]["event_id"] for n in self.model.gap_ordinals))


class ErrorPathTest(Base):
    def test_invalid_requests_are_rejected(self):
        self.err("replay", {}, "INVALID_INPUT")
        self.err("replay", {"axis": "wall"}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "pause_after": 0}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "pause_after": "3"}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "faults": [{"kind": "corrupt", "ordinal": 3}]}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "faults": [{"kind": "delay", "ordinal": 3}]}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "faults": [{"kind": "drop", "ordinal": 3, "delay_ms": 5}]}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "faults": [{"kind": "drop", "ordinal": len(self.model.lines) + 1}]}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "faults": [{"kind": "drop", "ordinal": 3, "source": "zerodha"}]}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "resume": {"schema_version": "other/v1"}}, "INVALID_INPUT")
        self.err("no_such_op", {}, "UNSUPPORTED")

    def test_real_clock_speed_and_private_capture_paths_are_not_reachable(self):
        self.err("replay", {"axis": "event_ts", "clock": "real"}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "speed": 1}, "INVALID_INPUT")
        self.err("replay", {"axis": "event_ts", "allow_private": True}, "INVALID_INPUT")
        self.err("gen-fixtures", {}, "UNSUPPORTED")
        shim = (pathlib.Path(__file__).parent / "shim" / "main.go").read_text()
        self.assertNotIn("NewRealClock", shim)
        self.assertNotIn("allow-private", shim)

    def test_faults_the_engine_would_silently_ignore_are_refused(self):
        gap = self.err("replay", {"axis": "receive_ts", "faults": [{"kind": "drop", "ordinal": self.model.gap_ordinals[0]}]}, "UNSUPPORTED")
        self.assertIn("gap marker", gap["message"])
        self.err("replay", {"axis": "receive_ts", "faults": [{"kind": "duplicate", "ordinal": self.model.duplicate_ordinals[0]}]}, "UNSUPPORTED")

    def test_tampered_or_mismatched_cursor_surfaces_the_native_error(self):
        cursor = self.ok("replay", {"axis": "receive_ts", "pause_after": 50})["cursor"]
        forged = dict(cursor, next_schedule_index=10)
        err = self.err("replay", {"axis": "receive_ts", "resume": forged}, "INVALID_INPUT")
        self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("CORRUPT_CHECKPOINT", 1))
        other_axis = self.err("replay", {"axis": "event_ts", "resume": cursor}, "INVALID_INPUT")
        self.assertEqual(other_axis["native"]["native_code"], "INVALID_INPUT")
        self.assertIn("time_axis", other_axis["native"]["native_message"])

    def test_tampered_recording_fails_native_verification(self):
        tmp = tempfile.mkdtemp(prefix="iatp-trec-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {"IATP_RUN_DIR": tmp}
        self.err("replay", {"axis": "event_ts"}, "UNAVAILABLE", env=env)             # nothing recorded there yet
        self.err("verify", {}, "UNAVAILABLE", env=env)
        self.ok("project", env=env)
        self.assertEqual(self.ok("verify", env=env)["total_events"], len(self.model.lines))
        seg = pathlib.Path(tmp) / C / "recording" / "segment-001.jsonl"
        lines = seg.read_text().splitlines()
        price = self.model.by_ordinal[5]["payload"]["last_paise"]
        needle = '"last_paise":%d' % price
        self.assertIn(needle, lines[4])
        pristine = "\n".join(lines) + "\n"

        lines[4] = lines[4].replace(needle, '"last_paise":%d' % (price + 5))             # one price, five paise
        seg.write_text("\n".join(lines) + "\n")
        err = self.err("verify", {}, "CONFLICT", env=env)
        self.assertEqual((err["native"]["native_code"], err["native"]["native_status"]), ("CHECKSUM_MISMATCH", 1))
        self.assertTrue(err["native"]["native_message"])
        replayed = self.err("replay", {"axis": "event_ts"}, "CONFLICT", env=env)        # replay refuses it too, nothing is delivered
        self.assertEqual(replayed["native"]["native_code"], "CHECKSUM_MISMATCH")
        self.assertEqual(self.ok("health", env=env)["native"]["manifest_status"], "verified")   # native health reads the manifest only

        seg.write_text(pristine)
        self.assertEqual(self.ok("verify", env=env)["ok"], True)
        manifest = pathlib.Path(tmp) / C / "recording" / "manifest.json"
        doc = json.loads(manifest.read_text())
        doc["total_events"] -= 1
        manifest.write_text(json.dumps(doc))
        bad = self.err("verify", {}, "INVALID_INPUT", env=env)                          # native: totals disagree
        self.assertEqual(bad["native"]["native_code"], "INVALID_INPUT")
        self.assertEqual(self.ok("health", env=env)["status"], "degraded")

    def test_non_fixture_mode_is_refused(self):
        self.err("replay", {"axis": "event_ts"}, "DENIED", env={"TRADING_MODE": "live"})
        self.err("verify", {}, "DENIED", env={"TRADING_MODE": "sandbox"})

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase  # noqa: E402

C = "market-microstructure-lab"
FIXCO = "fixture:NSE:CASH:EQ:FIXCO"
STEEL = "fixture:NSE:CASH:EQ:DEMOSTEEL"
T0 = "2026-11-27T03:45:00Z"
T90 = "2026-11-27T03:46:30Z"
FIELDS = {"event_id", "received_at", "source_time", "session", "flags", "spread_paise", "mid_milli_inr", "bid_shares", "ask_shares",
          "imbalance_ppm", "arrival_gap_us", "source_gap_us", "apparent_age_us"}
ORDER_WORDS = ("order", "buy", "sell", "dispatch", "approve", "execute")


def quotes(sc, listing, broker):
    return [e for e in sc.jsonl("quotes.jsonl")
            if e["event_type"] == "quote.observed" and e["payload"]["listing_id"] == listing and e["source"]["broker"] == broker]


def ms(ts):
    """Milliseconds since midnight UTC, from an RFC3339 Z string (independent of the adapter's time code)."""
    clock = ts.split("T")[1].rstrip("Z")
    h, m, s = clock.split(":")
    sec, _, frac = s.partition(".")
    return ((int(h) * 60 + int(m)) * 60 + int(sec)) * 1000 + int((frac + "000")[:3])


class ContractTest(AdapterTestCase):
    component = C

    def test_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["native_schemas"], ["microstructure.v1"])
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["snapshots"], h["native"]["usable_spreads"]), ("ok", 11, 4))  # the component's own hand-book fixture
        cap = self.ok("capabilities")
        self.assertEqual(cap["writes"], [])
        self.assertEqual(cap["native"], {"spread_and_mid": True, "depth_imbalance": True, "received_snapshot_rate": True,
                                         "observed_update_rate": False, "full_exchange_queue_position": False})

    def test_job_shape_and_manifest(self):
        r = self.ok("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90})
        self.assertEqual(set(r), {"result", "manifest", "limitations", "research_only"})
        self.assertIs(r["research_only"], True)
        self.assertEqual(r["result"]["depth"], "top_of_book")
        self.assertTrue(any("Top-of-book only" in l for l in r["limitations"]))
        self.assertTrue(any("synthetic" in l and "not evidence" in l for l in r["limitations"]))
        m = r["manifest"]
        self.assertEqual((m["component"], m["native_schema"], m["seed"], m["temporal_splits"]), (C, "microstructure.v1", None, []))
        self.assertEqual(m["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertRegex(m["data_manifest_hash"], r"^sha256:[0-9a-f]{64}$")
        for s in r["result"]["snapshots"]:
            self.assertEqual(set(s), FIELDS)
            for k in FIELDS - {"event_id", "received_at", "source_time", "session", "flags"}:
                self.assertTrue(s[k] is None or type(s[k]) is int, (k, s[k]))
        self.assertEqual(r["result"]["native"]["window"]["max_levels"], 1)
        self.assertEqual(r["result"]["native"]["window"]["tick_paise"], 5)

    def test_deterministic(self):
        req = {"listing_id": STEEL, "source_broker": "groww", "from": T0, "to": T90}
        a, b = self.ok("features", req), self.ok("features", req)
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))


class ScenarioTest(AdapterTestCase):
    component = C

    def test_first_fixco_nse_zerodha_quote_by_hand(self):
        q = quotes(self.scenario(), FIXCO, "zerodha")[0]
        p = q["payload"]
        self.assertEqual((q["event_id"], p["bid_paise"], p["ask_paise"], p["bid_qty"], p["ask_qty"]), ("evt_indiademov1_000001", 12345, 12360, 56, 133))
        first = self.ok("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90})["result"]["snapshots"][0]
        self.assertEqual(first["event_id"], "evt_indiademov1_000001")
        self.assertEqual(first["spread_paise"], 12360 - 12345)                 # 15 paise
        self.assertEqual(first["mid_milli_inr"], 123525)                       # (12345 + 12360) / 2 = 12352.5 paise = Rs 123.525
        self.assertEqual(first["mid_milli_inr"], (p["bid_paise"] + p["ask_paise"]) * 5)
        self.assertEqual((first["bid_shares"], first["ask_shares"]), (56, 133))
        self.assertEqual(first["imbalance_ppm"], -407407)                      # (56 - 133) / 189 = -0.407407...
        self.assertEqual(first["apparent_age_us"], 50000)                      # received 03:45:00.050, source 03:45:00.000
        self.assertIsNone(first["arrival_gap_us"])                             # no previous snapshot: unknown, not zero
        self.assertEqual(first["flags"], [])

    def test_every_zerodha_fixco_snapshot_matches_the_scenario(self):
        sc = self.scenario()
        src = quotes(sc, FIXCO, "zerodha")
        ids = [e["event_id"] for e in src]
        self.assertEqual(len(ids), 91)
        self.assertEqual(len(set(ids)), 90)                                    # one redelivered event id
        r = self.ok("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90})["result"]
        self.assertEqual(r["duplicate_event_ids_dropped"], ["evt_indiademov1_000011"])
        by_id = {e["event_id"]: e for e in src}
        self.assertEqual([s["event_id"] for s in r["snapshots"]], list(dict.fromkeys(ids)))
        prev = None
        for s in r["snapshots"]:
            p = by_id[s["event_id"]]["payload"]
            self.assertEqual(s["spread_paise"], p["ask_paise"] - p["bid_paise"])
            self.assertEqual(s["mid_milli_inr"], (p["ask_paise"] + p["bid_paise"]) * 5)
            self.assertEqual((s["bid_shares"], s["ask_shares"]), (p["bid_qty"], p["ask_qty"]))
            if prev is not None:
                self.assertEqual(s["arrival_gap_us"], (ms(s["received_at"]) - ms(prev["received_at"])) * 1000)
            prev = s
        spreads = [e["payload"]["ask_paise"] - e["payload"]["bid_paise"] for e in by_id.values()]
        self.assertEqual(r["summary"]["spread_paise"]["count"], 90)
        self.assertEqual((r["summary"]["spread_paise"]["min"], r["summary"]["spread_paise"]["max"]), (min(spreads), max(spreads)))
        self.assertEqual(r["summary"]["spread_coverage"], "1.000000")

    def test_missing_ask_is_null_not_zero(self):  # E04
        sc = self.scenario()
        src = {e["event_id"]: e["payload"] for e in quotes(sc, STEEL, "groww")}
        missing = [i for i, p in src.items() if p["ask_paise"] is None]
        self.assertEqual(len(missing), 3)
        r = self.ok("features", {"listing_id": STEEL, "source_broker": "groww", "from": T0, "to": T90})["result"]
        rows = {s["event_id"]: s for s in r["snapshots"]}
        for i in missing:
            s = rows[i]
            self.assertEqual(s["flags"], ["MISSING_DEPTH"])
            self.assertIsNone(s["spread_paise"])
            self.assertIsNone(s["mid_milli_inr"])
            self.assertIsNone(s["ask_shares"])
            self.assertIsNone(s["imbalance_ppm"])
            self.assertEqual(s["bid_shares"], src[i]["bid_qty"])               # the present side is kept
        self.assertEqual(sorted(rows[i]["bid_shares"] for i in missing), [284, 298, 300])
        self.assertEqual(r["summary"]["quality_counts"], {"MISSING_DEPTH": 3})
        self.assertEqual(r["summary"]["spread_paise"]["count"], 87)            # denominators exclude the unknown rows
        self.assertEqual(r["summary"]["spread_coverage"], "0.966667")
        # no null anywhere became a zero
        for s in r["snapshots"]:
            p = src[s["event_id"]]
            if p["ask_paise"] is None:
                continue
            self.assertGreater(s["spread_paise"], 0)
            self.assertGreater(s["mid_milli_inr"], 0)

    def test_upstox_gap_is_a_long_arrival_gap(self):
        sc = self.scenario()
        src = quotes(sc, FIXCO, "upstox")
        self.assertEqual(len(src), 80)
        gaps = sorted(((ms(b["received_at"]) - ms(a["received_at"])), b["event_id"]) for a, b in zip(src, src[1:]))
        widest_ms, after_gap = gaps[-1]
        self.assertEqual(widest_ms, 11000)
        r = self.ok("features", {"listing_id": FIXCO, "source_broker": "upstox", "from": T0, "to": T90})["result"]
        flagged = [s for s in r["snapshots"] if "LONG_ARRIVAL_GAP" in s["flags"]]
        self.assertEqual([s["event_id"] for s in flagged], [after_gap])
        self.assertEqual(flagged[0]["arrival_gap_us"], 11000000)
        self.assertIsNotNone(flagged[0]["spread_paise"])                       # the resumed quote itself is usable
        self.assertEqual(r["summary"]["arrival_gap_us"]["max"], 11000000)
        self.assertEqual([(g["reason"], g["expected_resume_after_ms"], g["received_at"]) for g in r["gap_events"]],
                         [("disconnect", 10000, "2026-11-27T03:45:20.060Z")])
        # a window that ends before the gap reports neither
        early = self.ok("features", {"listing_id": FIXCO, "source_broker": "upstox", "from": T0, "to": "2026-11-27T03:45:15Z"})["result"]
        self.assertEqual((early["gap_events"], early["summary"]["quality_counts"], len(early["snapshots"])), ([], {}, 15))

    def test_delayed_source_is_stale_with_no_book_values(self):
        sc = self.scenario()
        src = quotes(sc, "fixture:BSE:CASH:A:FIXCO", "dhan")
        delayed = [e["event_id"] for e in src if e["payload"].get("scenario_fault") == "delayed"]
        self.assertEqual(len(delayed), 50)
        r = self.ok("features", {"listing_id": "fixture:BSE:CASH:A:FIXCO", "source_broker": "dhan", "from": T0, "to": T90})["result"]
        self.assertEqual(r["native"]["window"]["tick_paise"], 10)
        stale = [s for s in r["snapshots"] if "STALE_INPUT" in s["flags"]]
        self.assertEqual([s["event_id"] for s in stale], delayed)
        for s in stale:
            self.assertGreater(s["apparent_age_us"], 45000000)
            self.assertIsNone(s["spread_paise"])
            self.assertIsNone(s["mid_milli_inr"])
        self.assertEqual(r["summary"]["spread_paise"]["count"], 40)

    def test_projection_is_idempotent_and_complete(self):
        a, b = self.ok("project"), self.ok("project")
        self.assertEqual(a["input_files"], b["input_files"])
        self.assertEqual(len(a["documents"]), 24)                              # 6 listings x 4 broker sources
        self.assertEqual(a["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(a["documents"]["NSE.FIXCO.upstox"]["snapshots"], 80)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_errors_surface_with_native_code(self):
        base = {"listing_id": FIXCO, "source_broker": "zerodha"}
        e = self.err("features", dict(base, **{"from": T90, "to": T0}), "INVALID_INPUT")
        self.assertEqual((e["native"]["native_code"], e["native"]["field"], e["native"]["rc"]), ("INVALID_INPUT", "window.bounds", 2))
        e = self.err("features", dict(base, **{"from": T0, "to": "2026-11-27T23:00:00Z"}), "INVALID_INPUT")  # crosses midnight IST
        self.assertEqual(e["native"]["field"], "effective_date")
        e = self.err("features", dict(base, **{"from": T0, "to": T90, "require_capability": "full_exchange_queue_position"}), "UNSUPPORTED")
        self.assertEqual((e["native"]["native_code"], e["native"]["field"]), ("MISSING_CAPABILITY", "required_feature"))

    def test_invalid_requests(self):
        self.err("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0}, "INVALID_INPUT")
        self.err("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": "2026-11-27 03:45:00", "to": T90}, "INVALID_INPUT")
        self.err("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90, "side": "BUY"}, "INVALID_INPUT")
        self.err("features", {"listing_id": "fixture:NSE:CASH:EQ:NOSUCH", "source_broker": "zerodha", "from": T0, "to": T90}, "NOT_FOUND")
        self.err("features", {"listing_id": FIXCO, "source_broker": "nobroker", "from": T0, "to": T90}, "NOT_FOUND")
        self.err("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90, "require_capability": "nonsense"}, "INVALID_INPUT")

    def test_non_fixture_and_private_mode_refused(self):
        req = {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": T90}
        self.err("features", req, "DENIED", env={"TRADING_MODE": "live"})
        self.err("features", req, "DENIED", env={"TRADING_MODE": "private_read_only"})   # the component's private mode is never reachable

    def test_no_order_like_op_or_field(self):
        for op in ("place", "order", "experiment", "benchmark", "approve"):
            self.err(op, {}, "UNSUPPORTED")
        r = self.ok("features", {"listing_id": FIXCO, "source_broker": "zerodha", "from": T0, "to": "2026-11-27T03:45:10Z"})

        def keys(v):
            if isinstance(v, dict):
                for k, x in v.items():
                    yield k
                    yield from keys(x)
            elif isinstance(v, list):
                for x in v:
                    yield from keys(x)
        for k in keys(r["result"]):
            self.assertFalse(any(w in k.lower() for w in ORDER_WORDS), k)

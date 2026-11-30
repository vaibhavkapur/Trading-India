import collections
import datetime
import hashlib
import json
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "market-data-aggregator"
START = "2026-11-27T03:45:00Z"
NSE_FIXCO, BSE_FIXCO, STEEL = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO", "fixture:NSE:CASH:EQ:DEMOSTEEL"
FRESH_MS = 5000          # policy.json max_quote_age_ms


def at(ms: int) -> str:
    return lib.format_utc(lib.parse_utc(START) + datetime.timedelta(milliseconds=ms))


def ms_between(later: str, earlier: str) -> int:
    d = lib.parse_utc(later) - lib.parse_utc(earlier)
    return (d.days * 86400 + d.seconds) * 1000 + d.microseconds // 1000


class Model:
    """What the scenario file says, worked out here without the adapter.

    The component keeps, per (source, listing), the update with the newest source time (ties: the later
    receipt); an update that is not newer is counted out_of_order and never published.
    """

    def __init__(self, scenario):
        self.events = scenario.jsonl("quotes.jsonl")
        self.observed = [e for e in self.events if e["event_type"] == "quote.observed"]
        self.gaps = [e for e in self.events if e["event_type"] == "quote.gap"]
        self.listings = sorted({e["payload"]["listing_id"] for e in self.events})
        self.accepted, self.late, newest = [], collections.Counter(), {}
        for e in self.observed:
            k = (e["source"]["broker"], e["payload"]["listing_id"])
            t = (lib.parse_utc(e["occurred_at"]), lib.parse_utc(e["received_at"]))
            if k in newest and t <= newest[k]:
                self.late[k[0]] += 1
                continue
            newest[k] = t
            self.accepted.append(e)

    def latest(self, source: str, listing: str, as_of: str):
        """The accepted scenario update a snapshot at as_of must show for (source, listing), or None."""
        cut = lib.parse_utc(as_of)
        got = [e for e in self.accepted if e["source"]["broker"] == source and e["payload"]["listing_id"] == listing
               and lib.parse_utc(e["received_at"]) <= cut]
        return got[-1] if got else None

    def second(self, source: str, listing: str, sec: int) -> dict:
        """The scenario quote generated for a given second of the session (by receipt time)."""
        lo, hi = lib.parse_utc(at(sec * 1000)), lib.parse_utc(at(sec * 1000 + 999))
        got = [e for e in self.observed if e["source"]["broker"] == source and e["payload"]["listing_id"] == listing
               and lo <= lib.parse_utc(e["received_at"]) <= hi]
        assert got, (source, listing, sec)
        return got[0]


def by_source(snapshot: dict) -> dict:
    return {q["source"]["broker"]: q for q in snapshot["quotes"]}


class Base(AdapterTestCase):
    component = C

    @classmethod
    def setUpClass(cls):
        cls.model = Model(lib.Scenario())

    def snap(self, listing: str, as_of: str) -> dict:
        return self.ok("snapshot", {"listing_id": listing, "as_of": as_of})

    def all_events(self) -> list:
        return self.ok("events", {"after": 0, "limit": 5000})["events"]


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.market-data-aggregator/v1")
        h = self.ok("health", {"as_of": at(10000)})
        self.assertEqual((h["status"], h["as_of"]), ("ok", at(10000)))
        self.assertEqual([s["source"] for s in h["sources"]], ["zerodha", "groww", "upstox", "dhan"])
        self.assertEqual({s["state"] for s in h["sources"]}, {"connected"})
        caps = self.ok("capabilities")
        self.assertEqual((caps["reads"], caps["writes"]), (["events", "snapshot", "health"], []))
        self.assertEqual(caps["native"]["products"], {"zerodha": "full", "groww": "ltp", "upstox": "ltpc", "dhan": "ticker"})
        self.assertEqual(caps["native"]["two_sided_sources"], ["zerodha"])

    def test_events_page_is_canonical_events_from_the_native_stream(self):
        page = self.ok("events", {"after": 0, "limit": 10})
        self.assertEqual((len(page["events"]), page["next"], page["end"]), (10, 10, False))
        first_scenario = self.model.accepted[0]
        for ev in page["events"]:
            self.assertValid("platform.event/v1", ev)
            self.assertEqual(ev["source"]["component"], C)
            self.assertEqual(ev["source"]["native_schema"], "mda.market_event/v1")
            self.assertTrue(ev["event_id"].startswith("evt_mda_"))
            for k in ("bid_paise", "ask_paise", "bid_qty", "ask_qty", "last_paise"):
                self.assertTrue(ev["payload"][k] is None or type(ev["payload"][k]) is int, (k, ev["payload"][k]))
        first = page["events"][0]
        self.assertEqual((first["source"]["broker"], first["received_at"], first["occurred_at"]),
                         (first_scenario["source"]["broker"], first_scenario["received_at"], first_scenario["occurred_at"]))
        self.assertEqual(first["payload"], {k: v for k, v in first_scenario["payload"].items() if k != "scenario_fault"})

    def test_snapshot_is_a_valid_market_snapshot_with_exact_units(self):
        as_of = at(5500)
        res = self.snap(NSE_FIXCO, as_of)
        snap = res["snapshot"]
        self.assertValid("platform.market_snapshot/v1", snap)
        self.assertEqual((snap["listing_id"], snap["as_of"], snap["mode"], snap["data_rights"]), (NSE_FIXCO, as_of, "fixture", "synthetic"))
        want = self.model.latest("zerodha", NSE_FIXCO, as_of)
        z = by_source(snap)["zerodha"]
        self.assertEqual({k: z[k] for k in ("bid_paise", "ask_paise", "bid_qty", "ask_qty", "last_paise")},
                         {k: want["payload"][k] for k in ("bid_paise", "ask_paise", "bid_qty", "ask_qty", "last_paise")})
        self.assertEqual((z["source_time"], z["received_at"], z["exchange_sequence"]), (want["occurred_at"], want["received_at"], None))
        self.assertEqual((z["age_ms"], z["quality"]), (ms_between(as_of, want["occurred_at"]), "fresh"))
        self.assertEqual(res["native"]["instrument"], "NSE:CASH:FIXCO")
        self.assertEqual(self.snap(NSE_FIXCO, as_of)["snapshot"]["snapshot_id"], snap["snapshot_id"])      # deterministic


class ScenarioTest(Base):
    def test_native_stream_carries_every_accepted_scenario_quote_with_exact_prices(self):
        events = self.all_events()
        quotes = [e for e in events if e["event_type"] == "quote.observed"]
        key = lambda e: (e["source"]["broker"], e["payload"]["listing_id"], e["received_at"])  # noqa: E731
        want = {key(e): e for e in self.model.accepted}
        self.assertEqual(len(want), len(self.model.accepted))
        self.assertEqual(sorted(key(e) for e in quotes), sorted(want))
        self.assertEqual(len(quotes), len(self.model.observed) - sum(self.model.late.values()))
        lost = collections.Counter()
        for got in quotes:
            sc = want[key(got)]
            self.assertEqual(got["payload"]["last_paise"], sc["payload"]["last_paise"], key(got))
            self.assertEqual(got["occurred_at"], sc["occurred_at"], key(got))
            sides = {k: got["payload"][k] for k in ("bid_paise", "ask_paise", "bid_qty", "ask_qty")}
            if got["source"]["broker"] == "zerodha":        # Kite 'full' carries both sides and their sizes
                self.assertEqual(sides, {k: sc["payload"][k] for k in sides}, key(got))
            else:                                           # LTP-only wire formats: the sides are lost, as null
                self.assertEqual(sides, dict.fromkeys(sides), key(got))
                lost[got["source"]["broker"]] += sc["payload"]["bid_paise"] is not None
        self.assertEqual(dict(lost), {"groww": 540, "upstox": 480, "dhan": 540 - self.model.late["dhan"]})
        received = [lib.parse_utc(e["received_at"]) for e in events]
        self.assertEqual(received, sorted(received))

    def test_cursor_is_dense_and_resumable(self):
        whole = self.ok("events", {"after": 0, "limit": 5000})
        total = len(self.model.accepted) + len(self.model.gaps)
        self.assertEqual((len(whole["events"]), whole["next"], whole["end"], whole["total"]), (total, total, True, total))
        self.assertEqual(len({e["event_id"] for e in whole["events"]}), total)
        pages, after, hops = [], 0, 0
        while True:
            page = self.ok("events", {"after": after, "limit": 777})
            self.assertEqual(page["next"], after + len(page["events"]))
            pages += page["events"]
            after, hops = page["next"], hops + 1
            if page["end"]:
                break
        self.assertEqual(hops, -(-total // 777))
        self.assertEqual(pages, whole["events"])
        mid = self.ok("events", {"after": 1234, "limit": 3})
        self.assertEqual(mid["events"], whole["events"][1234:1237])
        tail = self.ok("events", {"after": total, "limit": 10})
        self.assertEqual((tail["events"], tail["next"], tail["end"]), ([], total, True))

    def test_snapshots_equal_scenario_values_per_source_and_listing_at_several_instants(self):
        end = self.ok("health")["native"]["replay_as_of"]
        checked = 0
        for as_of in (at(5500), at(25000), at(50000), at(75250), end):
            cut = lib.parse_utc(as_of)
            for listing in self.model.listings:
                quotes = by_source(self.snap(listing, as_of)["snapshot"])
                for source in ("zerodha", "groww", "upstox", "dhan"):
                    want = self.model.latest(source, listing, as_of)
                    self.assertIsNotNone(want)
                    got = quotes[source]
                    ctx = (as_of, listing, source)
                    self.assertEqual((got["last_paise"], got["source_time"], got["received_at"]),
                                     (want["payload"]["last_paise"], want["occurred_at"], want["received_at"]), ctx)
                    self.assertLessEqual(lib.parse_utc(got["received_at"]), cut, ctx)
                    self.assertEqual(got["age_ms"], ms_between(as_of, want["occurred_at"]), ctx)
                    if source == "zerodha":
                        self.assertEqual((got["bid_paise"], got["ask_paise"], got["bid_qty"], got["ask_qty"]),
                                         tuple(want["payload"][k] for k in ("bid_paise", "ask_paise", "bid_qty", "ask_qty")), ctx)
                    checked += 1
        self.assertEqual(checked, 5 * 6 * 4)

    def test_snapshot_never_contains_data_received_after_as_of(self):
        nxt = self.model.second("zerodha", NSE_FIXCO, 12)
        prev = self.model.second("zerodha", NSE_FIXCO, 11)
        just_before = lib.format_utc(lib.parse_utc(nxt["received_at"]) - datetime.timedelta(milliseconds=1), millis=True)
        z = by_source(self.snap(NSE_FIXCO, just_before)["snapshot"])["zerodha"]
        self.assertEqual((z["received_at"], z["last_paise"], z["bid_paise"]), (prev["received_at"], prev["payload"]["last_paise"], prev["payload"]["bid_paise"]))
        z = by_source(self.snap(NSE_FIXCO, nxt["received_at"])["snapshot"])["zerodha"]
        self.assertEqual((z["received_at"], z["last_paise"]), (nxt["received_at"], nxt["payload"]["last_paise"]))
        # before the first receipt of the session nothing is known, and nothing is invented
        self.assertEqual(self.snap(NSE_FIXCO, START)["snapshot"]["quotes"], [])
        first = min(lib.parse_utc(e["received_at"]) for e in self.model.observed if e["payload"]["listing_id"] == NSE_FIXCO)
        only = self.snap(NSE_FIXCO, lib.format_utc(first, millis=True))["snapshot"]["quotes"]
        self.assertEqual([q["received_at"] for q in only], [lib.format_utc(first, millis=True)])

    def test_upstox_disconnect_gap_comes_from_the_component(self):  # stream_gap
        events = self.all_events()
        gaps = [e for e in events if e["event_type"] == "quote.gap"]
        self.assertEqual(sorted((e["source"]["broker"], e["payload"]["listing_id"], e["received_at"], e["payload"]["reason"]) for e in gaps),
                         sorted((e["source"]["broker"], e["payload"]["listing_id"], e["received_at"], e["payload"]["reason"]) for e in self.model.gaps))
        self.assertEqual(len({e["payload"]["native_gap_id"] for e in gaps}), 1)     # natively one source-wide gap
        for g in gaps:
            self.assertValid("platform.event/v1", g)
            self.assertEqual((g["source"]["native_schema"], g["occurred_at"], g["payload"]["scope"]), ("mda.feed_gap/v1", None, "source"))
            self.assertIsNone(g["payload"]["expected_resume_after_ms"])              # the component does not predict a resume
        gap_at = self.model.gaps[0]["received_at"]
        self.assertEqual(gap_at, at(20060))
        inside = [e for e in events if e["event_type"] == "quote.observed" and e["source"]["broker"] == "upstox"
                  and lib.parse_utc(at(20000)) <= lib.parse_utc(e["received_at"]) < lib.parse_utc(at(30000))]
        self.assertEqual(inside, [])
        before = self.model.second("upstox", NSE_FIXCO, 19)
        res = self.snap(NSE_FIXCO, at(25000))
        quotes = by_source(res["snapshot"])
        self.assertEqual((quotes["upstox"]["quality"], quotes["upstox"]["last_paise"], quotes["upstox"]["source_time"]),
                         ("gap", before["payload"]["last_paise"], before["occurred_at"]))
        self.assertEqual(res["native"]["disconnected_sources"], ["upstox"])
        self.assertEqual(quotes["zerodha"]["quality"], "fresh")
        self.assertEqual(by_source(self.snap(NSE_FIXCO, at(20059))["snapshot"])["upstox"]["quality"], "missing_side")   # 1 ms before the gap
        resumed = self.model.second("upstox", NSE_FIXCO, 30)
        after = by_source(self.snap(NSE_FIXCO, at(31000))["snapshot"])["upstox"]
        self.assertEqual((after["quality"], after["last_paise"], after["received_at"]),
                         ("missing_side", resumed["payload"]["last_paise"], resumed["received_at"]))
        h = self.ok("health", {"as_of": at(25000)})
        up = [s for s in h["sources"] if s["source"] == "upstox"][0]
        self.assertEqual((h["status"], up["state"], [(g["reason"], g["at"], g["open"]) for g in up["gaps"]]),
                         ("degraded", "disconnected", [("disconnect", at(20060), True)]))
        up = [s for s in self.ok("health", {"as_of": at(31000)})["sources"] if s["source"] == "upstox"][0]
        self.assertEqual((up["state"], [g["open"] for g in up["gaps"]]), ("connected", [False]))
        self.assertEqual(h["native"]["sources"]["upstox"]["open_attempts"], 2)
        self.assertEqual(h["native"]["metrics"]["upstox"]["gaps"], 1)

    def test_groww_missing_ask_is_null_never_zero(self):  # missing_ask
        sc = self.model.second("groww", STEEL, 6)
        self.assertEqual((sc["payload"]["ask_paise"], sc["payload"].get("scenario_fault")), (None, "missing_ask"))
        g = by_source(self.snap(STEEL, at(6500))["snapshot"])["groww"]
        self.assertIsNone(g["ask_paise"])
        self.assertIsNone(g["ask_qty"])
        self.assertEqual((g["last_paise"], g["quality"], g["received_at"]), (sc["payload"]["last_paise"], "missing_side", sc["received_at"]))
        # Real behaviour, not hidden: groww's LTP wire format has no bid or ask at all, so the bid the scenario
        # does have is lost too, and the ask stays null after the scenario fault has ended.
        self.assertIsNotNone(sc["payload"]["bid_paise"])
        self.assertIsNone(g["bid_paise"])
        later_sc = self.model.second("groww", STEEL, 9)
        later = by_source(self.snap(STEEL, at(9500))["snapshot"])["groww"]
        self.assertIsNotNone(later_sc["payload"]["ask_paise"])
        self.assertEqual((later["ask_paise"], later["quality"], later["last_paise"]), (None, "missing_side", later_sc["payload"]["last_paise"]))
        # zerodha on the same listing at the same instant keeps both sides
        z_sc = self.model.second("zerodha", STEEL, 6)
        z = by_source(self.snap(STEEL, at(6500))["snapshot"])["zerodha"]
        self.assertEqual((z["bid_paise"], z["ask_paise"], z["quality"]), (z_sc["payload"]["bid_paise"], z_sc["payload"]["ask_paise"], "fresh"))

    def test_delayed_dhan_source_time_is_stale_by_age(self):  # delayed_quote
        delayed = self.model.second("dhan", BSE_FIXCO, 40)
        self.assertEqual((delayed["payload"].get("scenario_fault"), ms_between(delayed["received_at"], delayed["occurred_at"]) // 1000), ("delayed", 45))
        last_in_order = self.model.second("dhan", BSE_FIXCO, 39)
        d = by_source(self.snap(BSE_FIXCO, at(50000))["snapshot"])["dhan"]
        # The component refuses updates whose source time is older than the one it holds (out_of_order),
        # so the last in-order quote is kept and ages past the freshness limit.
        self.assertEqual((d["source_time"], d["last_paise"], d["received_at"]),
                         (last_in_order["occurred_at"], last_in_order["payload"]["last_paise"], last_in_order["received_at"]))
        self.assertEqual((d["age_ms"], d["quality"]), (11000, "stale"))
        self.assertGreater(d["age_ms"], FRESH_MS)
        still_fresh = by_source(self.snap(BSE_FIXCO, at(44000))["snapshot"])["dhan"]
        self.assertEqual((still_fresh["age_ms"], still_fresh["quality"]), (5000, "missing_side"))      # exactly at the limit is not stale
        self.assertEqual(by_source(self.snap(BSE_FIXCO, at(44001))["snapshot"])["dhan"]["quality"], "stale")
        # once the delayed feed's source time passes the held one it is accepted again, 45 s old
        late = self.model.second("dhan", BSE_FIXCO, 88)
        d = by_source(self.snap(BSE_FIXCO, at(88900))["snapshot"])["dhan"]
        self.assertEqual((d["source_time"], d["last_paise"], d["quality"]), (late["occurred_at"], late["payload"]["last_paise"], "stale"))
        self.assertEqual(d["age_ms"], 88900 - 43000)
        # the other dhan listing is unaffected at the same instant
        self.assertEqual(by_source(self.snap(NSE_FIXCO, at(50000))["snapshot"])["dhan"]["quality"], "missing_side")
        h = self.ok("health", {"as_of": at(50000)})
        dh = [s for s in h["sources"] if s["source"] == "dhan"][0]
        self.assertEqual((h["status"], dh["state"], dh["stale_listings"]), ("degraded", "connected", [BSE_FIXCO]))
        self.assertEqual(self.model.late["dhan"], 44)
        self.assertEqual(h["native"]["metrics"]["dhan"]["out_of_order"], self.model.late["dhan"])

    def test_duplicated_zerodha_event_is_published_once(self):  # duplicate_event
        ids = collections.Counter(e["event_id"] for e in self.model.observed)
        dup_id = [k for k, n in ids.items() if n == 2]
        self.assertEqual(len(dup_id), 1)
        dup = [e for e in self.model.observed if e["event_id"] == dup_id[0]][0]
        self.assertEqual((dup["source"]["broker"], dup["payload"]["listing_id"]), ("zerodha", NSE_FIXCO))
        same = [e for e in self.all_events() if e["event_type"] == "quote.observed" and e["source"]["broker"] == "zerodha"
                and e["payload"]["listing_id"] == NSE_FIXCO and e["received_at"] == dup["received_at"]]
        self.assertEqual(len(same), 1)
        self.assertEqual(same[0]["payload"]["last_paise"], dup["payload"]["last_paise"])
        metrics = self.ok("health")["native"]["metrics"]["zerodha"]
        zerodha_lines = sum(1 for e in self.model.observed if e["source"]["broker"] == "zerodha")
        self.assertEqual((metrics["frames"], metrics["snapshots_applied"], metrics["out_of_order"]), (zerodha_lines, zerodha_lines - 1, 1))

    def test_end_of_replay_states_agree_with_the_component(self):
        h = self.ok("health")
        end = h["native"]["replay_as_of"]
        self.assertEqual((h["as_of"], h["status"], h["native"]["end_of_replay_health"]), (end, "degraded", "degraded"))
        seen = collections.Counter()
        for listing in self.model.listings:
            res = self.snap(listing, end)
            states = res["native"]["end_of_replay_states"]
            self.assertEqual(sorted(states), ["dhan", "groww", "upstox", "zerodha"])
            for source, q in by_source(res["snapshot"]).items():
                native = states[source]
                self.assertEqual(native["observation_age_ms"], q["age_ms"], (listing, source))
                self.assertEqual(native["state"], "stale_input" if q["quality"] == "stale" else "fresh", (listing, source))
                self.assertEqual("evt_mda_" + native["event_id"], "evt_mda_" + res["native"]["event_ids"][source])
                seen[native["state"]] += 1
        self.assertEqual(dict(seen), {"fresh": 23, "stale_input": 1})
        self.assertIsNone(self.snap(NSE_FIXCO, at(50000))["native"]["end_of_replay_states"])

    def test_projection_is_idempotent_and_selftest_reproduces_the_stream(self):
        first, again = self.ok("project"), self.ok("project")
        self.assertEqual(first["input_files"], again["input_files"])
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(first["instrument_to_listing"]["BSE:CASH:FIXCO"], BSE_FIXCO)
        self.assertEqual(first["wire_losses"]["groww"], {"quotes": 540, "bid_dropped": 540, "ask_dropped": 537, "bid_qty_dropped": 540, "ask_qty_dropped": 537})
        self.assertEqual(first["wire_losses"]["zerodha"], {"quotes": 541, "bid_dropped": 0, "ask_dropped": 0, "bid_qty_dropped": 0, "ask_qty_dropped": 0})
        st = self.ok("selftest")
        self.assertEqual((st["reproduced"], st["native_events"], st["events"]), (True, len(self.model.accepted), len(self.model.accepted) + 6))


class ErrorPathTest(Base):
    def _private_run(self, mutate) -> str:
        """A private copy of the projected run dir with its stored native stream edited by `mutate(lines) -> rehash?`."""
        tmp = tempfile.mkdtemp(prefix="iatp-mda-")
        self.addCleanup(shutil.rmtree, tmp, True)
        dst = pathlib.Path(tmp) / C
        shutil.copytree(lib.run_dir(C), dst)
        stream = dst / "native" / "stream.jsonl"
        lines = stream.read_text("utf-8").splitlines()
        rehash = mutate(lines)
        stream.write_text("\n".join(lines) + "\n")
        if rehash:
            proj = json.loads((dst / "projection.json").read_text())
            proj["input_files"]["native/stream.jsonl"] = hashlib.sha256(stream.read_bytes()).hexdigest()
            (dst / "projection.json").write_text(json.dumps(proj))
        return tmp

    def test_invalid_requests_are_rejected(self):
        self.err("events", {"after": -1}, "INVALID_INPUT")
        self.err("events", {"after": 999999}, "INVALID_INPUT")
        self.err("events", {"after": 0, "limit": 0}, "INVALID_INPUT")
        self.err("events", {"after": "0"}, "INVALID_INPUT")
        self.err("events", {"after": 0, "source": "zerodha"}, "INVALID_INPUT")
        self.err("snapshot", {"listing_id": NSE_FIXCO}, "INVALID_INPUT")                       # never defaults to now
        self.err("snapshot", {"listing_id": NSE_FIXCO, "as_of": "2026-11-27T09:15:10+05:30"}, "INVALID_INPUT")
        self.err("snapshot", {"as_of": at(1000)}, "INVALID_INPUT")
        self.err("snapshot", {"listing_id": "fixture:NSE:CASH:EQ:NOSUCH", "as_of": at(1000)}, "NOT_FOUND")
        self.err("health", {"as_of": "yesterday"}, "INVALID_INPUT")

    def test_file_writing_native_report_command_is_not_reachable(self):
        self.err("report", {"path": "/tmp/x.json"}, "UNSUPPORTED")
        self.assertNotIn("report", json.loads((pathlib.Path(__file__).parent / "adapter.json").read_text())["ops"])

    def test_non_fixture_mode_is_refused_and_native_denial_is_surfaced(self):
        self.err("snapshot", {"listing_id": NSE_FIXCO, "as_of": at(1000)}, "DENIED", env={"TRADING_MODE": "live"})
        self.err("events", {}, "DENIED", env={"TRADING_MODE": "sandbox"})
        # paper passes the adapter's own gate; the component itself only accepts fixture and says so
        native = self.err("health", {}, "DENIED", env={"TRADING_MODE": "paper"})["native"]
        self.assertEqual((native["native_code"], native["native_status"], native["native"]["status"]), ("permission_denied", 1, "failed"))
        self.assertEqual(self.err("selftest", {}, "DENIED", env={"TRADING_MODE": "paper"})["native"]["native_code"], "permission_denied")

    def test_unprojected_run_dir_is_unavailable(self):
        tmp = tempfile.mkdtemp(prefix="iatp-mda-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.err("events", {}, "UNAVAILABLE", env={"IATP_RUN_DIR": tmp})
        self.err("snapshot", {"listing_id": NSE_FIXCO, "as_of": at(1000)}, "UNAVAILABLE", env={"IATP_RUN_DIR": tmp})

    def test_altered_native_output_is_detected(self):
        def bump_price(lines):
            ev = json.loads(lines[0])
            ev["last_paise"] += 5
            lines[0] = json.dumps(ev)
        tmp = self._private_run(bump_price)
        self.err("events", {}, "CONFLICT", env={"IATP_RUN_DIR": tmp})
        self.err("snapshot", {"listing_id": NSE_FIXCO, "as_of": at(1000)}, "CONFLICT", env={"IATP_RUN_DIR": tmp})
        self.err("selftest", {}, "CONFLICT", env={"IATP_RUN_DIR": tmp})

    def test_unexpected_native_schema_or_identity_is_a_contract_mismatch(self):
        def other_schema(lines):
            ev = json.loads(lines[3])
            ev["schema_version"] = "mda.market_event/v2"
            lines[3] = json.dumps(ev)
            return True
        self.err("events", {}, "CONTRACT_MISMATCH", env={"IATP_RUN_DIR": self._private_run(other_schema)})

        def unknown_instrument(lines):
            ev = json.loads(lines[0])
            ev["instrument"] = "NSE:CASH:RELIANCE"
            lines[0] = json.dumps(ev)
            return True
        err = self.err("events", {"limit": 1}, "CONTRACT_MISMATCH", env={"IATP_RUN_DIR": self._private_run(unknown_instrument)})
        self.assertEqual(err["native"]["instrument"], "NSE:CASH:RELIANCE")

        def float_price(lines):
            lines[0] = lines[0].replace('"last_paise":', '"last_paise":0.5,"x":', 1)
            return True
        self.err("events", {}, "CONTRACT_MISMATCH", env={"IATP_RUN_DIR": self._private_run(float_price)})

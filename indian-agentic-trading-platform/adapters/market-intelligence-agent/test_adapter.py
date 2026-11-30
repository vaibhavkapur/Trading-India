import datetime
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "market-intelligence-agent"
T0 = "2026-11-27T03:45:00Z"
DAY = datetime.timedelta(hours=24)


def expected(sc, as_of: str):
    """Bulletins the brief must contain (24 h window ending at as_of, newest first) and per-source coverage, worked out from research.json."""
    now = lib.parse_utc(as_of)
    bulletins = sc.json("research.json")["bulletins"]
    visible = sorted((b for b in bulletins if now - DAY < lib.parse_utc(b["published_at"]) <= now), key=lambda b: b["published_at"], reverse=True)
    coverage = {}
    for name in {b["source"] for b in bulletins}:
        seen = [lib.parse_utc(b["published_at"]) for b in bulletins if b["source"] == name and lib.parse_utc(b["published_at"]) <= now]
        coverage[name] = "source_unavailable" if not seen else ("ok" if now - max(seen) <= DAY else "stale_input")
    return visible, coverage


class Base(AdapterTestCase):
    component = C

    def brief(self, **req):
        return self.ok("brief", req)


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.market-intelligence-agent/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["mode"], h["native"]["counts"]["sources_expected"]), ("ok", "fixture", 3))
        caps = self.ok("capabilities")
        self.assertEqual((caps["reads"], caps["writes"]), (["brief"], []))
        self.assertIs(caps["native"]["contradiction_detection"], False)
        self.assertIs(caps["native"]["symbol_resolution"], False)

    def test_brief_is_a_valid_research_artifact_in_a_job_result(self):
        r = self.brief(as_of=T0)
        self.assertEqual(sorted(r), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(r["research_only"], True)
        self.assertEqual(r["manifest"]["result_hash"], lib.canon.hash_value(r["result"]))
        self.assertEqual(r["manifest"]["temporal_splits"], [{"name": "look_back_window", "start": "2026-11-26T03:45:00Z", "end": T0}])
        a = r["result"]["artifact"]
        self.assertValid("platform.research_artifact/v1", a)
        self.assertEqual((a["mode"], a["kind"], a["subject"], a["as_of"], a["data_rights"]), ("fixture", "market_brief", "market", T0, "synthetic"))
        for c in a["claims"]:
            self.assertIn(c["classification"], ("fact", "opinion", "hypothetical"))
            self.assertTrue(c["evidence_id"] and c["source_passage"] and c["source_revision"] and c["published_at"])
        for row in r["result"]["native"]["coverage"]:
            self.assertTrue(row["age_seconds"] is None or isinstance(row["age_seconds"], str))
        text = " ".join(r["limitations"])
        self.assertIn("No contradiction detection", text)
        self.assertIn("No symbol, ISIN or issuer resolution", text)

    def test_same_request_twice_is_identical(self):
        a, b = self.brief(as_of=T0), self.brief(as_of=T0)
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["result"], b["result"])


class ScenarioTest(Base):
    def check(self, as_of: str):
        sc = self.scenario()
        visible, coverage = expected(sc, as_of)
        res = self.brief(as_of=as_of)["result"]
        a = res["artifact"]
        self.assertEqual([c["evidence_id"] for c in a["claims"]], [b["bulletin_id"] for b in visible])
        for c, b in zip(a["claims"], visible):                       # each headline carries its passage, verbatim
            self.assertEqual((c["claim"], c["source_passage"], c["published_at"], c["source_revision"], c["classification"]),
                             (b["headline"], b["passage"], b["published_at"], b["bulletin_id"] + "@1", "fact"))
        names = {row["source_id"]: row["status"] for row in res["native"]["coverage"]}
        proj = json.loads((lib.run_dir(C) / "projection.json").read_text())
        self.assertEqual({proj["sources"][sid]["name"]: st for sid, st in names.items()}, coverage)
        for name, st in coverage.items():
            matching = [w for w in a["warnings"] if name in w]
            self.assertEqual(len(matching), 0 if st == "ok" else 1, (name, a["warnings"]))
            if st != "ok":
                self.assertTrue(matching[0].startswith("coverage " + st + ":"), matching)
        self.assertEqual(res["native"]["status"], "complete" if set(coverage.values()) == {"ok"} else "partial")
        return a, visible, coverage

    def test_market_date_brief_excludes_the_bulletin_published_later(self):
        a, visible, coverage = self.check(T0)
        self.assertEqual([b["bulletin_id"] for b in visible], ["bul_steel_2026_11_26"])
        blob = json.dumps(a, ensure_ascii=False)
        self.assertNotIn("bul_late_2026_11_28", blob)
        self.assertNotIn("Weekend wrap", blob)
        self.assertNotIn("A recap published after", blob)
        # sources with no event in the window produce coverage warnings (one stale, one never seen yet)
        self.assertEqual(coverage, {"Synthetic Commodities Wire": "ok", "Synthetic Monetary Bulletin": "stale_input",
                                    "Synthetic Markets Daily": "source_unavailable"})
        self.assertEqual(len(a["warnings"]), 2)
        self.assertTrue(any("projected as fact" in s for s in a["assumptions"]))
        late_day = self.check("2026-11-27T18:29:59Z")[0]
        self.assertNotIn("bul_late_2026_11_28", json.dumps(late_day))

    def test_window_is_twenty_four_hours_ending_at_as_of(self):
        _, visible, coverage = self.check("2026-11-26T07:45:00Z")
        self.assertEqual([b["bulletin_id"] for b in visible], ["bul_steel_2026_11_26", "bul_rates_2026_11_25"])
        self.assertEqual(coverage["Synthetic Monetary Bulletin"], "ok")
        _, visible, _ = self.check("2026-11-26T08:00:00Z")           # exactly 24 h after the rates bulletin: outside (window is open at the start)
        self.assertEqual([b["bulletin_id"] for b in visible], ["bul_steel_2026_11_26"])
        _, visible, _ = self.check("2026-11-26T07:29:59Z")           # one second before the steel bulletin
        self.assertEqual([b["bulletin_id"] for b in visible], ["bul_rates_2026_11_25"])
        a, visible, coverage = self.check("2026-11-28T05:00:00Z")    # at its publication instant the late bulletin appears
        self.assertEqual([b["bulletin_id"] for b in visible], ["bul_late_2026_11_28"])
        self.assertEqual(coverage["Synthetic Commodities Wire"], "stale_input")
        a, visible, _ = self.check("2026-11-20T00:00:00Z")           # before any bulletin: nothing, and every source is flagged
        self.assertEqual((visible, len(a["warnings"])), ([], 3))

    def test_projection_hashes_each_passage_and_is_idempotent(self):
        sc = self.scenario()
        proj = self.ok("project")
        for b in sc.json("research.json")["bulletins"]:
            m = proj["evidence"][b["bulletin_id"]]
            self.assertEqual(m["passage_sha256"], "sha256:" + hashlib.sha256(b["passage"].encode()).hexdigest())
            self.assertEqual((m["published_at"], m["kind"], m["kind_from_scenario"]), (b["published_at"], "fact", False))
        self.assertEqual(proj["scenario_manifest_hash"], sc.manifest_hash)
        self.assertEqual(self.ok("project")["input_files"], proj["input_files"])

    def test_watch_has_no_symbol_resolution(self):
        a = self.brief(as_of=T0, watch=["fixco"])["result"]["artifact"]
        self.assertEqual(a["claims"], [])                            # bulletins carry no instrument tags
        self.assertEqual(a["subject"], "watch:fixco")
        self.assertEqual(len(a["unsupported_fields"]), 1)
        self.assertTrue(a["unsupported_fields"][0].startswith("watch:fixco (no instrument tags"))
        gaps = " ".join(json.loads((pathlib.Path(__file__).parent / "adapter.json").read_text())["known_gaps"])
        self.assertIn("No contradiction detection", gaps)
        self.assertIn("No symbol, ISIN or issuer resolution", gaps)


class ErrorPathTest(Base):
    def test_native_rejection_is_surfaced_with_its_code(self):
        e = self.err("brief", {"as_of": T0, "watch": ["NSE:FIXCO"]}, "INVALID_INPUT")   # not a native instrument token
        self.assertEqual((e["native"]["native_code"], e["native"]["field"], e["native"]["exit_status"]), ("invalid_input", "watchlist", 2))

    def test_invalid_requests(self):
        self.err("brief", {}, "INVALID_INPUT")                                         # as_of never defaults to now
        self.err("brief", {"as_of": "2026-11-27T09:15:00+05:30"}, "INVALID_INPUT")
        self.err("brief", {"as_of": T0, "watch": "fixco"}, "INVALID_INPUT")
        self.err("brief", {"as_of": T0, "snapshot": "abc"}, "INVALID_INPUT")
        self.err("brief", {"as_of": T0, "format": "text"}, "INVALID_INPUT")

    def test_no_scheduler_path_and_no_other_mode(self):
        self.err("brief", {"as_of": T0}, "DENIED", env={"TRADING_MODE": "live_read_only"})
        for op in ("tick", "replay", "status", "start", "order"):
            self.err(op, {}, "UNSUPPORTED")
        # no store survives a call (editions are cached per store natively; the adapter never reuses one)
        work = lib.run_dir(C) / "work"
        self.assertEqual([p.name for p in work.iterdir()] if work.exists() else [], [])

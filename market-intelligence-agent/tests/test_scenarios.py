import json
import shutil
import tempfile
import unittest
from pathlib import Path

from market_intelligence.brief import render
from tests.support import FEEDS, edition, load


class BriefScenarios(unittest.TestCase):
    def setUp(self):
        self.brief = edition()

    def test_duplicate_story_appears_once_with_both_citations(self):
        earnings = [c for c in self.brief["claims"] if c["category"] == "earnings"]
        self.assertEqual(len(earnings), 1)
        self.assertEqual([e["source_id"] for e in earnings[0]["citations"]], ["issuer", "desk"])
        self.assertEqual(self.brief["counts"]["duplicates_collapsed"], 1)

    def test_future_release_and_late_arrival_excluded(self):
        raw = json.dumps(self.brief)
        self.assertNotIn("2.30 percent", raw)
        self.assertNotIn("eight respondents", raw)
        self.assertEqual(self.brief["calendar"][0]["scheduled_for"], "2026-11-27T04:30:00.000000Z")
        tomorrow = edition("2026-11-27T17:00:00+05:30")
        self.assertEqual(len(tomorrow["claims"]), 2)
        self.assertIn("2.30 percent", json.dumps(tomorrow))
        self.assertIn("eight respondents", json.dumps(tomorrow))
        self.assertEqual(tomorrow["calendar"], [])

    def test_unverified_rumor_and_opinion(self):
        kinds = {c["kind"]: c["text"] for c in self.brief["claims"]}
        self.assertIn("may add a plant", kinds["unverified"])
        self.assertIn("analyst expects", kinds["opinion"])
        self.assertIn("Unverified\n  [sector]", render(self.brief))

    def test_missing_feed_warns_while_empty_healthy_feed_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            shutil.copytree(FEEDS, feeds, dirs_exist_ok=True)
            self.assertEqual(
                self.brief["coverage"]["warnings"], [{"source_id": "bse", "code": "source_unavailable"}]
            )
            feed = {
                "schema_version": 1,
                "source_id": "bse",
                "events": [],
                "checks": [{"at": "2026-11-26T16:00+05:30", "status": "ok"}],
            }
            (feeds / "bse.json").write_text(json.dumps(feed))
            self.assertEqual(edition(feeds=feeds)["status"], "complete")

    def test_every_headline_has_exact_evidence_source_and_date(self):
        for claim in self.brief["claims"]:
            c = claim["citations"][0]
            self.assertEqual(claim["text"], c["quote"])
            self.assertLessEqual(c["published_at"], self.brief["as_of"])
            self.assertTrue(c["source_id"] and c["source_url"] and c["published_at"])
        self.assertEqual(
            {c["category"] for c in self.brief["claims"]},
            {"macro", "earnings", "sector", "corporate-actions"},
        )

    def test_watchlist_scopes_news_preserves_coverage(self):
        watch = edition(watch=["saffron-motors"])
        self.assertEqual(len(watch["claims"]), 3)
        self.assertEqual(watch["coverage"], self.brief["coverage"])
        self.assertNotEqual(watch["run_key"], self.brief["run_key"])
        empty = edition(watch=["other"])
        self.assertEqual(empty["claims"], [])
        self.assertEqual(empty["calendar"], [])

    def test_future_effective_embargo_and_ingestion_gate_at_exact_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            data = load(FEEDS / "issuer.json")
            event = data["events"][0]
            for field in ("event_time", "embargo_until", "ingested_at"):
                modified = {**event, field: "2026-11-26T18:00+05:30"}
                (path / "issuer.json").write_text(json.dumps({**data, "events": [modified]}))
                with self.subTest(field=field):
                    self.assertEqual(edition(feeds=path)["claims"], [])
                    self.assertEqual(len(edition("2026-11-26T18:00+05:30", feeds=path)["claims"]), 1)
                    self.assertEqual(edition("2026-11-27T18:00+05:30", feeds=path)["claims"], [])

    def test_future_poll_cannot_mask_outage_or_staleness(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            data = load(FEEDS / "rbi.json")
            for state, expected in (("ok", "stale_input"), ("unavailable", "source_unavailable")):
                data["checks"][0] = {"at": "2026-11-26T09:00+05:30", "status": state}
                (path / "rbi.json").write_text(json.dumps(data))
                item = next(s for s in edition(feeds=path)["coverage"]["sources"] if s["source_id"] == "rbi")
                self.assertEqual(item["status"], expected)

import copy
import json
import tempfile
import unittest
from pathlib import Path

from market_intelligence import rss
from market_intelligence.brief import classify
from market_intelligence.domain import BriefError, MarketEvent, digest, instant, stamp
from market_intelligence.fixtures import Registry
from tests.support import CONFIG, FEEDS, load


class Contracts(unittest.TestCase):
    def setUp(self):
        self.row = load(FEEDS / "issuer.json")["events"][0]

    def test_evidence_v1_round_trip(self):
        event = MarketEvent.parse(self.row, "issuer")
        self.assertEqual(event.schema_version, 1)
        self.assertEqual(
            event.evidence,
            {**self.row["evidence"], "published_at": stamp(instant(self.row["evidence"]["published_at"]))},
        )
        self.assertEqual(event.published_at, "2026-11-26T04:30:00.000000Z")

    def test_invalid_event_boundaries(self):
        for field, value in (
            ("schema_version", True),
            ("event_time", "2026-11-26T10:00"),
            ("observed_at", "2025-01-01T00:00Z"),
            ("ingested_at", None),
            ("tags", "macro"),
            ("instruments", [False]),
            ("kind", "guess"),
            ("origin_story", "abc/123"),
            ("scheduled_for", "2020-01-01T00:00Z"),
        ):
            with self.subTest(field=field), self.assertRaises(BriefError):
                MarketEvent.parse({**self.row, field: value}, "issuer")

    def test_evidence_permissions_versions_and_shape(self):
        for field, value, expected in (
            ("schema_version", 2, "invalid_input"),
            ("hash", "no", "invalid_input"),
            ("end", 7, "invalid_input"),
            ("kind", "table_cell", "missing_capability"),
            ("source_id", "rbi", "permission_denied"),
            ("source_url", "https://example.invalid", "permission_denied"),
        ):
            row = copy.deepcopy(self.row)
            row["evidence"][field] = value
            with self.subTest(field=field), self.assertRaises(BriefError) as ctx:
                MarketEvent.parse(row, "issuer")
            self.assertEqual(ctx.exception.code, expected)

    def test_rss_contract_and_unsupported_version(self):
        data = (FEEDS / "statistics.xml").read_bytes()
        result = rss.decode(data)
        self.assertEqual(len(result["events"]), 2)
        with self.assertRaises(BriefError) as ctx:
            rss.decode(data.replace(b'version="2.0"', b'version="3.0"'))
        self.assertEqual(ctx.exception.code, "missing_capability")

    def test_source_document_hash_and_span_are_verified(self):
        quote = self.row["evidence"]["quote"]
        self.row["document_text"] = "Report: " + quote
        evidence = self.row["evidence"]
        evidence.update(start=8, end=8 + len(quote), hash="sha256:" + digest(self.row["document_text"]))
        self.assertEqual(MarketEvent.parse(self.row, "issuer").evidence["quote"], quote)
        self.row["document_text"] += " altered"
        with self.assertRaises(BriefError) as ctx:
            MarketEvent.parse(self.row, "issuer")
        self.assertEqual(ctx.exception.field, "evidence_integrity")

    def test_fallback_preserves_numeric_sign(self):
        self.row["origin_story"] = None
        one = MarketEvent.parse(self.row, "issuer")
        self.row["evidence"]["quote"] = self.row["evidence"]["quote"].replace("12.40", "-2.40")
        self.row["evidence"]["hash"] = "sha256:" + digest(self.row["evidence"]["quote"])
        self.assertNotEqual(one.story_id, MarketEvent.parse(self.row, "issuer").story_id)

    def test_ambiguous_and_unknown_classification(self):
        for quote in ("No details supplied.", "Revenue and dividend reported."):
            self.assertEqual(classify({"tags": [], "evidence": {"quote": quote}}), ("unknown", None))
        self.assertEqual(
            classify({"tags": [], "evidence": {"quote": "Quarterly profit reported."}}), ("earnings", 0.75)
        )

    def test_permissions_and_capabilities_fail_closed(self):
        with self.assertRaises(BriefError) as ctx:
            Registry.load(CONFIG, "live_read_only")
        self.assertEqual(ctx.exception.code, "missing_capability")
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "config.json"
            for prop, val, code in (
                ("rights", None, "permission_denied"),
                ("capability", "write", "missing_capability"),
            ):
                config = load(CONFIG)
                config["sources"][0][prop] = val
                file.write_text(json.dumps(config))
                with self.assertRaises(BriefError) as ctx:
                    Registry.load(file, "fixture")
                self.assertEqual(ctx.exception.code, code)

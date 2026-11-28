import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from india_regime.adapter import fixture_mode, ingest
from india_regime.contracts import Config, RegimeError, RegimeProbability, read_json
from tests.common import sample, settings


class Contracts(unittest.TestCase):
    def test_unsupported_modes_and_sources(self):
        raw, _ = sample(sessions=3)
        for capability in ("orders", "live_quotes", "derivatives"):
            with self.assertRaises(RegimeError) as error:
                ingest(raw, capability)
            self.assertEqual(error.exception.code, "unsupported_capability")
        for mode in ("live", "paper", "", "sandbox"):
            with self.assertRaises(RegimeError) as error:
                fixture_mode(mode)
            self.assertEqual(error.exception.code, "permission_denied")
        with self.assertRaises(RegimeError):
            ingest({**raw, "source": "private"})

    def test_malformed_snapshots(self):
        raw, _ = sample(sessions=3)
        for key, value in (
            ("schema_version", "cash-panel.v2"),
            ("calendar", raw["calendar"][::-1]),
            ("bars", [raw["bars"][0]] * 2),
            ("members", ["NSE:SYN-X"] * 2),
        ):
            with self.subTest(key=key), self.assertRaises(RegimeError):
                ingest({**raw, key: value})
        for key, value in (
            ("cash_closes", {"unknown": 8}),
            ("index_close", False),
            ("index_open", 2.5),
            ("index_close", 0),
            ("ingested_at", "bad"),
            ("observed_at", raw["calendar"][0] + "T09:59:59Z"),
        ):
            with self.subTest(key=key), self.assertRaises(RegimeError):
                ingest({**raw, "bars": [{**raw["bars"][0], key: value}]})

    def test_unknown_values_and_exact_units(self):
        raw, _ = sample(sessions=3)
        raw["bars"][0]["cash_closes"].pop(raw["members"][0])
        p = ingest(json.loads(json.dumps(raw)))
        self.assertIsNone(p.bars[p.calendar[0]].cash_closes[0])
        self.assertIs(type(p.bars[p.calendar[0]].index_close), int)
        self.assertEqual(ingest({**raw, "bars": raw["bars"][::-1]}), p)

    def test_config_and_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg"
            with self.assertRaises(RegimeError) as error:
                read_json(path)
            self.assertEqual(error.exception.code, "source_unavailable")
            for content in ('{"a":null,"a":1}', "[]", "{}", "{"):
                path.write_text(content)
                with self.assertRaises(RegimeError):
                    Config.load(path)
        for k, v in (
            ("temperature", float("nan")),
            ("train_sessions", True),
            ("refit_every", 0),
            ("confidence_floor", 1.1),
        ):
            with self.subTest(k=k), self.assertRaises(RegimeError):
                replace(settings(), **{k: v})

    def test_probability_mass_and_abstention_invariants(self):
        p = RegimeProbability(
            "f",
            "m",
            "2024-01-01T10:05:00Z",
            "bull",
            "classified",
            {"bull": 0.7, "bear": 0.2, "range": 0.1},
        )
        for patch in (
            {"probabilities": None},
            {"probabilities": {"bull": 1}},
            {"label": "bear"},
            {"probabilities": {"bull": 1.3, "bear": -0.5, "range": 0.2}},
        ):
            with self.assertRaises(RegimeError):
                replace(p, **patch)

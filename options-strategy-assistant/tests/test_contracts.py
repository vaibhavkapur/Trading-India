import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from strategy_assistant.contracts import Code, Problem, ScenarioRequest, ScenarioResult
from strategy_assistant.fixtures import DEFAULT_FIXTURE, load_snapshot
from strategy_assistant.report import example
from strategy_assistant.service import analyze


class ContractTests(unittest.TestCase):
    def test_roundtrip(self):
        result = analyze(example("long-call"), load_snapshot())
        self.assertEqual(ScenarioResult.model_validate_json(result.model_dump_json()), result)

    def test_invalid_types_versions_quantities_and_extraneous_fields(self):
        request = example("long-call").model_dump(mode="json")
        leg = request["strategy"]["legs"][0]
        for change in (
            {"signed_lots": False},
            {"signed_lots": 0},
            {"signed_lots": "1"},
            {"signed_lots": 1001},
            {"strike_paise": -2},
            {"strike_paise": 100.5},
            {"expiry": 123},
            {"right": "FUT"},
            {"side": "BUY"},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                ScenarioRequest.model_validate(
                    {**request, "strategy": {**request["strategy"], "legs": [{**leg, **change}]}}
                )
        for change in (
            {"schema_version": "2"},
            {"text": "x"},
            {"strategy": None},
            {"as_of": False},
            {"strategy": {**request["strategy"], "legs": []}},
            {"as_of": "2026-11-23T04:30:01"},
        ):
            with self.assertRaises(ValidationError):
                ScenarioRequest.model_validate({**request, **change})

    def test_snapshot_ingestion_rejects_invalid_sources(self):
        original = json.loads(DEFAULT_FIXTURE.read_bytes())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            for change in (
                {"contracts": original["contracts"] * 2},
                {"schema_version": "2.0"},
                {"mode": "live"},
                {"observed_at": "2026-11-24T01:11:00Z"},
                {"ingested_at": "2026-11-21T01:11:00Z"},
                {"short_margin_bps": 0},
            ):
                path.write_text(json.dumps({**original, **change}))
                with self.assertRaises(Problem) as error:
                    load_snapshot(path)
                self.assertEqual(error.exception.code, Code.SOURCE)
            with self.assertRaises(Problem):
                load_snapshot(path.with_suffix(".missing"))

    def test_omitted_quote_and_volatility_are_unknown(self):
        source = json.loads(DEFAULT_FIXTURE.read_bytes())
        del source["contracts"][0]["iv_bps"]
        del source["contracts"][2]["premium_paise"]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "partial.json"
            path.write_text(json.dumps(source))
            snapshot = load_snapshot(path)
            self.assertIsNone(analyze(example("spread"), snapshot).greeks)
            self.assertIsNone(snapshot.contracts[2].premium_paise)

    def test_fixture_mode_required(self):
        with (
            patch.dict("os.environ", {"TRADING_MODE": "live_read_only"}),
            self.assertRaises(Problem) as error,
        ):
            load_snapshot()
        self.assertEqual(error.exception.code, Code.PERMISSION)

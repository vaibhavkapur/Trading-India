from support import FixtureCase

from options_backtest.domain import stamp
from options_backtest.inputs import read


class BoundaryTests(FixtureCase):
    def test_version_and_duplicate_json_keys(self):
        path = self.root / "input.json"
        for body, code in [
            ('{"schema_version":2}', "MISSING_CAPABILITY"),
            ('{"id":1,"id":2}', "INVALID_INPUT"),
            ('{"schema_version":true}', "MISSING_CAPABILITY"),
            ("[]", "INVALID_INPUT"),
        ]:
            with self.subTest(body=body):
                path.write_text(body)
                self.assertFault(code, lambda: read(path))

    def test_unavailable(self):
        self.assertFault("SOURCE_UNAVAILABLE", lambda: read(self.root / "missing"))

    def test_source_permission(self):
        self.market["mode"] = "live_read_only"
        self.assertFault("PERMISSION_DENIED", self.replay)

    def test_candle_provider(self):
        self.market["capabilities"] = ["contract_versions", "candles", "expiry_fixings"]
        self.assertFault("MISSING_CAPABILITY", self.replay)

    def test_invalid_quote(self):
        q = self.market["quotes"][0]
        for patch in [
            {"bid": q["ask"]},
            {"ask": -1},
            {"bid": True},
            {"ask": 10001},
            {"bid_lots": 1.5},
            {"ingested_at": "2000-01-01T00:00:00Z"},
            {"version_id": "missing"},
        ]:
            with self.subTest(patch=patch):
                self.market["quotes"][0] = {**q, **patch}
                self.assertFault("INVALID_INPUT", self.replay)

    def test_ambiguous_quote(self):
        self.market["quotes"].append({**self.market["quotes"][0], "id": "copy"})
        self.assertFault("INVALID_INPUT", self.replay)

    def test_timestamps(self):
        for value in [
            "2025-02-30T00:00:00Z",
            "2025-02-2T00:00:00Z",
            "2025-02-01",
            "2025-02-01T00:00:00+05:30",
        ]:
            self.assertFault("INVALID_INPUT", lambda value=value: stamp(value))

    def test_invalid_policy_and_settlement(self):
        self.config["strategies"][0]["policy"] = "guess"
        self.assertFault("MISSING_CAPABILITY", self.replay)
        self.config["settlement"]["stock"] = "cash"
        self.assertFault("MISSING_CAPABILITY", self.replay)

    def test_duplicate_leg(self):
        self.config["intents"][0]["legs"] *= 2
        self.assertFault("INVALID_INPUT", self.replay)

    def test_overlapping_episodes(self):
        self.config["intents"][1]["decision_at"] = self.config["intents"][0]["expiry"]
        self.assertFault("INVALID_INPUT", self.replay)

    def test_programmatic_boundary_checks_schema_and_storage_range(self):
        self.config["schema_version"] = 2
        self.assertFault("MISSING_CAPABILITY", self.replay)
        self.config["schema_version"] = 1
        self.market["quotes"][0]["ask_lots"] = 2**63
        self.assertFault("INVALID_INPUT", self.replay)

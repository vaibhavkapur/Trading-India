import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from options_intel.domain import ROOT, Fault, load_bundle, parse_bundle, utc
from options_intel.reports import capabilities
from tests.helpers import fixture


class ContractTests(unittest.TestCase):
    def test_time_and_id_normalization(self):
        data = fixture()
        data["contracts"][0].update(right="C", strike="24200")
        bundle = parse_bundle(data)
        self.assertEqual(utc(bundle.current.as_of), "2026-11-26T05:30:00Z")
        self.assertEqual(
            next(iter(bundle.contracts.values())).id, "OPT:NIFTY:20261201:C:24200.0000"
        )

    def test_invalid_fields(self):
        for keys, value, code in [
            (["schema_version"], "v0", "unsupported_schema"),
            (["current", "schema_version"], 3, "unsupported_schema"),
            (["mode"], "live_read_only", "permission_denied"),
            (["universe"], "NSE:BANKNIFTY", "unsupported_capability"),
            (["contracts", 0, "expiry"], "2026-02-30", "invalid_input"),
            (["contracts", 0, "strike"], 2.5, "invalid_input"),
            (["contracts", 0, "strike"], "0", "invalid_input"),
            (["contracts", 0, "right"], "FUT", "invalid_input"),
            (["contracts", 0, "listed"], "2025-01-01", "invalid_input"),
            (["lot_history", 1, "from"], "2026-10-25", "invalid_input"),
            (["lot_history", 0, "lot"], True, "invalid_input"),
            (["current", "oi_unit"], "unknown", "invalid_input"),
            (["current", "quotes", 0, "oi"], -1, "invalid_input"),
            (["current", "quotes", 0, "bid_inr"], "NaN", "invalid_input"),
            (["current", "quotes", 0, "observed_at"], "2026-11-26T11:00:00", "invalid_input"),
            (["current", "quotes", 0, "ingested_at"], "2026-11-30T11:00:00Z", "invalid_input"),
            (["current", "quotes", 1, "key"], "FX-2026-12-01-24200-CE", "invalid_input"),
            (["current", "quotes", 0, "vendor"], {"unknown": "5"}, "invalid_input"),
            (["current", "quotes", 0, "key"], "unknown", "invalid_input"),
        ]:
            with self.subTest(keys=keys, value=value):
                data = fixture()
                node = data
                for key in keys[:-1]:
                    node = node[key]
                node[keys[-1]] = value
                with self.assertRaises(Fault) as caught:
                    parse_bundle(data)
                self.assertEqual(caught.exception.code, code)

    def test_fail_closed_mode_and_source(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "fixture.json"
            for mode, code in [
                ("live_read_only", "permission_denied"),
                ("fixture", "source_unavailable"),
            ]:
                with self.assertRaises(Fault) as caught:
                    load_bundle(p, mode)
                self.assertEqual(caught.exception.code, code)
            p.write_text("[")
            with self.assertRaises(Fault) as caught:
                load_bundle(p)
            self.assertEqual(caught.exception.code, "invalid_input")

    def test_fixture_reproduction_and_inventory(self):
        from scripts.generate_fixture import generate

        self.assertEqual(generate(), fixture())
        self.assertTrue((ROOT / "fixtures/nifty.json").is_file())
        inventory = capabilities()
        self.assertEqual(inventory["live_checks"], "unverified")
        self.assertEqual(
            {r["name"] for r in inventory["providers"]}, {"Zerodha", "Upstox", "Groww", "Dhan"}
        )
        self.assertEqual(inventory["runtime_provider"], "fixture-nse")

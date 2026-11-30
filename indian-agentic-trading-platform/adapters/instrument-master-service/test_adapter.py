import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase  # noqa: E402

C = "instrument-master-service"
DAY = "2026-11-27"


class ContractTest(AdapterTestCase):
    component = C

    def test_contract_version_and_health(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.instrument-master/v1")
        self.assertEqual(self.ok("health")["status"], "ok")
        self.assertEqual(self.ok("capabilities")["writes"], [])

    def test_resolved_listing_is_a_valid_instrument_ref_with_exact_units(self):
        nse = self.ok("resolve", {"listing_id": "fixture:NSE:CASH:EQ:FIXCO", "as_of": DAY})["instrument"]
        self.assertValid("platform.instrument_ref/v1", nse)
        self.assertEqual((nse["tick_paise"], nse["lot_size"], nse["isin"]), (5, 1, "INE000F01003"))
        bse = self.ok("resolve", {"symbol": "FIXCO", "exchange": "BSE", "as_of": DAY})["instrument"]
        self.assertEqual((bse["listing_id"], bse["series"], bse["tick_paise"], bse["lot_size"]), ("fixture:BSE:CASH:A:FIXCO", "A", 10, 5))
        self.assertEqual(sorted(t["broker"] for t in bse["broker_tokens"]), ["dhan", "groww", "upstox", "zerodha"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_every_scenario_listing_resolves_to_itself(self):
        for listing in self.scenario().listings(DAY):
            got = self.ok("resolve", {"listing_id": listing["listing_id"], "as_of": DAY})["instrument"]
            for k in ("listing_id", "isin", "exchange", "series", "symbol", "tick_paise", "lot_size"):
                self.assertEqual(got[k], listing[k], (listing["listing_id"], k))
            want = {t["broker"]: t["token"] for t in listing["broker_tokens"]}
            self.assertEqual({t["broker"]: t["token"] for t in got["broker_tokens"]}, want)

    def test_bare_symbol_on_two_venues_is_ambiguous(self):  # E02
        err = self.err("resolve", {"symbol": "FIXCO", "as_of": DAY}, "AMBIGUOUS")
        self.assertEqual(sorted(c["listing_id"] for c in err["native"]["candidates"]),
                         ["fixture:BSE:CASH:A:FIXCO", "fixture:NSE:CASH:EQ:FIXCO"])
        self.assertEqual(err["native"]["native_code"], "AMBIGUOUS_LOOKUP")

    def test_reassigned_broker_token_resolves_by_date(self):  # E03
        before = self.ok("resolve", {"broker": "zerodha", "token": "NSE:7001", "as_of": "2026-11-10"})["instrument"]
        after = self.ok("resolve", {"broker": "zerodha", "token": "NSE:7001", "as_of": DAY})["instrument"]
        self.assertEqual((before["symbol"], after["symbol"]), ("OLDDEMO", "DEMOTECH"))
        old_token = [t for t in before["broker_tokens"] if t["broker"] == "zerodha"][0]
        self.assertEqual(old_token["valid_to"], "2026-11-19")
        self.err("resolve", {"symbol": "OLDDEMO", "as_of": DAY}, "NOT_FOUND")

    def test_projection_is_idempotent(self):
        first = self.ok("project")
        again = self.ok("project")
        self.assertEqual(first["input_files"], again["input_files"])
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_unknown_symbol_and_pre_history_date(self):
        self.assertEqual(self.err("resolve", {"symbol": "NOSUCH", "as_of": DAY}, "NOT_FOUND")["native"]["native_code"], "NOT_FOUND")
        self.err("resolve", {"symbol": "FIXCO", "exchange": "NSE", "as_of": "2020-01-01"}, "NOT_FOUND")

    def test_invalid_requests_are_rejected_before_or_by_the_component(self):
        self.err("resolve", {"symbol": "FIXCO"}, "INVALID_INPUT")                       # no as_of: never defaults to today
        self.err("resolve", {"symbol": "FIXCO", "listing_id": "fixture:NSE:CASH:EQ:FIXCO", "as_of": DAY}, "INVALID_INPUT")
        native = self.err("resolve", {"symbol": "FIXCO", "exchange": "MCX", "as_of": DAY}, "UNSUPPORTED")
        self.assertEqual(native["native"]["native_code"], "UNSUPPORTED_CAPABILITY")     # native error surfaced, not masked
        bad_date = self.err("resolve", {"symbol": "FIXCO", "exchange": "NSE", "as_of": "2026-13-45"}, "INVALID_INPUT")
        self.assertEqual(bad_date["native"]["native_code"], "INVALID_INPUT")
        self.err("resolve", {"token": "NSE:7001", "as_of": DAY}, "INVALID_INPUT")
        self.err("no_such_op", {}, "UNSUPPORTED")

    def test_non_fixture_mode_is_refused(self):
        self.err("resolve", {"symbol": "FIXCO", "exchange": "NSE", "as_of": DAY}, "DENIED", env={"TRADING_MODE": "live"})

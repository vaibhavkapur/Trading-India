import copy
import unittest
from pathlib import Path

from microstructure.analysis import analyze
from microstructure.contracts import LabError
from microstructure.experiment import digest, event_time_response, experiment
from microstructure.io import load

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/hand-book.v1.json"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.data = load(FIXTURE)
        self.report = analyze(self.data)
        self.rows = {row["snapshot_id"]: row for row in self.report["features"]}

    def test_hand_calculated_two_level_book(self):
        row = self.rows["opening-book"]
        self.assertEqual(row["spread_paise"], 5)
        self.assertEqual(row["mid_milli_inr"], 100025)
        self.assertEqual((row["bid_shares"], row["ask_shares"]), (120, 40))
        self.assertEqual(row["imbalance_ppm"], 500000)
        self.assertIsNone(row["arrival_gap_us"])

    def test_missing_side_or_sizes_preserve_known_information(self):
        missing = self.rows["partial"]
        self.assertEqual(missing["bid_shares"], 120)
        for name in ("ask_shares", "imbalance_ppm", "spread_paise", "mid_milli_inr"):
            self.assertIsNone(missing[name])
        prices = self.rows["price-only"]
        self.assertEqual(prices["spread_paise"], 5)
        self.assertIsNone(prices["bid_shares"])
        self.assertEqual(
            set(prices["flags"]), {"MISSING_SOURCE_TIME", "MISSING_DEPTH", "MISSING_SIZE"}
        )

    def test_clock_regression_and_feed_gaps(self):
        row = self.rows["regressing-clock"]
        self.assertEqual((row["source_gap_us"], row["arrival_gap_us"]), (-500000, -500000))
        self.assertEqual(set(row["flags"]), {"NEGATIVE_SOURCE_GAP", "NEGATIVE_ARRIVAL_GAP"})
        self.assertEqual(
            set(self.rows["crossed"]["flags"]),
            {"CROSSED_QUOTE", "SEQUENCE_GAP", "LONG_ARRIVAL_GAP"},
        )
        self.assertEqual(self.rows["old-quote"]["flags"], ["STALE_INPUT"])
        for id in ("crossed", "old-quote"):
            self.assertIsNone(self.rows[id]["spread_paise"])
            self.assertIsNone(self.rows[id]["imbalance_ppm"])

    def test_session_window_and_rates(self):
        for id in ("pre-open", "auction", "closed", "end-exclusive"):
            self.assertIsNone(self.rows[id]["spread_paise"])
        self.assertIn("OUTSIDE_WINDOW", self.rows["end-exclusive"]["flags"])
        self.assertIsNone(self.rows["resumed"]["arrival_gap_us"])
        summary = self.report["summary"]
        self.assertEqual(summary["continuous_arrivals"], 7)
        self.assertEqual(summary["received_snapshots_per_second"], "0.700000")
        self.assertEqual(summary["spread_paise"]["count"], 4)
        self.assertEqual(summary["imbalance_ppm"]["count"], 3)
        self.assertEqual(summary["spread_coverage"], "0.571429")

    def test_empty_window_and_zero_sizes(self):
        self.data["snapshots"] = []
        summary = analyze(self.data)["summary"]
        self.assertIsNone(summary["spread_paise"]["mean"])
        self.assertIsNone(summary["imbalance_coverage"])
        self.assertEqual(summary["received_snapshots_per_second"], "0.000000")
        row = load(FIXTURE)["snapshots"][1]
        for level in row["bids"] + row["asks"]:
            level["shares"] = 0
        row["asks"][0]["price_paise"] = row["bids"][0]["price_paise"]
        self.data["snapshots"] = [row]
        result = analyze(self.data)["features"][0]
        self.assertEqual(result["spread_paise"], 0)
        self.assertEqual(result["bid_shares"], 0)
        self.assertIsNone(result["imbalance_ppm"])
        self.assertIn("ZERO_TOTAL_SIZE", result["flags"])

    def test_one_side_zero_imbalance_and_clock_offset(self):
        row = self.data["snapshots"][1]
        for level in row["bids"]:
            level["shares"] = 0
        row["source_us"] = row["receive_us"] + 100
        self.data["snapshots"] = [row]
        result = analyze(self.data)["features"][0]
        self.assertEqual(result["imbalance_ppm"], -1000000)
        self.assertEqual(result["apparent_age_us"], -100)
        self.assertIn("SOURCE_CLOCK_AHEAD", result["flags"])

    def test_exact_horizon_response(self):
        rows = [
            {"source_us": 0, "mid_milli_inr": 100000, "imbalance_ppm": -500000},
            {"source_us": 10000, "mid_milli_inr": 100050, "imbalance_ppm": 250000},
            {"source_us": 20000, "mid_milli_inr": 100025, "imbalance_ppm": 0},
        ]
        short, medium, long = event_time_response(rows)
        self.assertEqual(short["pairs"], 2)
        self.assertEqual(short["mean_signed_move_milli_inr"], "-37.500000")
        self.assertEqual(medium["pairs"], 0)
        self.assertIsNone(long["mean_signed_move_milli_inr"])

    def test_published_fixture_evidence(self):
        evidence = load(FIXTURE.parents[1] / "examples/validation.v1.json")
        self.assertEqual(evidence["fixture_sha256_canonical_json"], digest(self.data))
        self.assertEqual(evidence["summary"], self.report["summary"])
        self.assertEqual(evidence["opening_book"], self.rows["opening-book"])

    def test_sampled_experiment_is_repeatable(self):
        one = experiment(101, 37, 5)
        self.assertEqual(one, experiment(101, 37, 5))
        self.assertNotEqual(one["workload_sha256"], experiment(101, 39, 5)["workload_sha256"])
        self.assertEqual(one["sampled"]["continuous_arrivals"], 21)
        self.assertEqual(one["all_updates"]["observed_updates_per_second"], "100.000000")
        self.assertIsNone(one["sampled"]["observed_updates_per_second"])
        self.assertNotIn("SEQUENCE_GAP", one["sampled"]["quality_counts"])


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.data = load(FIXTURE)

    def test_invalid_snapshots_and_units(self):
        original = self.data["snapshots"][1]
        for patch in (
            {"sequence": True},
            {"source_us": -1},
            {"receive_us": 0.5},
            {"id": ""},
            {"bids": [{"price_paise": 10001, "shares": 5}]},
            {"asks": [{"price_paise": 10000, "shares": -1}]},
            {"asks": list(reversed(original["asks"]))},
            {"bids": original["bids"] * 2},
            {"session": "unknown"},
            {"order_id": 29},
        ):
            with self.subTest(patch=patch):
                self.data["snapshots"] = [{**original, **patch}]
                with self.assertRaises(LabError) as failure:
                    analyze(self.data)
                self.assertEqual(failure.exception.code, "INVALID_INPUT")

    def test_schema_and_stable_ids(self):
        first = analyze(self.data)
        second = analyze(copy.deepcopy(self.data))
        self.assertEqual(first, second)
        ids = [row["id"] for row in first["features"]]
        self.assertEqual(len(set(ids)), len(ids))
        self.data["snapshots"] *= 2
        with self.assertRaisesRegex(LabError, "duplicate_snapshot_id"):
            analyze(self.data)
        self.data["schema_version"] = "v0"
        with self.assertRaisesRegex(LabError, "UNSUPPORTED_SCHEMA"):
            analyze(self.data)

    def test_window_validation(self):
        for patch in (
            {"start_us": self.data["window"]["end_us"]},
            {"effective_date": "2026-11-26"},
            {"max_levels": 21},
            {"tick_paise": 0},
            {"mode": "private_read_only"},
        ):
            with self.subTest(patch=patch), self.assertRaises(LabError):
                analyze({**self.data, "window": {**self.data["window"], **patch}})

    def test_unsupported_features_are_explicit(self):
        self.assertFalse(analyze(self.data)["capabilities"]["full_exchange_queue_position"])
        with self.assertRaisesRegex(LabError, "MISSING_CAPABILITY"):
            analyze(self.data, required="full_exchange_queue_position")
        self.data["window"].update(max_levels=0, venue="BSE", granularity="sampled")
        self.data["snapshots"] = [{**self.data["snapshots"][1], "bids": None, "asks": None}]
        report = analyze(self.data)
        self.assertFalse(report["capabilities"]["spread_and_mid"])
        self.assertIsNone(report["features"][0]["spread_paise"])
        self.assertIsNone(report["summary"]["observed_updates_per_second"])
        for name in ("spread_and_mid", "depth_imbalance", "observed_update_rate"):
            with self.assertRaisesRegex(LabError, "MISSING_CAPABILITY"):
                analyze(self.data, required=name)

    def test_price_only_capability(self):
        self.data["window"].update(provides_sizes=False, max_levels=1, imbalance_levels=1)
        row = self.data["snapshots"][1]
        for side in ("bids", "asks"):
            row[side] = [{**row[side][0], "shares": None}]
        self.data["snapshots"] = [row]
        result = analyze(self.data)
        self.assertTrue(result["capabilities"]["spread_and_mid"])
        self.assertFalse(result["capabilities"]["depth_imbalance"])
        self.assertEqual(result["features"][0]["spread_paise"], 5)
        self.assertIsNone(result["features"][0]["imbalance_ppm"])
        row["bids"][0]["shares"] = 2
        with self.assertRaisesRegex(LabError, "shares_not_supported"):
            analyze(self.data)

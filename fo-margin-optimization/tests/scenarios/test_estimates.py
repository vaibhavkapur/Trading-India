from unittest import TestCase

from fo_margin.service import Engine
from tests.support import example


class Estimates(TestCase):
    def test_naked_and_ranked_hedges(self):
        r = Engine().evaluate(example())
        m, b = r["quotes"]
        self.assertEqual(
            (m["required_paise"], b["required_paise"], r["provider_minus_model_paise"]),
            (6500000, 6700000, 200000),
        )
        self.assertIsNone(m["available_paise"])
        self.assertEqual(b["available_paise"], 9000000)
        self.assertEqual(
            [
                (s["added_leg"]["instrument_id"] if s["added_leg"] else None, s["required_paise"])
                for s in r["scenarios"]
            ],
            [("C25200", 1475000), ("C25400", 2350000), (None, 6500000)],
        )
        self.assertEqual(
            r["expiry_risk"],
            [{"expiry": "2026-11-25", "calendar_days": 2, "within_two_days": True}],
        )

    def test_spread_order_and_missing_offsets(self):
        req = example("spread")
        r = Engine().evaluate(req)
        m, b = r["quotes"]
        self.assertEqual(
            (m["gross_paise"], m["offset_paise"], m["incremental_paise"]),
            (6725000, 5250000, 1475000),
        )
        self.assertEqual(
            (m["peak_paise"], b["initial_paise"], b["required_paise"]), (6500000, 6900000, 1600000)
        )
        self.assertIsNone(b["offset_paise"])
        req["legs"].reverse()
        rev = Engine().evaluate(req)
        m2, missing = rev["quotes"]
        self.assertEqual(m["required_paise"], m2["required_paise"])
        self.assertEqual(m2["peak_paise"], 1475000)
        self.assertEqual((rev["status"], missing["error_code"]), ("partial", "SOURCE_UNAVAILABLE"))
        self.assertTrue(all(v is None for k, v in missing.items() if k.endswith("_paise")))
        self.assertIsNone(rev["provider_minus_model_paise"])

    def test_no_cross_expiry_relief(self):
        req = example("spread")
        req["legs"][1]["instrument_id"] = "DEC25200"
        m = Engine().evaluate(req)["quotes"][0]
        self.assertEqual(m["required_paise"], 6825000)
        self.assertEqual(m["offset_paise"], 0)
        self.assertEqual(len(m["evidence"]["signed_loss_by_expiry_paise"]), 2)

    def test_limits_and_put_direction(self):
        body = example()
        for limits, count in [
            ({"max_gross_units": 49}, 0),
            ({"max_added_lots": 0}, 1),
            ({"max_added_premium_paise": 99999}, 1),
            ({"max_added_premium_paise": 100000}, 2),
        ]:
            self.assertEqual(
                len(Engine().evaluate(dict(body, constraint=limits))["scenarios"]), count
            )
        body["legs"][0]["instrument_id"] = "P25000"
        r = Engine().evaluate(body)
        self.assertEqual(r["scenarios"][0]["added_leg"]["instrument_id"], "P24800")
        self.assertEqual(r["scenarios"][0]["required_paise"], 1450000)
        body["legs"][0]["side"] = "BUY"
        self.assertEqual(Engine().evaluate(body)["quotes"][0]["required_paise"], 550000)

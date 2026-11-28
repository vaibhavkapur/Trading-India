import unittest
from decimal import Decimal as D

from options_intel.analytics import analyze, payoff
from options_intel.domain import Fault, parse_bundle
from tests.helpers import fixture, row


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.data = fixture()

    def chain(self):
        return analyze(parse_bundle(self.data))

    def test_five_required_outcomes_and_vendor_separation(self):
        c = self.chain()
        self.assertEqual(row(c, 24600)["parity_status"], "discrepancy")
        self.assertEqual(row(c)["parity_status"], "ok")
        expired = row(c, expiry="2026-11-24")
        self.assertEqual(expired["model"]["status"], "expired")
        self.assertIsNone(expired["model"]["iv"])
        self.assertEqual(row(c, 24200)["model"]["status"], "outside_price_bounds")
        self.assertIsNone(row(c, 24200)["model"]["delta"])
        self.assertEqual(row(c)["lot"], 50)
        self.assertEqual(row(c, expiry="2026-12-08")["lot"], 65)
        self.assertEqual(row(c)["oi_delta"], -25)
        self.assertEqual(row(c)["vendor"]["iv_pct"], "19.15")
        self.assertAlmostEqual(row(c)["model"]["iv"], 0.19, places=4)
        self.assertEqual(len(c["term_structure"]), 2)
        self.assertEqual(c["summary"]["priced"], 16)
        self.assertEqual(c["summary"]["oldest_observation_seconds"], 90)
        self.assertEqual(sum(a["code"] == "parity_discrepancy" for a in c["alerts"]), 2)

    def test_partial_quotes_and_expiry_boundary(self):
        for k, right, status in [
            (24300, "P", "stale_input"),
            (24400, "P", "missing_quote"),
            (24700, "C", "crossed_quote"),
        ]:
            r = row(self.chain(), k, right)
            self.assertEqual(r["model"]["status"], status)
            self.assertIsNone(r["model"]["iv"])
            self.assertIsNone(r["mid_inr"])
            self.assertEqual(r["parity_status"], "unavailable")
        self.data["current"]["as_of"] = "2026-12-01T15:30:00+05:30"
        self.assertEqual(row(self.chain())["model"]["status"], "expired")

    def test_missing_vs_zero_oi_and_payoff_precision(self):
        chain = self.chain()
        self.assertIsNone(row(chain, 24800, "P")["oi_delta"])
        self.assertEqual(row(chain, 24300)["oi_delta"], 0)
        r = row(chain)
        for right in "CP":
            r = row(chain, right=right)
            premium = D(r["mid_inr"])
            sign = 1 if right == "C" else -1
            result = payoff(
                r, [D(24500), D(24500) + sign * premium, D(24500) + sign * (premium + 10)], -2
            )
            self.assertEqual([D(p["pnl_inr"]) for p in result["points"]], [100 * premium, 0, -1000])
        with self.assertRaises(Fault):
            payoff(row(chain, 24300, "P"), [D(24000)])

    def test_missing_spot_and_absent_row(self):
        self.data["current"]["spot_inr"] = None
        self.assertEqual(row(self.chain())["model"]["status"], "missing_spot")
        self.assertIsNone(self.chain()["term_structure"][0]["atm_iv"])
        self.data["current"]["quotes"] = []
        r = row(self.chain())
        self.assertIsNone(r["oi"])
        self.assertIn("missing_quote", r["quality"]["flags"])

    def test_oi_requires_comparable_snapshots(self):
        for field, value, expected in [
            ("source", "fixture-other", "incomparable_baseline"),
            ("oi_unit", "underlying_units", "incomparable_baseline"),
            ("as_of", self.data["current"]["as_of"], "incomparable_baseline"),
        ]:
            data = fixture()
            data["previous"][field] = value
            r = row(analyze(parse_bundle(data)))
            self.assertEqual(r["oi_status"], expected)
            self.assertIsNone(r["oi_delta"])
        self.data["previous"] = None
        self.assertEqual(row(self.chain())["oi_status"], "missing_baseline")
        self.assertEqual(row(self.chain())["model"]["status"], "ok")

    def test_prior_session_and_missing_baseline_leg(self):
        prior = self.data["previous"]
        quote = next(q for q in prior["quotes"] if q["key"].endswith("12-01-24500-CE"))
        prior["quotes"].remove(quote)
        self.assertEqual(row(self.chain())["oi_status"], "missing_baseline_oi")
        prior["quotes"] = []
        prior["as_of"] = "2026-11-25T11:00:00+05:30"
        prior["spot_observed_at"] = prior["as_of"]
        self.assertEqual(row(self.chain())["oi_status"], "incomparable_baseline")
        self.assertIsNone(row(self.chain())["oi_delta"])

    def test_timestamp_and_quote_bounds(self):
        q = next(q for q in self.data["current"]["quotes"] if q["key"].endswith("12-01-24500-CE"))
        for field, val, code in [
            ("observed_at", None, "unknown_quote_time"),
            ("bid_inr", "0", "nonpositive_quote"),
        ]:
            old = q[field]
            q[field] = val
            self.assertEqual(row(self.chain())["model"]["status"], code)
            q[field] = old
        q["observed_at"] = "2026-11-26T10:59:30+05:30"
        self.assertEqual(row(self.chain())["model"]["status"], "ok")
        q["observed_at"] = "2026-11-26T10:59:29+05:30"
        self.assertEqual(row(self.chain())["oi_status"], "stale_oi")
        self.data["current"]["spot_observed_at"] = "2026-11-26T10:55:00+05:30"
        self.assertEqual(row(self.chain(), 24500, "P")["model"]["status"], "stale_spot")

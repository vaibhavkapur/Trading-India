import unittest

from options_intel.pricing import estimate, price
from options_intel.reports import numerical_evidence


class ModelTests(unittest.TestCase):
    def test_published_benchmark_and_roundtrip(self):
        results = numerical_evidence()
        for item in results["comparisons"]:
            self.assertLess(item["price_abs_error_inr"], 1e-10)
            self.assertLess(item["iv_abs_error"], 1e-9)

    def test_all_greeks_against_price_differences(self):
        for right in "CP":
            s, k, t, r, q, v = 104.0, 101.0, 0.62, 0.063, 0.012, 0.23

            def pv(s=s, t=t, r=r, v=v):
                return price(s, k, t, r, q, v, right)

            model = estimate(s, k, t, r, q, pv(), right)
            self.assertAlmostEqual(
                model.delta, (pv(s=s + 0.001) - pv(s=s - 0.001)) / 0.002, places=7
            )
            self.assertAlmostEqual(
                model.gamma, (pv(s=s + 0.01) - 2 * pv() + pv(s=s - 0.01)) / 0.01**2, places=7
            )
            self.assertAlmostEqual(
                model.theta, (pv(t=t - 0.0001) - pv(t=t + 0.0001)) / 0.0002 / 365, places=8
            )
            self.assertAlmostEqual(
                model.vega, (pv(v=v + 0.00001) - pv(v=v - 0.00001)) / 0.00002 / 100, places=7
            )
            self.assertAlmostEqual(
                model.rho, (pv(r=r + 0.00001) - pv(r=r - 0.00001)) / 0.00002 / 100, places=7
            )

    def test_failure_never_returns_zero_iv_or_greeks(self):
        for premium, t, status in [
            (0, 1, "outside_price_bounds"),
            (100, 1, "outside_price_bounds"),
            (85, 0.01, "iv_unbracketed"),
            (10, 0, "expired"),
        ]:
            result = estimate(100, 100, t, 0, 0, premium, "C")
            self.assertEqual(result.status, status)
            self.assertTrue(all(v is None for k, v in result.fields().items() if k != "status"))

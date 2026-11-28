import unittest
from math import exp

from strategy_assistant.pricing import european
from strategy_assistant.report import regression_evidence


class PricingTests(unittest.TestCase):
    def test_textbook_and_parity(self):
        evidence = regression_evidence()
        self.assertLessEqual(
            evidence["max_absolute_error_inr"], evidence["regression_tolerance_inr"]
        )
        call, put = [european(100, 102, 0.4, 0.06, 0.18, r) for r in ("CE", "PE")]
        self.assertAlmostEqual(
            call.price_inr - put.price_inr, 100 - 102 * exp(-0.06 * 0.4), places=12
        )
        self.assertAlmostEqual(call.greeks.delta_units - put.greeks.delta_units, 1)
        self.assertEqual(call.greeks.gamma_units_per_inr, put.greeks.gamma_units_per_inr)

    def test_all_greeks_by_independent_bumps(self):
        for right in ("CE", "PE"):

            def value(s=100, t=0.5, r=0.04, v=0.18, right=right):
                return european(s, 105, t, r, v, right).price_inr

            g = european(100, 105, 0.5, 0.04, 0.18, right).greeks
            h = 0.001
            self.assertAlmostEqual(
                g.delta_units, (value(s=100 + h) - value(s=100 - h)) / (2 * h), places=7
            )
            self.assertAlmostEqual(
                g.gamma_units_per_inr,
                (value(s=100 + h) + value(s=100 - h) - 2 * value()) / h**2,
                places=6,
            )
            h = 0.00001
            self.assertAlmostEqual(
                g.theta_inr_per_day, (value(t=0.5 - h) - value(t=0.5 + h)) / (2 * h * 365), places=8
            )
            self.assertAlmostEqual(
                g.rho_inr_per_rate_point,
                (value(r=0.04 + h) - value(r=0.04 - h)) / (2 * h * 100),
                places=8,
            )
            self.assertAlmostEqual(
                g.vega_inr_per_vol_point,
                (value(v=0.18 + h) - value(v=0.18 - h)) / (2 * h * 100),
                places=8,
            )

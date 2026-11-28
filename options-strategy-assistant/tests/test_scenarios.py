import unittest
from datetime import timedelta

from strategy_assistant.contracts import Code, Problem, ScenarioRequest
from strategy_assistant.fixtures import load_snapshot
from strategy_assistant.report import example
from strategy_assistant.service import analyze


def request(text):
    return ScenarioRequest(schema_version="1.0", text=text)


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.snapshot = load_snapshot()
        self.long_text = "long 1 lot NIFTY 25000 call expiring 2026-12-15"

    def test_long_call_exact_floor_and_lot_size(self):
        result = analyze(example("long-call"), self.snapshot)
        self.assertEqual(result.legs[0].signed_units, 50)
        self.assertEqual(result.payoff.max_loss_paise, 12000 * 50 + 2000)
        self.assertEqual(result.payoff.points[0].pnl_paise, -602000)
        self.assertEqual(result.margin.estimated_paise, 600000)
        self.assertTrue(all(p.pnl_paise >= -602000 for p in result.payoff.points))
        self.assertEqual(result, analyze(request(self.long_text), self.snapshot))

    def test_unbounded_short_and_ratio(self):
        short = self.long_text.replace("long 1 lot", "short 2 lots")
        for text in (short, self.long_text + " and " + short.replace("25000", "25200")):
            result = analyze(request(text), self.snapshot)
            self.assertEqual(result.legs[-1].signed_units, -100)
            self.assertEqual(result.payoff.loss_type, "unbounded")
            self.assertIsNone(result.payoff.max_loss_paise)
            self.assertIn("unbounded", " ".join(result.warnings))

    def test_spread_and_shocks(self):
        result = analyze(example("spread"), self.snapshot)
        self.assertEqual(result.payoff.max_loss_paise, 379000)
        self.assertEqual(result.payoff.points[-1].pnl_paise, 621000)
        self.assertEqual(result.payoff.fees_paise, 4000)
        self.assertEqual(result.margin.estimated_paise, 15600000)
        self.assertEqual(result.shocks[-1].estimated_margin_paise, 17100000)
        self.assertEqual(result.shocks[-1].expiry_pnl_paise, 621000)
        self.assertEqual(result.shocks[2].estimated_margin_paise, result.margin.estimated_paise)

    def test_short_put_has_bounded_downside(self):
        result = analyze(
            request(self.long_text.replace("long", "short").replace("call", "put")), self.snapshot
        )
        self.assertEqual(result.payoff.max_loss_paise, (2500000 - 11000) * 50 + 2000)
        self.assertEqual(result.payoff.points[-1].pnl_paise, 11000 * 50 - 2000)

    def test_net_greeks_and_gross_costs(self):
        long = analyze(request(self.long_text), self.snapshot)
        short = analyze(
            request(self.long_text.replace("long 1 lot", "short 2 lots")), self.snapshot
        )
        for name in type(long.greeks).model_fields:
            self.assertAlmostEqual(
                getattr(short.greeks, name), -2 * getattr(long.greeks, name), places=6
            )
        flat = analyze(
            request(self.long_text + "; " + self.long_text.replace("long", "short")), self.snapshot
        )
        self.assertEqual(flat.payoff.max_loss_paise, 4000)
        self.assertEqual(flat.greeks.delta_units, 0)

    def test_replay_and_invalid_contracts(self):
        for text, code in (
            (self.long_text.replace("25000", "25001"), Code.CONTRACT),
            (self.long_text.replace("2026-12-15", "2026-11-22"), Code.EXPIRED),
            (self.long_text + " and " + self.long_text.replace("12-15", "12-16"), Code.CAPABILITY),
            (self.long_text + " buy at market", Code.PERMISSION),
            (self.long_text + "; arbitrary suffix", Code.INVALID),
        ):
            with self.subTest(text=text), self.assertRaises(Problem) as error:
                analyze(request(text), self.snapshot)
            self.assertEqual(error.exception.code, code)
        for time in (self.snapshot.observed_at, self.snapshot.observed_at + timedelta(seconds=301)):
            with self.assertRaises(Problem) as error:
                analyze(request(self.long_text).model_copy(update={"as_of": time}), self.snapshot)
            self.assertEqual(error.exception.code, Code.STALE)
        result = analyze(
            request(self.long_text).model_copy(
                update={"as_of": self.snapshot.observed_at + timedelta(seconds=300)}
            ),
            self.snapshot,
        )
        self.assertEqual(result.provenance.age_seconds, 300)

    def test_missing_optional_and_required_inputs(self):
        first, *rest = self.snapshot.contracts
        snapshot = self.snapshot.model_copy(
            update={
                "contracts": (first.model_copy(update={"iv_bps": None}), *rest),
                "short_margin_bps": None,
            }
        )
        result = analyze(example("spread"), snapshot)
        self.assertIsNone(result.greeks)
        self.assertIsNone(result.margin.estimated_paise)
        self.assertIsNone(result.shocks[0].estimated_margin_paise)
        self.assertEqual(result.payoff.max_loss_paise, 379000)
        for incomplete in (
            snapshot.model_copy(update={"fee_paise_per_lot": None}),
            snapshot.model_copy(
                update={"contracts": (first.model_copy(update={"premium_paise": None}), *rest)}
            ),
        ):
            with self.assertRaises(Problem) as error:
                analyze(example("spread"), incomplete)
            self.assertEqual(error.exception.code, Code.SOURCE)

import unittest

from strategy_assistant.contracts import Problem
from strategy_assistant.fixtures import load_snapshot
from strategy_assistant.report import example
from strategy_assistant.service import analyze


class EarlyExitTests(unittest.TestCase):
    def setUp(self):
        self.request = example("early-exit")
        self.snapshot = load_snapshot()

    def test_marks_and_bid_ask(self):
        result = analyze(self.request, self.snapshot)
        self.assertEqual(result.early_exit.mark_pnl_paise, 26700)
        self.assertEqual(result.early_exit.full_close_pnl_paise, 20450)
        bid, ask = result.early_exit.fills
        self.assertEqual(bid.mark_paise_per_unit - bid.closing_price_paise_per_unit, 50)
        self.assertEqual(ask.closing_price_paise_per_unit - ask.mark_paise_per_unit, 75)
        baseline = analyze(example("spread"), self.snapshot)
        self.assertEqual(baseline.payoff, result.payoff)
        self.assertNotEqual(baseline.scenario_id, result.scenario_id)
        self.assertEqual(baseline.strategy_id, result.strategy_id)

    def test_shared_depth_limits_combined_position(self):
        text = self.request.text.split(" and ")[0]
        request = self.request.model_copy(
            update={"text": text + "; " + text.replace("1 lot", "2 lots")}
        )
        result = analyze(request, self.snapshot).early_exit
        self.assertEqual(len(result.fills), 1)
        self.assertEqual(result.fills[0].filled_units, 100)
        self.assertEqual(result.fills[0].remaining_units, 50)
        self.assertIsNone(result.full_close_pnl_paise)
        self.assertIsNotNone(result.mark_pnl_paise)

    def test_missing_marks_or_liquidity(self):
        first, *rest = self.snapshot.contracts
        for change in ({"iv_bps": None}, {"liquidity": None}):
            snapshot = self.snapshot.model_copy(
                update={"contracts": (first.model_copy(update=change), *rest)}
            )
            result = analyze(self.request, snapshot).early_exit
            self.assertIsNone(result.fills[0].filled_units)
            self.assertIsNone(result.full_close_pnl_paise)
            self.assertEqual(result.mark_pnl_paise is None, "iv_bps" in change)

    def test_reject_exit_after_expiry(self):
        request = self.request.model_copy(
            update={
                "early_exit": self.request.early_exit.model_copy(update={"minutes_forward": 525600})
            }
        )
        with self.assertRaises(Problem):
            analyze(request, self.snapshot)

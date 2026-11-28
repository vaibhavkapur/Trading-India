import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from options_backtest.inputs import read
from options_backtest.report import evaluate

ROOT = Path(__file__).resolve().parents[1]


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.market = read(ROOT / "fixtures/market.v1.json")
        self.config = read(ROOT / "examples/spread.v1.json")

    def replay(self):
        return evaluate(self.market, self.config, self.root / "cache")

    def first(self, strategy="spread"):
        self.config["intents"] = self.config["intents"][:1]
        return self.replay()["trials"][strategy][0]

    def assertFault(self, code, operation):
        from options_backtest.domain import Fault

        with self.assertRaises(Fault) as ctx:
            operation()
        self.assertEqual(ctx.exception.code, code)

    def cli_env(self):
        return {**os.environ, "PYTHONPATH": str(ROOT / "src"), "TRADING_MODE": "fixture"}

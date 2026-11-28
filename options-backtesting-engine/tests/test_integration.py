import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from support import ROOT, FixtureCase


class CliTests(FixtureCase):
    def run_cli(self, *args, mode="fixture"):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "options_backtest",
                "--cache",
                str(self.root / "cache"),
                "--output",
                str(self.root / "report.json"),
                *args,
            ],
            cwd=ROOT,
            env={**self.cli_env(), "TRADING_MODE": mode},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_simultaneous_runs_snapshot_and_replay(self):
        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(lambda _: self.run_cli(), range(2)))
        for result in runs:
            self.assertEqual(result.returncode, 0, result.stderr)
        file = self.root / "report.json"
        expected = file.read_bytes()
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertEqual(file.read_bytes(), expected)
        snapshots = list((self.root / "cache").iterdir())
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(len(list(snapshots[0].glob("*.parquet"))), 3)

    def test_failed_run_preserves_report_and_redacts(self):
        self.assertEqual(self.run_cli().returncode, 0)
        before = (self.root / "report.json").read_bytes()
        for args, mode, code in [
            ((), "live", "PERMISSION_DENIED"),
            (("--market", "secret-user-payload"), "fixture", "SOURCE_UNAVAILABLE"),
        ]:
            result = self.run_cli(*args, mode=mode)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stderr)["code"], code)
            self.assertNotIn("secret-user-payload", result.stderr)
            self.assertEqual((self.root / "report.json").read_bytes(), before)

    def test_generated_files_match_checked_in_inputs(self):
        import runpy

        market, config = runpy.run_path(str(ROOT / "scripts/generate.py"))["generate"]()
        for filename, data in [
            ("fixtures/market.v1.json", market),
            ("examples/spread.v1.json", config),
        ]:
            self.assertEqual(json.loads(Path(ROOT / filename).read_text()), data)

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from india_regime.__main__ import ROOT, write_json
from tests.common import sample


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.report = self.path / "report.json"

    def cli(self, *args, mode="fixture"):
        return subprocess.run(
            [sys.executable, "-m", "india_regime", *args],
            env={**os.environ, "TRADING_MODE": mode, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_repeat_publish_concurrently(self):
        args = ("run", "--output", str(self.report))
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = list(pool.map(lambda _: self.cli(*args), range(2)))
        self.assertTrue(all(job.returncode == 0 for job in jobs))
        self.assertEqual(jobs[0].stdout, jobs[1].stdout)
        data = self.report.read_bytes()
        self.assertEqual(self.cli(*args).returncode, 0)
        self.assertEqual(data, self.report.read_bytes())
        self.assertEqual(list(self.path.iterdir()), [self.report])
        j = json.loads(jobs[0].stderr)
        self.assertEqual(j["status"], "success")
        self.assertGreater(j["duration_ms"], 0)
        self.assertNotEqual(j["correlation_id"], json.loads(jobs[1].stderr)["correlation_id"])

    def test_failed_runs_preserve_published_output_and_redact(self):
        self.report.write_text("previous publication")
        broken = self.path / "input.json"
        broken.write_text('{"private-marker": null}')
        for args, mode, code in (
            (["--panel", str(broken)], "fixture", "invalid_input"),
            (["--panel", str(self.path / "absent")], "fixture", "source_unavailable"),
            ([], "live", "permission_denied"),
            (["--capability", "orders"], "fixture", "unsupported_capability"),
        ):
            job = self.cli("run", "--output", str(self.report), *args, mode=mode)
            self.assertNotEqual(job.returncode, 0)
            self.assertEqual(json.loads(job.stderr)["error_code"], code)
            self.assertNotIn("private-marker", job.stderr)
            self.assertEqual(self.report.read_text(), "previous publication")
        with self.assertRaises(TypeError):
            write_json(self.report, object())
        self.assertEqual(self.report.read_text(), "previous publication")
        self.assertEqual(set(self.path.iterdir()), {self.report, broken})

    def test_export_reingest_and_as_of(self):
        panel = self.path / "panel.json"
        self.assertEqual(self.cli("export-fixture", "--output", str(panel)).returncode, 0)
        self.assertEqual(json.loads(panel.read_text()), sample()[0])
        args = ("--as-of", "2024-06-10T10:05:00Z", "--output", str(self.report))
        self.assertEqual(self.cli("run", *args).returncode, 0)
        expected = json.loads(self.report.read_text())
        self.assertEqual(self.cli("run", "--panel", str(panel), *args).returncode, 0)
        actual = json.loads(self.report.read_text())
        for key in ("features", "models", "estimates", "drift_events"):
            self.assertEqual(actual[key], expected[key])
        self.assertNotIn("fixture_recovery", actual["evaluation"])
        self.assertEqual(actual["estimates"][-1]["available_at"], args[1])
        self.assertEqual(
            self.cli(
                "run", "--as-of", "2024-06-10T10:04:59Z", "--output", str(self.report)
            ).returncode,
            0,
        )
        self.assertEqual(
            json.loads(self.report.read_text())["estimates"], expected["estimates"][:-1]
        )

    def test_short_history_and_demo_failure(self):
        ok = self.cli("run", "--as-of", "2024-01-01T10:05:00Z")
        self.assertEqual(json.loads(ok.stdout)["holdout_sessions"], 0)
        demo = json.loads(self.cli("demo").stdout)
        self.assertEqual(demo["missing_close_example"]["reason"], "source_unavailable")
        self.assertEqual(demo["abstention_example"]["reason"], "low_confidence")

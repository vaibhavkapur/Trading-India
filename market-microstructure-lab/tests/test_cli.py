import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from microstructure.io import load
from tests.test_analysis import FIXTURE

ROOT = FIXTURE.parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.output = self.path / "result.json"

    def invoke(self, *args, mode="fixture", ok=True):
        result = subprocess.run(
            [sys.executable, "-m", "microstructure", *map(str, args)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            env={**os.environ, "TRADING_MODE": mode},
            check=False,
        )
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr)
        log = json.loads(result.stderr)
        self.assertEqual(log["status"], "succeeded" if ok else "failed")
        self.assertNotIn(str(self.path), result.stderr)
        return result.stdout, log

    def test_atomic_replay_rerun_and_failed_input(self):
        self.invoke("analyze", FIXTURE, "--output", self.output)
        expected = self.output.read_bytes()
        self.invoke("analyze", FIXTURE, "--output", self.output)
        self.assertEqual(expected, self.output.read_bytes())
        broken = self.path / "sensitive-name.json"
        for content in ('{"bad":', '{"bad":1,"bad":2}', "[]"):
            broken.write_text(content)
            _, log = self.invoke("analyze", broken, "--output", self.output, ok=False)
            self.assertEqual(log["error_code"], "INVALID_INPUT")
            self.assertNotIn("sensitive-name", str(log))
            self.assertEqual(self.output.read_bytes(), expected)
        _, log = self.invoke("analyze", self.path / "absent", ok=False)
        self.assertEqual(log["error_code"], "SOURCE_UNAVAILABLE")

    def test_private_mode_requires_local_permission_and_private_destination(self):
        data = load(FIXTURE)
        data["window"]["mode"] = "private_read_only"
        private = self.path / "private.json"
        private.write_text(json.dumps(data))
        for mode, extra in (("fixture", []), ("live", []), ("private_read_only", [])):
            _, log = self.invoke(
                "analyze", private, "--output", self.output, *extra, mode=mode, ok=False
            )
            self.assertEqual(log["error_code"], "PERMISSION_DENIED")
        self.invoke(
            "analyze", private, "--confirm-private-rights", mode="private_read_only", ok=False
        )
        stdout, _ = self.invoke(
            "analyze",
            private,
            "--confirm-private-rights",
            "--output",
            self.output,
            mode="private_read_only",
        )
        self.assertEqual(stdout, "")
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load(self.output)["window"]["mode"], "private_read_only")
        self.invoke(
            "analyze",
            FIXTURE,
            "--confirm-private-rights",
            "--output",
            self.output,
            mode="private_read_only",
            ok=False,
        )

    def test_public_experiment_and_benchmark(self):
        stdout, _ = self.invoke("experiment", "--seed", 33, "--count", 30)
        self.assertEqual(json.loads(stdout)["sampled"]["input_snapshots"], 6)
        stdout, _ = self.invoke("benchmark", "--seed", 33, "--count", 30, "--runs", 2)
        bench = json.loads(stdout)
        self.assertGreater(bench["median_snapshots_per_second"], 0)
        self.assertEqual(len(bench["elapsed_ns"]), 2)
        self.invoke("benchmark", "--count", 0, ok=False)

    def test_require_queue_position_and_overwrite_guard(self):
        _, log = self.invoke(
            "analyze", FIXTURE, "--require", "full_exchange_queue_position", ok=False
        )
        self.assertEqual(log["error_code"], "MISSING_CAPABILITY")
        self.invoke("analyze", FIXTURE, "--output", FIXTURE, ok=False)

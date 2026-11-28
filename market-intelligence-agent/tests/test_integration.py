import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from market_intelligence.brief import run
from market_intelligence.domain import BriefError, instant
from market_intelligence.fixtures import Registry
from market_intelligence.store import connect, status
from tests.support import AS_OF, CONFIG, FEEDS, ROOT, load


class Runtime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dbfile = self.root / "briefs.db"
        self.reg = Registry.load(CONFIG, "fixture")

    def publish(self, feeds=FEEDS):
        with closing(connect(self.dbfile)) as db:
            return run(db, self.reg, feeds, instant(AS_OF))

    def cli(self, *args, mode="fixture"):
        return subprocess.run(
            [sys.executable, "-m", "market_intelligence", "--db", str(self.dbfile), *args],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "TRADING_MODE": mode},
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_concurrent_jobs_persist_one_edition(self):
        barrier = Barrier(4)

        def job(_):
            barrier.wait(timeout=5)
            return self.publish()

        with ThreadPoolExecutor(max_workers=4) as pool:
            runs = list(pool.map(job, range(4)))
        self.assertEqual(sum(meta["outcome"] == "cached" for _, meta in runs), 3)
        self.assertTrue(all(brief == runs[0][0] for brief, _ in runs))
        with closing(connect(self.dbfile)) as db:
            self.assertEqual(status(db)["editions"], 1)
            self.assertEqual(status(db)["jobs"], 4)

    def test_invalid_feed_rolls_back_and_retry_succeeds(self):
        for filename in ("statistics.xml", "issuer.json"):
            with self.subTest(filename=filename):
                folder = self.root / filename.split(".")[0]
                shutil.copytree(FEEDS, folder)
                (folder / filename).write_text("PRIVATE BOGUS INPUT")
                result = self.cli("--feeds", str(folder), "brief", "--as-of", AS_OF)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stderr)["code"], "invalid_input")
                self.assertNotIn("PRIVATE", result.stderr)
                with closing(connect(self.dbfile)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(self.publish()[1]["outcome"], "partial")
        self.assertEqual(
            json.loads(self.cli("status").stdout)["outcomes"], {"invalid_input": 2, "partial": 1}
        )

    def test_conflicting_id_fails_closed(self):
        data = load(FEEDS / "issuer.json")
        data["events"].append({**data["events"][0], "kind": "opinion"})
        (self.root / "issuer.json").write_text(json.dumps(data))
        with self.assertRaises(BriefError) as ctx:
            self.publish(self.root)
        self.assertEqual(ctx.exception.field, "conflicting_event_id")

    def test_cached_partial_edition_survives_missing_inputs_and_restart(self):
        original, _ = self.publish()
        restored, metadata = self.publish(self.root / "absent")
        self.assertEqual(original, restored)
        self.assertEqual(metadata["outcome"], "cached")

    def test_archived_snapshot_supports_new_cutoff_without_files(self):
        first, _ = self.publish()
        result = self.cli(
            "--feeds",
            str(self.root / "absent"),
            "brief",
            "--as-of",
            "2026-11-27T17:00+05:30",
            "--snapshot",
            first["snapshot_id"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(json.loads(result.stdout)["claims"]), 2)
        fail = self.cli("brief", "--as-of", AS_OF, "--snapshot", "other")
        self.assertEqual(json.loads(fail.stderr)["field"], "edition_snapshot_conflict")

    def test_scheduler_and_replay_share_exact_daily_keys(self):
        early = self.cli("tick", "--now", "2026-11-26T11:29:59Z")
        self.assertEqual(json.loads(early.stdout)["status"], "not_due")
        due = self.cli("tick", "--now", "2026-11-26T11:30:00Z")
        replay = self.cli("replay", "--from", "2026-11-26", "--through", "2026-11-27")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        days = [json.loads(line) for line in replay.stdout.splitlines()]
        self.assertEqual(days[0], json.loads(due.stdout))
        self.assertEqual(days[1]["edition_date"], "2026-11-27")
        self.assertEqual(json.loads(self.cli("status").stdout)["editions"], 2)
        again = self.cli("tick", "--now", "2026-11-26T18:15:00Z")
        self.assertEqual(json.loads(again.stderr)["outcome"], "cached")

    def test_unsupported_mode_and_invalid_cutoff_return_redacted_errors(self):
        for args, mode, code in (
            (["status"], "paper", "missing_capability"),
            (["brief", "--as-of", "private-data"], "fixture", "invalid_input"),
        ):
            result = self.cli(*args, mode=mode)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stderr)["code"], code)
            self.assertNotIn("private-data", result.stderr)

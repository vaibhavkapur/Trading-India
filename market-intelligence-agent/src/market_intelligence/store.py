"""Atomic fixture snapshots, time-indexed evidence, immutable editions and job metrics."""

import json
import sqlite3
from dataclasses import asdict

from .domain import BriefError, canonical

DDL = """
CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, registry TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    snapshot TEXT NOT NULL, id TEXT NOT NULL, available TEXT NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(snapshot, id)
);
CREATE INDEX IF NOT EXISTS visibility ON events(snapshot, available);
CREATE TABLE IF NOT EXISTS checks (
    snapshot TEXT NOT NULL, source TEXT NOT NULL, at TEXT NOT NULL, state TEXT NOT NULL,
    PRIMARY KEY(snapshot, source, at)
);
CREATE TABLE IF NOT EXISTS editions (
    run_key TEXT PRIMARY KEY, cutoff TEXT NOT NULL, snapshot TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, run_key TEXT NOT NULL, outcome TEXT NOT NULL, duration_ms REAL NOT NULL
);
"""


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise BriefError("missing_capability", "database_version")
        db.executescript(DDL)
        db.execute("PRAGMA user_version=1")
        return db
    except BaseException:
        db.close()
        raise


def save_snapshot(db, snapshot, registry_id):
    sid = snapshot.snapshot_id
    if db.execute("SELECT 1 FROM snapshots WHERE id=?", (sid,)).fetchone():
        return
    db.execute("INSERT INTO snapshots VALUES (?,?)", (sid, registry_id))
    db.executemany(
        "INSERT INTO events VALUES (?, ?, ?, ?)",
        ((sid, e.event_id, e.available_at, canonical(asdict(e))) for e in snapshot.events),
    )
    db.executemany("INSERT INTO checks VALUES (?, ?, ?, ?)", ((sid, *c) for c in snapshot.checks))


def eligible(db, sid, cutoff):
    for (body,) in db.execute(
        "SELECT body FROM events WHERE snapshot=? AND available<=? ORDER BY available,id", (sid, cutoff)
    ):
        yield json.loads(body)


def latest_check(db, snapshot, source, cutoff):
    return db.execute(
        "SELECT at,state FROM checks WHERE snapshot=? AND source=? AND at<=? ORDER BY at DESC LIMIT 1",
        (snapshot, source, cutoff),
    ).fetchone()


def status(db):
    outcomes = dict(db.execute("SELECT outcome,COUNT(*) FROM jobs GROUP BY outcome"))
    last = db.execute("SELECT run_key,outcome,duration_ms FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "schema_version": 1,
        "mode": "fixture",
        "jobs": sum(outcomes.values()),
        "outcomes": outcomes,
        "editions": db.execute("SELECT COUNT(*) FROM editions").fetchone()[0],
        "latest_job": dict(zip(("run_key", "outcome", "duration_ms"), last)) if last else None,
    }

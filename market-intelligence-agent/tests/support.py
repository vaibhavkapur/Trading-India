import json
from contextlib import closing
from pathlib import Path

from market_intelligence.brief import run
from market_intelligence.domain import instant
from market_intelligence.fixtures import Registry
from market_intelligence.store import connect

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/sources.v1.json"
FEEDS = ROOT / "fixtures/feeds"
AS_OF = "2026-11-26T17:00:00+05:30"


def load(path):
    return json.loads(path.read_text())


def edition(at=AS_OF, watch=(), feeds=FEEDS):
    with closing(connect(":memory:")) as db:
        return run(db, Registry.load(CONFIG, "fixture"), feeds, instant(at), watch)[0]

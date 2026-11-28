"""Exercise public service contracts on clean stores and compare two editions to the fixture oracle."""

import argparse
import json
import platform
import sqlite3
import statistics
from contextlib import closing
from pathlib import Path

from market_intelligence import store
from market_intelligence.brief import run
from market_intelligence.domain import instant
from market_intelligence.fixtures import Registry, load_snapshot

ROOT = Path(__file__).resolve().parents[1]


def report():
    feeds = ROOT / "fixtures/feeds"
    registry = Registry.load(ROOT / "config/sources.v1.json", "fixture")
    snapshot = load_snapshot(registry, feeds)
    evidence = {e.event_id: e for e in snapshot.events}
    oracle = json.loads((ROOT / "fixtures/oracle.v1.json").read_text())
    days = ("2026-11-26", "2026-11-27")
    cutoffs = [instant(d + "T17:00:00+05:30") for d in days]
    with closing(store.connect(":memory:")) as db:
        editions = [run(db, registry, feeds, cutoff)[0] for cutoff in cutoffs]
        replay, job = run(db, registry, feeds, cutoffs[0])
        watch, _ = run(db, registry, feeds, cutoffs[0], ["saffron-motors"])
    claims = [c for edition in editions for c in edition["claims"]]

    def matches(c):
        source = evidence.get(c["citations"][0]["event_id"])
        return source is not None and source.evidence["quote"] == c["text"] and source.kind == c["kind"]

    hours_to_edition = [
        (instant(ed["as_of"]) - min(instant(c["available_at"]) for c in claim["citations"])).total_seconds()
        / 3600
        for ed in editions
        for claim in ed["claims"]
    ]
    timings = []
    for _ in range(25):
        with closing(store.connect(":memory:")) as db:
            _, sample = run(db, registry, feeds, cutoffs[0])
            timings.append(sample["duration_ms"])
    scores = {
        "grounded_headlines": sum(matches(c) for c in claims),
        "unique_story_ids": len({c["story_id"] for c in claims}),
        "as_of_valid_headlines": sum(
            all(evidence[cite["event_id"]].available_at <= ed["as_of"] for cite in c["citations"])
            for ed in editions
            for c in ed["claims"]
        ),
        "correct_fixture_editions": sum(
            {c["citations"][0]["evidence_id"]: [c["kind"], c["category"]] for c in ed["claims"]}
            == oracle[ed["edition_date"]]
            for ed in editions
        ),
    }
    first = editions[0]
    checks = {
        "fixture_scores_match_oracle": scores
        == {
            "grounded_headlines": 8,
            "unique_story_ids": 8,
            "as_of_valid_headlines": 8,
            "correct_fixture_editions": 2,
        },
        "syndication": first["counts"]["duplicates_collapsed"] == 1,
        "missing_feed": first["coverage"]["warnings"] == [{"code": "source_unavailable", "source_id": "bse"}],
        "announced_calendar": len(first["calendar"]) == 1 and not editions[1]["calendar"],
        "watchlist": len(watch["claims"]) == 3,
        "idempotent_daily_key": replay == first and job["outcome"] == "cached",
    }
    return {
        "schema_version": 1,
        "mode": "fixture",
        "result": "pass" if all(checks.values()) else "fail",
        "snapshot_id": snapshot.snapshot_id,
        "broker_tests": "unverified",
        "as_of_days": list(days),
        "assumptions": [
            "Generated UTF-8 passages and local RSS; no network or entitlements.",
            "24-hour windows ending at 17:00 Asia/Kolkata; synthetic fixture clock.",
            "Grounding measures exact quotation and label agreement, not external truth.",
        ],
        "counts": first["counts"],
        "evaluation": {
            "headline_count": len(claims),
            "median_hours_to_edition": round(statistics.median(hours_to_edition), 3),
            **scores,
        },
        "checks": checks,
        "benchmark": {
            "workload": "first edition, fresh in-memory SQLite, timing from transaction through digest insertion",
            "seed": "fixed-v1, no RNG",
            "events": len(evidence),
            "registered_sources": len(registry.sources),
            "samples": len(timings),
            "median_ms": round(statistics.median(timings), 3),
            "max_ms": max(timings),
            "python": platform.python_version(),
            "system": platform.system(),
            "architecture": platform.machine(),
            "sqlite": sqlite3.sqlite_version,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    path = parser.parse_args().output
    result = report()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"{result['result']} | {path}")
    raise SystemExit(int(result["result"] != "pass"))

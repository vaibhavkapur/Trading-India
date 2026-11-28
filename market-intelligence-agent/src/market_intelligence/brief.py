"""Retrieve as-of evidence, group syndicated stories and build an extractive edition."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import timedelta

from . import store
from .domain import (
    IST,
    BriefError,
    CalendarEntry,
    CoverageReport,
    DigestClaim,
    canonical,
    instant,
    normalize,
    require,
    stable_id,
    stamp,
    tokens,
)
from .fixtures import load_snapshot

CATEGORIES = {
    "macro": {"inflation", "policy", "gdp", "cpi", "liquidity"},
    "sector": {"sector", "industry", "manufacturers"},
    "earnings": {"earnings", "profit", "revenue"},
    "corporate-actions": {"dividend", "split", "buyback"},
}


def classify(event):
    tagged = set(event["tags"]).intersection(CATEGORIES)
    if len(tagged) == 1:
        return tagged.pop(), 0.95
    words = set(normalize(event["evidence"]["quote"]).split())
    scores = {key: len(words & hints) for key, hints in CATEGORIES.items() if not tagged or key in tagged}
    best = max(scores.values())
    winners = [key for key, value in scores.items() if value == best]
    if best and len(winners) == 1:
        return winners[0], 0.75
    return "unknown", None


def coverage(db, snapshot, sources, cutoff):
    rows, warnings = [], []
    for sid, source in sorted(sources.items()):
        check = store.latest_check(db, snapshot, sid, stamp(cutoff))
        at, state = check if check else (None, "unavailable")
        age = (cutoff - instant(at)).total_seconds() if at else None
        if state == "unavailable":
            code = "source_unavailable"
        elif age > source.freshness_minutes * 60:
            code = "stale_input"
        else:
            code = None
        rows.append({"source_id": sid, "last_check_at": at, "age_seconds": age, "status": code or "ok"})
        if code:
            warnings.append({"source_id": sid, "code": code})
    return CoverageReport(stable_id("coverage", snapshot, stamp(cutoff)), rows, warnings)


def build(db, registry, snapshot, cutoff, key, watchlist):
    end, start = stamp(cutoff), stamp(cutoff - timedelta(days=1))
    groups = defaultdict(list)
    for event in store.eligible(db, snapshot, end):
        groups[event["story_id"]].append(event)
    claims, calendar = [], []
    stories = sorted(
        groups.values(), key=lambda group: (group[0]["available_at"], group[0]["story_id"]), reverse=True
    )
    candidates = duplicates = 0
    for group in stories:
        if group[0]["available_at"] <= start:
            continue
        if watchlist and not any(set(watchlist).intersection(e["instruments"]) for e in group):
            continue
        candidates += 1
        duplicates += len(group) - 1
        if len(claims) >= 12:
            continue
        group.sort(
            key=lambda e: (registry.sources[e["source_id"]].priority, e["published_at"], e["event_id"])
        )
        primary = group[0]
        category, confidence = classify(primary)
        claim_id = stable_id("claim", primary["story_id"], primary["event_id"])
        citations = [
            {
                **e["evidence"],
                "event_id": e["event_id"],
                "event_time": e["event_time"],
                "observed_at": e["observed_at"],
                "ingested_at": e["ingested_at"],
                "available_at": e["available_at"],
                "source_name": registry.sources[e["source_id"]].name,
            }
            for e in group
        ]
        claims.append(
            asdict(
                DigestClaim(
                    claim_id,
                    primary["story_id"],
                    primary["kind"],
                    category,
                    confidence,
                    primary["evidence"]["quote"],
                    primary["event_time"],
                    citations,
                )
            )
        )
        scheduled = primary["scheduled_for"]
        if scheduled and scheduled > end:
            calendar.append(
                asdict(CalendarEntry(stable_id("calendar", claim_id, scheduled), scheduled, claim_id))
            )
    report = coverage(db, snapshot, registry.sources, cutoff)
    return {
        "schema_version": 1,
        "mode": "fixture",
        "run_key": key,
        "snapshot_id": snapshot,
        "edition_date": cutoff.astimezone(IST).date().isoformat(),
        "as_of": end,
        "window_start": start,
        "watchlist": list(watchlist),
        "status": "partial" if report.warnings else "complete",
        "claims": claims,
        "calendar": sorted(calendar, key=lambda x: x["scheduled_for"]),
        "coverage": report.export(),
        "counts": {
            "claims": len(claims),
            "duplicates_collapsed": duplicates,
            "omitted_stories": candidates - len(claims),
            "sources_expected": len(registry.sources),
            "sources_healthy": len(registry.sources) - len(report.warnings),
        },
    }


def run(db, registry, feeds, cutoff, watchlist=(), snapshot_id=None):
    require(cutoff.tzinfo is not None, "cutoff_timezone")
    watchlist = tokens(list(watchlist), "watchlist")
    registry_id = stable_id("registry", [asdict(registry.sources[s]) for s in sorted(registry.sources)])
    key = stable_id("daily", 1, "fixture", stamp(cutoff), watchlist, registry_id)
    start = time.perf_counter()

    def record(outcome):
        elapsed = round((time.perf_counter() - start) * 1000, 3)
        db.execute("INSERT INTO jobs(run_key,outcome,duration_ms) VALUES(?,?,?)", (key, outcome, elapsed))
        return {"correlation_id": key, "outcome": outcome, "duration_ms": elapsed}

    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            cached = db.execute("SELECT body,snapshot FROM editions WHERE run_key=?", (key,)).fetchone()
            if cached:
                require(snapshot_id is None or snapshot_id == cached[1], "edition_snapshot_conflict")
                return json.loads(cached[0]), record("cached")
            if snapshot_id is None:
                snapshot = load_snapshot(registry, feeds)
                store.save_snapshot(db, snapshot, registry_id)
                snapshot_id = snapshot.snapshot_id
            else:
                archived = db.execute("SELECT registry FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
                require(archived is not None, "snapshot", "source_unavailable")
                require(archived[0] == registry_id, "snapshot_registry", "permission_denied")
            brief = build(db, registry, snapshot_id, cutoff, key, watchlist)
            db.execute(
                "INSERT INTO editions VALUES (?, ?, ?, ?)",
                (key, stamp(cutoff), snapshot_id, canonical(brief)),
            )
            return brief, record(brief["status"])
    except BriefError as error:
        with db:
            record(error.code)
        raise


def display_time(value):
    return instant(value).astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def render(brief):
    lines = [
        f"Indian market brief | {display_time(brief['as_of'])} | synthetic fixture",
        f"Coverage {brief['counts']['sources_healthy']}/{brief['counts']['sources_expected']}",
    ]
    for kind, heading in (("fact", "Facts"), ("opinion", "Opinion"), ("unverified", "Unverified")):
        lines.extend(["", heading])
        selected = [c for c in brief["claims"] if c["kind"] == kind]
        if not selected:
            lines.append("  No items.")
        for claim in selected:
            source = claim["citations"][0]
            lines.append(
                f"  [{claim['category']}] {claim['text']} — {source['source_name']}, "
                f"{display_time(source['published_at'])} ({source['source_url']})"
            )
    if brief["calendar"]:
        lines.extend(["", "Announced calendar"])
        by_id = {c["claim_id"]: c for c in brief["claims"]}
        for entry in brief["calendar"]:
            citation = by_id[entry["claim_id"]]["citations"][0]
            lines.append(
                f"  {display_time(entry['scheduled_for'])} — {citation['title']} "
                f"({citation['source_name']}, {display_time(citation['published_at'])})"
            )
    for warning in brief["coverage"]["warnings"]:
        lines.append(f"Coverage warning | {warning['source_id']} | {warning['code']}")
    if brief["counts"]["omitted_stories"]:
        lines.append(f"Additional stories omitted: {brief['counts']['omitted_stories']}")
    return "\n".join(lines)

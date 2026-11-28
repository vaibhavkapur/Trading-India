"""Generate the committed, entirely fictional API responses with no randomness."""

import hashlib
import json
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-11-26"
OFFSET = "+05:30"


def at(hour, day=DAY):
    return f"{day}T{hour}:00{OFFSET}"


def article(
    source,
    slug,
    title,
    quote,
    hour,
    tags,
    *,
    kind="fact",
    symbols=(),
    origin=None,
    scheduled=None,
    effective=None,
    received=None,
    published=None,
):
    pub = published or at(hour)
    obs = received or pub
    ident = f"{source}-{slug}"
    return {
        "schema_version": 1,
        "kind": kind,
        "event_time": effective or pub,
        "observed_at": obs,
        "ingested_at": (datetime.fromisoformat(obs) + timedelta(seconds=2)).isoformat(),
        "tags": tags,
        "instruments": list(symbols),
        "origin_story": origin,
        "scheduled_for": scheduled,
        "evidence": {
            "schema_version": 1,
            "kind": "passage",
            "evidence_id": "ev-" + ident,
            "document_id": ident,
            "version_id": ident + "@1",
            "revision": 1,
            "source_id": source,
            "source_url": f"fixture://{source}/{slug}",
            "title": title,
            "published_at": pub,
            "hash": "sha256:" + hashlib.sha256(quote.encode()).hexdigest(),
            "start": 0,
            "end": len(quote),
            "quote": quote,
            "locator": None,
        },
    }


def generate():
    names = {
        "rbi": "RBI fixture desk",
        "nse": "NSE fixture disclosures",
        "bse": "BSE fixture disclosures",
        "issuer": "Saffron Motors fixture releases",
        "desk": "Synthetic market desk",
        "statistics": "Synthetic statistics office",
    }
    earnings = "Saffron Motors reported quarterly profit of INR 12.40 crore."
    rows = {
        "rbi": [
            article(
                "rbi",
                "liquidity",
                "Liquidity bulletin",
                "The fixture RBI bulletin announced a liquidity review.",
                "09:00",
                ["macro"],
            )
        ],
        "nse": [
            article(
                "nse",
                "payout",
                "Dividend disclosure",
                "Saffron Motors declared a dividend of INR 1.25 per share.",
                "11:15",
                [],
                symbols=["saffron-motors"],
            )
        ],
        "issuer": [
            article(
                "issuer",
                "results",
                "Quarterly earnings",
                earnings,
                "10:00",
                ["earnings"],
                symbols=["saffron-motors"],
                origin="saffron-q2-results",
            )
        ],
        "desk": [
            article(
                "desk",
                "earnings-copy",
                "Results roundup",
                "Quarterly profit at Saffron Motors was INR 12.40 crore.",
                "10:20",
                ["earnings"],
                origin="saffron-q2-results",
                symbols=["saffron-motors"],
            ),
            article(
                "desk",
                "sector-view",
                "Industrial sector outlook",
                "The fixture analyst expects stronger orders for manufacturers.",
                "12:00",
                [],
                kind="opinion",
            ),
            article(
                "desk",
                "plant-rumor",
                "Unconfirmed plant report",
                "A desk correspondent heard that Saffron Motors may add a plant.",
                "13:00",
                ["sector"],
                kind="unverified",
                symbols=["saffron-motors"],
            ),
            article(
                "desk",
                "late-arrival",
                "Late filing summary",
                "The fixture industry survey counted eight respondents.",
                "15:00",
                ["sector"],
                received=at("17:15"),
            ),
        ],
        "statistics": [
            article(
                "statistics",
                "release-calendar",
                "Price index release",
                "The statistics office scheduled its next price index release for 27 November.",
                "14:00",
                ["macro"],
                scheduled=at("10:00", "2026-11-27"),
            ),
            article(
                "statistics",
                "price-index",
                "Price index release outcome",
                "The fixture price index rose 2.30 percent year on year.",
                "10:00",
                ["macro"],
                published=at("10:00", "2026-11-27"),
            ),
        ],
    }
    sources = [
        {
            "source_id": sid,
            "name": name,
            "priority": 10 if sid == "desk" else 1,
            "freshness_minutes": 120,
            "format": "rss" if sid == "statistics" else "api-json",
            "capability": "fixture-read",
            "rights": "synthetic-only",
        }
        for sid, name in names.items()
    ]
    save(
        ROOT / "config/sources.v1.json",
        {"schema_version": 1, "mode": "fixture", "daily_cutoff_ist": "17:00", "sources": sources},
    )
    for sid, events in rows.items():
        checks = [{"at": at("16:50", day), "status": "ok"} for day in (DAY, "2026-11-27")]
        if sid == "statistics":
            write_statistics_rss(events, checks)
            continue
        save(
            ROOT / f"fixtures/feeds/{sid}.json",
            {"schema_version": 1, "source_id": sid, "checks": checks, "events": events},
        )


def write_statistics_rss(events, checks):
    ns = "urn:market-intelligence:fixture:v1"
    ET.register_namespace("m", ns)
    m = "{" + ns + "}"
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel", {m + "source": "statistics", m + "version": "1"})
    for field, value in (
        ("title", "Synthetic statistics office"),
        ("link", "fixture://statistics/index"),
        ("description", "Synthetic release calendar and economic releases."),
    ):
        ET.SubElement(channel, field).text = value
    for check in checks:
        ET.SubElement(channel, m + "check", check)
    for event in events:
        item = ET.SubElement(channel, "item")
        e = event["evidence"]
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = e["document_id"]
        for field, val in (
            ("link", e["source_url"]),
            ("title", e["title"]),
            ("description", e["quote"]),
            ("pubDate", format_datetime(datetime.fromisoformat(e["published_at"]))),
            (m + "eventTime", event["event_time"]),
            (m + "kind", event["kind"]),
            (m + "observedAt", event["observed_at"]),
            (m + "ingestedAt", event["ingested_at"]),
            (m + "scheduledFor", event["scheduled_for"]),
        ):
            if val is not None:
                ET.SubElement(item, field).text = val
        for tag in event["tags"]:
            ET.SubElement(item, "category").text = tag
    ET.indent(root)
    (ROOT / "fixtures/feeds/statistics.xml").write_bytes(
        ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    )


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    generate()

"""Version 1 contracts and canonical representations for offline market briefs."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
VERSION = 1


class BriefError(Exception):
    """Messages contain static field names or public error codes only."""

    def __init__(self, code: str, field: str):
        self.code = code
        self.field = field
        super().__init__(f"{code}: {field}")


def require(ok, field, code="invalid_input"):
    if not ok:
        raise BriefError(code, field)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    try:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        raise BriefError("invalid_input", "utf8_text") from None


def stable_id(kind, *fields):
    return f"{kind}-{digest(canonical(fields))[:24]}"


def schema(row):
    require(isinstance(row, dict), "object")
    require(type(row.get("schema_version")) is int and row["schema_version"] == VERSION, "schema_version")


def string(value, field, limit=1024):
    require(
        isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value and value.isprintable(),
        field,
    )
    return value


def token(value, field):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", value), field)
    return value


def tokens(values, field):
    require(isinstance(values, list), field)
    return tuple(sorted({token(v, field) for v in values}))


def instant(value):
    require(isinstance(value, str), "timestamp")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        require(parsed.tzinfo is not None, "timestamp_offset")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        raise BriefError("invalid_input", "timestamp") from None


def stamp(dt):
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def normalize(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


@dataclass(frozen=True)
class Source:
    source_id: str
    name: str
    priority: int
    freshness_minutes: int
    format: str


@dataclass(frozen=True)
class MarketEvent:
    schema_version: int
    event_id: str
    story_id: str
    source_id: str
    event_time: str
    published_at: str
    observed_at: str
    ingested_at: str
    available_at: str
    scheduled_for: str | None
    kind: str
    tags: tuple[str, ...]
    instruments: tuple[str, ...]
    evidence: dict
    mode: str = "fixture"

    @classmethod
    def parse(cls, row, source_id):
        schema(row)
        evidence = research_evidence(row.get("evidence"), source_id, row.get("document_text"))
        published = evidence["published_at"]
        effective, observed, ingested = (
            stamp(instant(row.get(key))) for key in ("event_time", "observed_at", "ingested_at")
        )
        require(published <= observed <= ingested, "event_chronology")
        kind = row.get("kind")
        require(kind in ("fact", "opinion", "unverified"), "kind")
        tags = tokens(row.get("tags"), "tags")
        instruments = tokens(row.get("instruments"), "instruments")
        schedule = row.get("scheduled_for")
        if schedule is not None:
            schedule = stamp(instant(schedule))
            require(schedule > effective and kind == "fact", "scheduled_for")
        origin = row.get("origin_story")
        if origin is None:
            # Keep quantities, sign and punctuation intact when matching unattributed copies.
            origin = ["text", effective, " ".join(evidence["quote"].casefold().split())]
        else:
            origin = ["origin", token(origin, "origin_story")]
        embargo = row.get("embargo_until")
        available = max(effective, ingested, stamp(instant(embargo)) if embargo is not None else published)
        return cls(
            VERSION,
            stable_id("event", source_id, evidence["evidence_id"]),
            stable_id("story", origin, kind),
            source_id,
            effective,
            published,
            observed,
            ingested,
            available,
            schedule,
            kind,
            tags,
            instruments,
            evidence,
        )


def research_evidence(row, source_id, document_text=None):
    """Decode a passage from the sibling financial-research-agent Evidence v1 contract."""
    schema(row)
    require(
        row.get("kind") == "passage" and row.get("locator") is None, "evidence_kind", "missing_capability"
    )
    require(row.get("source_id") == source_id, "evidence_source", "permission_denied")
    quote = string(row.get("quote"), "quote", 600)
    for field in ("evidence_id", "version_id", "document_id", "title"):
        string(row.get(field), field, 300)
    require(type(row.get("revision")) is int and row["revision"] > 0, "revision")
    require(isinstance(row.get("hash"), str) and re.fullmatch(r"sha256:[0-9a-f]{64}", row["hash"]), "hash")
    require(
        type(row.get("start")) is int
        and type(row.get("end")) is int
        and row["start"] >= 0
        and row["end"] - row["start"] == len(quote),
        "span",
    )
    document = quote if document_text is None else document_text
    require(
        isinstance(document, str)
        and row["hash"] == "sha256:" + digest(document)
        and document[row["start"] : row["end"]] == quote,
        "evidence_integrity",
    )
    url = string(row.get("source_url"), "source_url")
    require(
        re.fullmatch(rf"fixture://{re.escape(source_id)}/[a-z0-9-]+", url), "source_url", "permission_denied"
    )
    fields = (
        "schema_version",
        "kind",
        "evidence_id",
        "version_id",
        "document_id",
        "revision",
        "source_id",
        "source_url",
        "title",
        "hash",
        "start",
        "end",
        "quote",
    )
    return {
        **{k: row[k] for k in fields},
        "published_at": stamp(instant(row.get("published_at"))),
        "locator": None,
    }


@dataclass(frozen=True)
class DigestClaim:
    claim_id: str
    story_id: str
    kind: str
    category: str
    confidence: float | None
    text: str
    event_time: str
    citations: list[dict]
    schema_version: int = VERSION


@dataclass(frozen=True)
class CalendarEntry:
    entry_id: str
    scheduled_for: str
    claim_id: str
    schema_version: int = VERSION


@dataclass(frozen=True)
class CoverageReport:
    coverage_id: str
    sources: list[dict]
    warnings: list[dict]
    schema_version: int = VERSION

    def export(self):
        return asdict(self)

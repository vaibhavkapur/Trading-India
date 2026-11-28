from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from research_agent.domain.ids import content_hash
from research_agent.domain.models import Document

PUBLISHED = datetime(2025, 5, 21, 12, 0, tzinfo=timezone.utc)


def document(raw: bytes = b"x", **overrides: Any) -> Document:
    fields: dict[str, Any] = {
        "version_id": "doc-one@1",
        "document_id": "doc-one",
        "revision": 1,
        "issuer_id": "iss-zenfix",
        "source_id": "fixture-nse-filings",
        "source_url": "https://nse-filings.example/corporate/doc-one.html",
        "kind": "financial_results",
        "title": "Doc one",
        "published_at": PUBLISHED,
        "observed_at": PUBLISHED,
        "ingested_at": PUBLISHED,
        "media_type": "text/html",
        "hash": content_hash(raw),
        "status": "available",
        "registry_version": "test",
        "parse_status": "parsed",
    }
    fields.update(overrides)
    return Document(**fields)

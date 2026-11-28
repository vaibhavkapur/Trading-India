"""Manifest-driven ingestion of allowlisted, hash-pinned documents.

Each document is processed independently and atomically, so one bad entry is reported without
blocking the rest and a rerun of the same manifest changes nothing. Stored revisions are immutable:
changed content must arrive as a new revision that supersedes the previous one.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..adapters.embedding import Embedder
from ..adapters.fetchers import DocumentFetcher, FixtureFetcher
from ..adapters.instrument_master import InstrumentResolver
from ..adapters.parsers import ParseFailure, parse_document
from ..domain.errors import ErrorCode, ResearchError, require
from ..domain.ids import content_hash, sha256_hex, stable_id, version_id
from ..domain.models import (
    Diagnostic,
    Document,
    IngestionOutcome,
    IngestionReport,
    Manifest,
    ManifestEntry,
)
from .catalog import MetricCatalog
from .extraction import extract_facts
from .loading import check_schema_version, read_json, validate
from .ports import Chunk, Store
from .registry import Registry
from .telemetry import Timer, current_correlation_id, log

_IMMUTABLE_FIELDS = (
    "issuer_id",
    "source_id",
    "source_url",
    "kind",
    "title",
    "published_at",
    "observed_at",
    "period_end",
    "media_type",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class IngestionService:
    def __init__(
        self,
        store: Store,
        registry: Registry,
        instruments: InstrumentResolver,
        catalog: MetricCatalog,
        embedder: Embedder,
        mode: str,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.store = store
        self.registry = registry
        self.instruments = instruments
        self.catalog = catalog
        self.embedder = embedder
        self.mode = mode
        self.clock = clock

    def ingest(self, manifest_path: Path, fetcher: Optional[DocumentFetcher] = None) -> IngestionReport:
        data, raw = read_json(manifest_path, "manifest")
        check_schema_version(data, "manifest")
        manifest = validate(Manifest, data, "manifest")
        require(
            manifest.synthetic,
            ErrorCode.PERMISSION_DENIED,
            "fixture mode only ingests corpora that declare themselves synthetic",
        )
        fetcher = fetcher or FixtureFetcher(manifest_path.parent)
        started = self.clock()
        outcomes: list[IngestionOutcome] = []
        with Timer() as timer:
            for entry in manifest.documents:
                identifier = version_id(entry.document_id, entry.revision)
                try:
                    outcome = self._ingest_entry(entry, fetcher)
                except ResearchError as exc:
                    outcome = IngestionOutcome(
                        version_id=identifier, outcome="rejected", code=exc.code.value, message=exc.message
                    )
                    log("ingest.rejected", logging.WARNING, version_id=identifier, code=exc.code.value)
                outcomes.append(outcome)
        counts = Counter(o.outcome for o in outcomes)
        report = IngestionReport(
            run_id="run_" + uuid.uuid4().hex[:16],
            correlation_id=current_correlation_id(),
            status="completed_with_errors" if counts["rejected"] else "completed",
            manifest_hash=content_hash(raw),
            started_at=started,
            finished_at=self.clock(),
            counts={
                name: counts.get(name, 0) for name in ("ingested", "unchanged", "inaccessible", "rejected")
            },
            outcomes=outcomes,
        )
        self.store.save_run(report.run_id, report.started_at, report.status, report.model_dump_json())
        self.store.increment("ingest_runs")
        self.store.increment("ingest_duration_ms_total", round(timer.milliseconds))
        for outcome in outcomes:
            self.store.increment(f"ingest_documents_{outcome.outcome}")
            if outcome.outcome in ("rejected", "inaccessible") and outcome.code:
                self.store.increment(f"ingest_{outcome.outcome}_{outcome.code}")
        self.store.increment("ingest_facts", sum(o.facts for o in outcomes))
        log("ingest.completed", run_id=report.run_id, status=report.status, **report.counts)
        return report

    # --- one manifest entry ------------------------------------------------------------------

    def _ingest_entry(self, entry: ManifestEntry, fetcher: DocumentFetcher) -> IngestionOutcome:
        identifier = version_id(entry.document_id, entry.revision)
        self.registry.authorize(entry.source_id, entry.source_url, entry.kind, self.mode)
        require(
            self.instruments.has_issuer(entry.issuer_id),
            ErrorCode.INVALID_INPUT,
            f"issuer {entry.issuer_id!r} is not in the instrument master",
        )
        if entry.supersedes is not None:
            prior = self.store.get_document(entry.supersedes)
            require(
                prior is not None,
                ErrorCode.CONFLICT,
                f"{identifier} supersedes {entry.supersedes}, which has not been ingested",
            )
            require(
                prior.issuer_id == entry.issuer_id and prior.kind == entry.kind,
                ErrorCode.CONFLICT,
                "a revision must keep the issuer and document kind of the version it supersedes",
            )
            require(
                entry.published_at >= prior.published_at,
                ErrorCode.INVALID_INPUT,
                "a revision cannot be published before the version it supersedes",
            )

        raw, reason = self._content(entry, fetcher)
        existing = self.store.get_document(identifier)
        if existing is not None and existing.status == "available":
            if raw is None and reason != "integrity_mismatch":
                return IngestionOutcome(version_id=identifier, outcome="unchanged")  # stored copy stays valid
            same = raw is not None and content_hash(raw) == existing.hash
            same = same and all(getattr(existing, name) == getattr(entry, name) for name in _IMMUTABLE_FIELDS)
            require(
                same,
                ErrorCode.CONFLICT,
                f"{identifier} is already stored with different content or metadata; publish a new revision instead",
            )
            return IngestionOutcome(version_id=identifier, outcome="unchanged")

        common = {
            "version_id": identifier,
            "document_id": entry.document_id,
            "revision": entry.revision,
            "supersedes": entry.supersedes,
            "ingested_at": self.clock(),
            "registry_version": self.registry.version,
            **{name: getattr(entry, name) for name in _IMMUTABLE_FIELDS},
        }
        if raw is None:
            if existing is not None and existing.access_reason == reason:
                return IngestionOutcome(version_id=identifier, outcome="unchanged", code=reason)
            document = Document(
                status="inaccessible", access_reason=reason, parse_status="not_applicable", **common
            )
            self.store.save_document(document, None, None, [], [], [])
            return IngestionOutcome(
                version_id=identifier, outcome="inaccessible", code=reason, message=entry.access.detail
            )

        document = Document(status="available", hash=content_hash(raw), parse_status="parsed", **common)
        try:
            parsed = parse_document(entry.media_type, raw)
        except ParseFailure as failure:
            document = document.model_copy(
                update={
                    "parse_status": "unparsed",
                    "diagnostics": [Diagnostic(code=failure.code, message=failure.message)],
                }
            )
            self.store.save_document(document, raw, None, [], [], [])
            return IngestionOutcome(version_id=identifier, outcome="ingested", diagnostics=[failure.code])

        extraction = extract_facts(parsed, document, self.catalog)
        document = document.model_copy(update={"diagnostics": extraction.diagnostics})
        chunks = []
        for ordinal, block in enumerate(parsed.blocks):
            text = parsed.canonical_text[block.start : block.end]
            chunks.append(
                Chunk(
                    chunk_id=stable_id("chk", identifier, block.start, block.end),
                    version_id=identifier,
                    ordinal=ordinal,
                    kind=block.kind,
                    start=block.start,
                    end=block.end,
                    text=text,
                    context=block.context,
                    vector=self.embedder.embed(f"{block.context} {text}"),
                )
            )
        self.store.save_document(
            document, raw, parsed.canonical_text, chunks, extraction.facts, extraction.evidence
        )
        return IngestionOutcome(
            version_id=identifier,
            outcome="ingested",
            facts=len(extraction.facts),
            chunks=len(chunks),
            diagnostics=sorted({d.code for d in extraction.diagnostics}),
        )

    @staticmethod
    def _content(entry: ManifestEntry, fetcher: DocumentFetcher) -> tuple[Optional[bytes], Optional[str]]:
        """Return verified bytes, or ``None`` with the reason the content cannot be trusted."""
        if entry.access.status == "unavailable":
            return None, entry.access.reason
        try:
            raw = fetcher.fetch(entry.path or "")
        except ResearchError as exc:
            if exc.code is not ErrorCode.SOURCE_UNAVAILABLE:
                raise
            return None, "content_missing"
        if sha256_hex(raw) != entry.sha256:
            return None, "integrity_mismatch"
        return raw, None

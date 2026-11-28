"""Evidence resolution and integrity verification.

A citation is only served after proving the chain end to end: the stored bytes still match the
pinned hash, the canonical text is re-derived from those bytes, and the quote is exactly the
cited span. Any break fails closed with ``integrity_error``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Optional

from ..adapters.parsers import ParseFailure, parse_document
from ..domain.errors import ErrorCode, ResearchError
from ..domain.ids import content_hash
from ..domain.models import Document, Evidence
from .ports import Chunk, Store


def passage_evidence(document: Document, chunk: Chunk) -> Evidence:
    if document.hash is None:
        raise ResearchError(ErrorCode.INTEGRITY_ERROR, f"{document.version_id} has no content to cite")
    return Evidence(
        evidence_id=chunk.chunk_id,
        kind="passage",
        version_id=document.version_id,
        document_id=document.document_id,
        revision=document.revision,
        source_id=document.source_id,
        source_url=document.source_url,
        title=document.title,
        published_at=document.published_at,
        hash=document.hash,
        start=chunk.start,
        end=chunk.end,
        quote=chunk.text,
    )


class EvidenceService:
    def __init__(self, store: Store) -> None:
        self.store = store

    def resolve(self, evidence_id: str, as_of: Optional[datetime] = None) -> Evidence:
        """Return verified evidence. With ``as_of``, evidence published later is reported as absent."""
        evidence = self.store.get_evidence(evidence_id)
        if evidence is None:
            chunk = self.store.get_chunk(evidence_id)
            document = self.store.get_document(chunk.version_id) if chunk else None
            if chunk is None or document is None:
                raise ResearchError(ErrorCode.NOT_FOUND, "no such evidence")
            evidence = passage_evidence(document, chunk)
        if as_of is not None and evidence.published_at > as_of:
            raise ResearchError(ErrorCode.NOT_FOUND, "no such evidence")
        self.verify([evidence])
        return evidence

    def verify(self, items: Iterable[Evidence]) -> None:
        verified_text: dict[str, str] = {}
        for evidence in items:
            if evidence.version_id not in verified_text:
                verified_text[evidence.version_id] = self._verified_canonical_text(evidence.version_id)
            text = verified_text[evidence.version_id]
            document = self.store.get_document(evidence.version_id)
            problem = None
            if document is None or document.hash != evidence.hash:
                problem = "the cited document hash does not match the stored revision"
            elif (
                not 0 <= evidence.start < evidence.end <= len(text)
                or text[evidence.start : evidence.end] != evidence.quote
            ):
                problem = "the quote is not the cited span of the document"
            elif evidence.locator is not None and (
                evidence.locator.row_label not in evidence.quote or evidence.locator.caption not in text
            ):
                problem = "the table locator does not match the cited row"
            if problem:
                raise ResearchError(
                    ErrorCode.INTEGRITY_ERROR,
                    f"evidence {evidence.evidence_id} failed verification: {problem}",
                )

    def _verified_canonical_text(self, version_id: str) -> str:
        document = self.store.get_document(version_id)
        content = self.store.get_content(version_id)
        if document is None or content is None or document.status != "available":
            raise ResearchError(ErrorCode.INTEGRITY_ERROR, f"{version_id} has no verifiable content")
        raw, stored_text = content
        if content_hash(raw) != document.hash:
            raise ResearchError(
                ErrorCode.INTEGRITY_ERROR, f"stored bytes of {version_id} no longer match their hash"
            )
        try:
            derived = parse_document(document.media_type, raw).canonical_text
        except ParseFailure as failure:
            raise ResearchError(
                ErrorCode.INTEGRITY_ERROR, f"{version_id} can no longer be parsed"
            ) from failure
        if derived != stored_text:
            raise ResearchError(
                ErrorCode.INTEGRITY_ERROR,
                f"stored text of {version_id} differs from its source; re-ingest it",
            )
        return stored_text

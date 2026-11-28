"""Storage port. Services depend on this surface, not on a particular database."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Protocol

from ..domain.models import Document, Evidence, FinancialFact


@dataclass(frozen=True)
class Chunk:
    """A searchable passage: a span of a document's canonical text plus its embedding."""

    chunk_id: str
    version_id: str
    ordinal: int
    kind: str
    start: int
    end: int
    text: str
    context: str
    vector: list[float]


class Store(Protocol):
    def initialize(self) -> None: ...

    def save_document(
        self,
        document: Document,
        raw: Optional[bytes],
        canonical_text: Optional[str],
        chunks: Sequence[Chunk],
        facts: Sequence[FinancialFact],
        evidence: Sequence[Evidence],
    ) -> None: ...

    def get_document(self, version_id: str) -> Optional[Document]: ...

    def get_content(self, version_id: str) -> Optional[tuple[bytes, str]]: ...

    def list_documents(
        self, issuer_id: Optional[str] = None, as_of: Optional[datetime] = None
    ) -> list[Document]: ...

    def facts_for_versions(self, version_ids: Sequence[str]) -> list[FinancialFact]: ...

    def chunks_for_versions(self, version_ids: Sequence[str]) -> list[Chunk]: ...

    def get_chunk(self, chunk_id: str) -> Optional[Chunk]: ...

    def get_evidence(self, evidence_id: str) -> Optional[Evidence]: ...

    def save_brief(self, brief_id: str, body: str, created_at: datetime) -> None: ...

    def get_brief(self, brief_id: str) -> Optional[str]: ...

    def save_run(self, run_id: str, started_at: datetime, status: str, body: str) -> None: ...

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]: ...

    def increment(self, name: str, by: int = 1) -> None: ...

    def counters(self) -> dict[str, int]: ...

    def stats(self) -> dict[str, Any]: ...

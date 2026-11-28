"""Document fetching port.

Only a local fixture fetcher exists. No network fetcher is implemented: collecting exchange or
company documents requires confirmed data rights, so any other mode fails closed in ``config``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..domain.errors import ErrorCode, ResearchError

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024


class DocumentFetcher(Protocol):
    def fetch(self, path: str) -> bytes: ...


class FixtureFetcher:
    """Reads hash-pinned bytes from below a fixture directory. Never touches the network."""

    def __init__(self, base_dir: Path) -> None:
        self._base = base_dir.resolve()

    def fetch(self, path: str) -> bytes:
        candidate = (self._base / path).resolve()
        try:
            candidate.relative_to(self._base)
        except ValueError as exc:
            raise ResearchError(
                ErrorCode.INVALID_INPUT, "document path escapes the fixture directory", {"path": path}
            ) from exc
        if not candidate.is_file():
            raise ResearchError(
                ErrorCode.SOURCE_UNAVAILABLE, "document content is not present", {"path": path}
            )
        if candidate.stat().st_size > MAX_DOCUMENT_BYTES:
            raise ResearchError(
                ErrorCode.INVALID_INPUT, f"document exceeds {MAX_DOCUMENT_BYTES} bytes", {"path": path}
            )
        try:
            return candidate.read_bytes()
        except OSError as exc:
            raise ResearchError(
                ErrorCode.SOURCE_UNAVAILABLE, "document content could not be read", {"path": path}
            ) from exc

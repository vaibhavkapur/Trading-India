"""Allowlisted source registry.

A document is only ingested when its declared source is registered, enabled for the current mode,
permitted to publish that kind of document, and its URL sits under one of the source's HTTPS
prefixes. Real exchange sources are listed but disabled until data rights are confirmed.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..domain.errors import ErrorCode, ResearchError
from ..domain.models import SourceEntry, SourceRegistry
from .loading import load_model


def _split(url: str) -> tuple[str, str]:
    """Return (host, path) for a plain HTTPS URL, or raise ``ValueError``."""
    if any(ch.isspace() or ord(ch) < 32 for ch in url) or "\\" in url:
        raise ValueError("URL contains whitespace, control characters or backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL is malformed") from exc
    if parts.scheme != "https":
        raise ValueError("only https URLs are accepted")
    if parts.username is not None or parts.password is not None or port is not None:
        raise ValueError("credentials and explicit ports are not accepted in source URLs")
    host = parts.hostname or ""
    # `hostname` is already lowercased by urlsplit, so the case check uses the raw authority.
    if not host or not host.isascii() or parts.netloc != host or host.endswith("."):
        raise ValueError("host must be a lowercase ASCII name")
    path = parts.path or "/"
    decoded = unquote(path)
    if "%" in decoded or ".." in decoded.split("/") or "//" in path:
        raise ValueError("path traversal or double encoding is not accepted")
    return host, decoded


class Registry:
    def __init__(self, registry: SourceRegistry) -> None:
        self._registry = registry
        self._sources = {}
        for source in registry.sources:
            if source.source_id in self._sources:
                raise ResearchError(ErrorCode.INVALID_INPUT, f"duplicate source_id {source.source_id!r}")
            for prefix in source.url_prefixes:
                try:
                    _, path = _split(prefix)
                except ValueError as exc:
                    raise ResearchError(
                        ErrorCode.INVALID_INPUT,
                        f"source {source.source_id!r} has an invalid URL prefix: {exc}",
                    ) from exc
                if not path.endswith("/") or "?" in prefix or "#" in prefix:
                    raise ResearchError(
                        ErrorCode.INVALID_INPUT,
                        f"source {source.source_id!r} prefixes must end with '/' and carry no query or fragment",
                    )
            self._sources[source.source_id] = source

    @classmethod
    def load(cls, path: Path) -> Registry:
        registry, _ = load_model(SourceRegistry, path, "source registry")
        return cls(registry)

    @property
    def version(self) -> str:
        return self._registry.registry_version

    @property
    def model(self) -> SourceRegistry:
        return self._registry

    def authorize(self, source_id: str, source_url: str, kind: str, mode: str) -> SourceEntry:
        source = self._sources.get(source_id)
        if source is None:
            raise ResearchError(
                ErrorCode.SOURCE_NOT_ALLOWLISTED, f"source {source_id!r} is not in the registry"
            )
        if source.access == "disabled":
            raise ResearchError(
                ErrorCode.PERMISSION_DENIED,
                f"source {source_id!r} is registered but disabled until data rights are confirmed",
            )
        if source.access != mode:
            raise ResearchError(
                ErrorCode.PERMISSION_DENIED, f"source {source_id!r} is not enabled for mode {mode!r}"
            )
        if kind not in source.document_kinds:
            raise ResearchError(
                ErrorCode.SOURCE_NOT_ALLOWLISTED,
                f"source {source_id!r} is not allowlisted for {kind!r} documents",
            )
        try:
            host, path = _split(source_url)
        except ValueError as exc:
            raise ResearchError(ErrorCode.SOURCE_NOT_ALLOWLISTED, f"source_url rejected: {exc}") from exc
        for prefix in source.url_prefixes:
            prefix_host, prefix_path = _split(prefix)
            if host == prefix_host and path.startswith(prefix_path):
                return source
        raise ResearchError(
            ErrorCode.SOURCE_NOT_ALLOWLISTED,
            f"source_url is outside the allowlisted prefixes of {source_id!r}",
        )

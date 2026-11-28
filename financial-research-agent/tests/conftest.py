"""Shared fixtures. Every test runs offline against the generated synthetic corpus."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import pytest

from research_agent.config import PROJECT_ROOT, Settings, load_settings
from research_agent.container import Container, build_container

FILINGS = PROJECT_ROOT / "fixtures" / "filings"


def settings_for(db_path: Path, **overrides: Any) -> Settings:
    """Default settings (an empty environment), pointed at a throwaway store."""
    return replace(load_settings({}), db_path=db_path, **overrides)


@pytest.fixture(scope="session")
def golden() -> dict[str, Any]:
    return json.loads((PROJECT_ROOT / "fixtures" / "golden" / "golden.v1.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> Container:
    """The whole fixture corpus, ingested once. Tests must treat it as read-only."""
    box = build_container(settings_for(tmp_path_factory.mktemp("corpus") / "research.sqlite"))
    box.store.initialize()
    box.ingestion.ingest(box.settings.manifest)
    return box


@pytest.fixture
def empty_box(tmp_path: Path) -> Container:
    box = build_container(settings_for(tmp_path / "research.sqlite"))
    box.store.initialize()
    return box


@pytest.fixture
def corpus_copy(tmp_path: Path) -> Callable[..., Path]:
    """Copy the fixture corpus somewhere writable and optionally edit its manifest.

    Returns the path of the manifest. ``edit`` receives the parsed manifest and mutates it.
    """

    def make(edit: Callable[[dict[str, Any]], None] = lambda manifest: None, name: str = "filings") -> Path:
        target = tmp_path / name
        if not target.exists():
            shutil.copytree(FILINGS, target)
        manifest_path = target / "manifest.v1.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        edit(manifest)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest_path

    return make


def entry(manifest: dict[str, Any], document_id: str, revision: int = 1) -> dict[str, Any]:
    return next(
        d for d in manifest["documents"] if d["document_id"] == document_id and d["revision"] == revision
    )


def only(manifest: dict[str, Any], *version_ids: str) -> None:
    """Keep just the named revisions, in the order given."""
    by_id = {f"{d['document_id']}@{d['revision']}": d for d in manifest["documents"]}
    manifest["documents"] = [by_id[v] for v in version_ids]

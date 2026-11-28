"""Wires adapters to services from validated settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .adapters.embedding import HashingEmbedder
from .adapters.instrument_master import FixtureInstrumentMaster
from .adapters.sqlite_store import SqliteStore
from .config import Settings, load_settings
from .services.brief import BriefService
from .services.catalog import MetricCatalog
from .services.evidence import EvidenceService
from .services.ingestion import IngestionService
from .services.registry import Registry
from .services.search import SearchService


@dataclass
class Container:
    settings: Settings
    store: SqliteStore
    registry: Registry
    instruments: FixtureInstrumentMaster
    catalog: MetricCatalog
    ingestion: IngestionService
    search: SearchService
    evidence: EvidenceService
    briefs: BriefService


def build_container(settings: Optional[Settings] = None) -> Container:
    settings = settings or load_settings()
    store = SqliteStore(settings.db_path)
    registry = Registry.load(settings.source_registry)
    instruments = FixtureInstrumentMaster.load(settings.instrument_master)
    catalog = MetricCatalog.load(settings.metric_catalog)
    embedder = HashingEmbedder()
    search = SearchService(store, embedder, instruments)
    evidence = EvidenceService(store)
    return Container(
        settings=settings,
        store=store,
        registry=registry,
        instruments=instruments,
        catalog=catalog,
        ingestion=IngestionService(store, registry, instruments, catalog, embedder, settings.mode),
        search=search,
        evidence=evidence,
        briefs=BriefService(
            store, instruments, catalog, search, evidence, settings.stale_after_days, settings.mode
        ),
    )

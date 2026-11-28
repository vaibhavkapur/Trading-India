"""Fixture input provider: reads synthetic inputs from local files only.

This is the only provider in the MVP. It never touches the network. A
credentialed broker provider would be a separate module implementing the
same ``load`` contract; none exists yet.

Failure handling is deliberately asymmetric:

* A problem with one account's snapshot (missing file, bad schema version,
  invalid body) is recorded against that account. The run continues and the
  aggregate is reported as partial.
* A problem with shared reference data (manifest, instrument master, quotes,
  sector map, history) raises, because no trustworthy number can be produced
  without it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from cross_broker_risk.adapters import contracts as c
from cross_broker_risk.adapters.history import PriceHistory
from cross_broker_risk.domain.historical import HistorySource
from cross_broker_risk.domain.models import (
    AccountInput,
    AccountRef,
    Instrument,
    Quote,
    SourceFailure,
    TradingMode,
)
from cross_broker_risk.errors import ErrorCode, RiskEngineError

_SCENARIO_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,47}")


@dataclass(frozen=True)
class InputDocument:
    """Provenance of one input document used in a run."""

    kind: str
    path: str
    schema_version: Optional[str]
    source: Optional[str]
    effective: Optional[str]
    ingested_at: Optional[datetime]
    sha256: str


@dataclass(frozen=True)
class RiskInputs:
    scenario_id: str
    description: str
    mode: TradingMode
    valuation_time: datetime
    accounts: tuple[AccountInput, ...]
    instruments: Mapping[str, Instrument]
    quotes: Mapping[str, Quote]
    sectors: Mapping[str, str]
    history: Optional[HistorySource]
    documents: tuple[InputDocument, ...]


class FixtureInputProvider:
    def __init__(
        self, fixture_root: Path, max_input_file_bytes: int, max_positions_per_snapshot: int
    ) -> None:
        self._root = fixture_root.resolve()
        self._max_bytes = max_input_file_bytes
        self._max_positions = max_positions_per_snapshot

    @property
    def root(self) -> Path:
        return self._root

    def list_scenarios(self) -> list[str]:
        scenarios = self._root / "scenarios"
        if not scenarios.is_dir():
            return []
        return sorted(p.parent.name for p in scenarios.glob("*/manifest.json"))

    def load(self, scenario_id: str) -> RiskInputs:
        # Checked before the id is used in a path, so it cannot traverse.
        if not _SCENARIO_ID.fullmatch(scenario_id):
            raise RiskEngineError(ErrorCode.INVALID_INPUT, "scenario id is not well formed")
        manifest_path = f"scenarios/{scenario_id}/manifest.json"
        if not (self._root / manifest_path).is_file():
            raise RiskEngineError(ErrorCode.SOURCE_UNAVAILABLE, f"unknown scenario '{scenario_id}'")

        documents: list[InputDocument] = []
        raw = self._read(manifest_path)
        manifest = c.parse_document(
            raw, c.ScenarioManifestV1, c.SCENARIO_MANIFEST_V1, manifest_path
        )
        if manifest.scenario_id != scenario_id:
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{manifest_path}: scenario_id does not match its folder"
            )
        if manifest.mode is not TradingMode.FIXTURE:
            raise RiskEngineError(
                ErrorCode.CAPABILITY_MISSING,
                f"the fixture provider cannot serve a '{manifest.mode.value}' scenario",
            )
        documents.append(
            InputDocument(
                "manifest", manifest_path, manifest.schema_version, None, None, None, _sha256(raw)
            )
        )

        raw = self._read(manifest.instruments)
        master = c.parse_document(
            raw, c.InstrumentMasterV1, c.INSTRUMENT_MASTER_V1, manifest.instruments
        )
        documents.append(
            InputDocument(
                "instrument_master",
                manifest.instruments,
                master.schema_version,
                master.source,
                master.effective_date.isoformat(),
                master.ingested_at,
                _sha256(raw),
            )
        )

        raw = self._read(manifest.quotes)
        quote_set = c.parse_document(raw, c.QuoteSetV1, c.QUOTE_SET_V1, manifest.quotes)
        documents.append(
            InputDocument(
                "quotes",
                manifest.quotes,
                quote_set.schema_version,
                quote_set.source,
                None,
                quote_set.ingested_at,
                _sha256(raw),
            )
        )

        raw = self._read(manifest.sectors)
        sector_map = c.parse_document(raw, c.SectorMapV1, c.SECTOR_MAP_V1, manifest.sectors)
        documents.append(
            InputDocument(
                "sector_map",
                manifest.sectors,
                sector_map.schema_version,
                sector_map.source,
                sector_map.effective_date.isoformat(),
                None,
                _sha256(raw),
            )
        )

        history: Optional[HistorySource] = None
        if manifest.history is not None:
            raw = self._read(manifest.history)
            history = PriceHistory.from_csv(raw, manifest.history)
            documents.append(
                InputDocument(
                    "price_history", manifest.history, None, None, None, None, _sha256(raw)
                )
            )

        accounts: list[AccountInput] = []
        for entry in manifest.accounts:
            account = AccountRef(entry.broker, entry.account_alias)
            try:
                raw = self._read(entry.snapshot)
                snapshot_doc = c.parse_document(
                    raw, c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1, entry.snapshot
                )
                if (snapshot_doc.broker, snapshot_doc.account_alias) != (
                    entry.broker,
                    entry.account_alias,
                ):
                    raise RiskEngineError(
                        ErrorCode.INVALID_INPUT,
                        f"{entry.snapshot}: snapshot belongs to a different account",
                    )
                if len(snapshot_doc.holdings) + len(snapshot_doc.positions) > self._max_positions:
                    raise RiskEngineError(
                        ErrorCode.INVALID_INPUT,
                        f"{entry.snapshot}: more than {self._max_positions} lines",
                    )
            except RiskEngineError as exc:
                accounts.append(AccountInput(account, failure=SourceFailure(exc.code, exc.message)))
                continue
            accounts.append(AccountInput(account, snapshot=snapshot_doc.to_domain()))
            documents.append(
                InputDocument(
                    "broker_snapshot",
                    entry.snapshot,
                    snapshot_doc.schema_version,
                    snapshot_doc.source,
                    snapshot_doc.as_of.isoformat().replace("+00:00", "Z"),
                    snapshot_doc.ingested_at,
                    _sha256(raw),
                )
            )

        return RiskInputs(
            scenario_id=manifest.scenario_id,
            description=manifest.description,
            mode=manifest.mode,
            valuation_time=manifest.valuation_time,
            accounts=tuple(accounts),
            instruments=master.to_domain(),
            quotes=quote_set.to_domain(),
            sectors=dict(sector_map.sectors),
            history=history,
            documents=tuple(documents),
        )

    def _read(self, relative: str) -> bytes:
        candidate = Path(relative)
        resolved = (self._root / candidate).resolve()
        if candidate.is_absolute() or not resolved.is_relative_to(self._root):
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{relative}: path is outside the fixture root"
            )
        if not resolved.is_file():
            raise RiskEngineError(ErrorCode.SOURCE_UNAVAILABLE, f"{relative}: file not found")
        if resolved.stat().st_size > self._max_bytes:
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT,
                f"{relative}: larger than the {self._max_bytes}-byte input limit",
            )
        return resolved.read_bytes()


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()

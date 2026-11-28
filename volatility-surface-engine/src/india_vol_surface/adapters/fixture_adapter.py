"""Offline deterministic fixture adapters compatible with prerequisite project schemas."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Dict, Mapping, Optional

from pydantic import ValidationError as PydanticValidationError

from india_vol_surface.domain.contracts import SCHEMA_VERSION, ChainSnapshot, InstrumentContract
from india_vol_surface.errors import InvalidInputError, SourceUnavailableError

SCENARIO_FILENAMES: Dict[str, str] = {
    "clean": "nifty_clean_chain.json",
    "arbitrage": "nifty_arbitrage_chain.json",
    "sparse": "nifty_sparse_chain.json",
}


class FixtureInstrumentMasterAdapter:
    """Offline instrument master adapter backed by versioned synthetic JSON fixtures."""

    def __init__(self, fixture_dir: Path) -> None:
        self._fixture_dir = Path(fixture_dir)

    def load_instruments(
        self,
        *,
        underlying: str = "NSE:NIFTY",
        effective_date: Optional[date] = None,
    ) -> Mapping[str, InstrumentContract]:
        path = self._fixture_dir / "instruments.json"
        if not path.exists():
            raise SourceUnavailableError(
                f"Instrument master fixture not found at '{path}'.",
                details={"path": str(path)},
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidInputError(
                f"Malformed instrument fixture JSON at '{path}': {exc}",
                details={"path": str(path)},
            ) from exc

        schema_v = raw.get("schema_version")
        if schema_v != SCHEMA_VERSION:
            raise InvalidInputError(
                f"Unsupported instrument fixture schema_version '{schema_v}'; expected '{SCHEMA_VERSION}'.",
                details={"schema_version": schema_v, "expected": SCHEMA_VERSION},
            )

        contracts: Dict[str, InstrumentContract] = {}
        for entry in raw.get("contracts", []):
            try:
                contract = InstrumentContract.model_validate(entry)
            except PydanticValidationError as exc:
                raise InvalidInputError(
                    f"Invalid instrument contract record: {exc}",
                    details={"instrument_id": entry.get("instrument_id")},
                ) from exc
            if contract.underlying != underlying:
                continue
            if effective_date is not None:
                if effective_date < contract.effective_from:
                    continue
                if (
                    contract.effective_until is not None
                    and effective_date >= contract.effective_until
                ):
                    continue
            contracts[contract.instrument_id] = contract
        return contracts


class FixtureMarketDataAdapter:
    """Offline option-chain snapshot adapter backed by versioned synthetic JSON fixtures."""

    def __init__(self, fixture_dir: Path) -> None:
        self._fixture_dir = Path(fixture_dir)

    def list_scenarios(self) -> Dict[str, str]:
        return dict(SCENARIO_FILENAMES)

    def load_chain_snapshot(
        self,
        *,
        scenario: str = "clean",
        underlying: str = "NSE:NIFTY",
    ) -> ChainSnapshot:
        filename = SCENARIO_FILENAMES.get(scenario)
        if filename is None:
            raise SourceUnavailableError(
                f"Unknown fixture scenario '{scenario}'. Available: {', '.join(sorted(SCENARIO_FILENAMES))}.",
                details={"scenario": scenario, "available": sorted(SCENARIO_FILENAMES)},
            )
        path = self._fixture_dir / filename
        if not path.exists():
            raise SourceUnavailableError(
                f"Chain snapshot fixture not found at '{path}'.",
                details={"scenario": scenario, "path": str(path)},
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidInputError(
                f"Malformed chain snapshot JSON at '{path}': {exc}",
                details={"path": str(path)},
            ) from exc

        schema_v = raw.get("schema_version")
        if schema_v != SCHEMA_VERSION:
            raise InvalidInputError(
                f"Unsupported chain fixture schema_version '{schema_v}'; expected '{SCHEMA_VERSION}'.",
                details={"schema_version": schema_v, "expected": SCHEMA_VERSION},
            )

        try:
            snapshot = ChainSnapshot.model_validate(raw)
        except PydanticValidationError as exc:
            raise InvalidInputError(
                f"Chain snapshot failed schema validation: {exc}",
                details={"path": str(path)},
            ) from exc

        if snapshot.underlying != underlying:
            raise SourceUnavailableError(
                f"Snapshot underlying '{snapshot.underlying}' does not match requested '{underlying}'.",
                details={"requested": underlying, "found": snapshot.underlying},
            )
        return snapshot

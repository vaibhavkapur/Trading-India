"""Offline fixture provider loading versioned synthetic datasets with provenance & staleness checks."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from tax_cost_engine.domain.errors import (
    InvalidInputError,
    SourceUnavailableError,
    StaleInputError,
)
from tax_cost_engine.domain.models import (
    ContractNote,
    FeeSchedule,
    InstrumentRef,
    SourceRegister,
    TradeExecution,
)

IST = ZoneInfo("Asia/Kolkata")


class FixtureProvider:
    """Strictly offline loader for versioned synthetic fixtures."""

    def __init__(self, fixture_root: Path, *, max_source_age_days: int = 180) -> None:
        self._root = fixture_root
        self._max_source_age_days = max_source_age_days

    @property
    def fixture_root(self) -> Path:
        return self._root

    def _read_json(self, filename: str) -> tuple[dict[str, Any], str]:
        path = self._root / filename
        if not path.is_file():
            raise SourceUnavailableError(
                f"Required fixture file not found: {filename}",
                details={"filename": filename},
            )
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidInputError(
                f"Malformed JSON in fixture {filename}: {exc}",
                details={"filename": filename},
            ) from exc
        if not isinstance(payload, dict):
            raise InvalidInputError(f"Fixture {filename} must be a JSON object.")
        return payload, digest

    def load_source_register(
        self,
        *,
        as_of_ist: date | None = None,
        enforce_freshness: bool = False,
    ) -> tuple[SourceRegister, dict[str, Any]]:
        data, sha256 = self._read_json("source_register.v1.json")
        try:
            register = SourceRegister.model_validate(data)
        except ValidationError as exc:
            raise InvalidInputError(
                f"Invalid source_register.v1.json schema: {exc}",
                details={"errors": exc.errors()},
            ) from exc

        today_ist = as_of_ist or datetime.now(IST).date()
        ages = [(today_ist - e.verified_on).days for e in register.entries]
        max_age = max(ages) if ages else 0
        stale_ids = [
            e.source_id
            for e in register.entries
            if (today_ist - e.verified_on).days > self._max_source_age_days
        ]
        if enforce_freshness and stale_ids:
            raise StaleInputError(
                f"Source register contains {len(stale_ids)} stale source(s) older than {self._max_source_age_days} days.",
                details={"stale_source_ids": stale_ids, "max_age_days": max_age},
            )

        meta = {
            "file": "source_register.v1.json",
            "sha256": sha256,
            "entry_count": len(register.entries),
            "max_verification_age_days": max_age,
            "stale_source_ids": stale_ids,
            "as_of_ist": today_ist.isoformat(),
        }
        return register, meta

    def load_fee_schedules(self) -> tuple[list[FeeSchedule], str]:
        data, sha256 = self._read_json("fee_schedules.v1.json")
        raw_schedules = data.get("schedules")
        if not isinstance(raw_schedules, list):
            raise InvalidInputError("fee_schedules.v1.json must contain a 'schedules' list.")
        try:
            schedules = [FeeSchedule.model_validate(item) for item in raw_schedules]
        except ValidationError as exc:
            raise InvalidInputError(
                f"Invalid fee_schedules.v1.json entry: {exc}",
                details={"errors": exc.errors()},
            ) from exc
        return schedules, sha256

    def load_instruments(self) -> tuple[list[InstrumentRef], str]:
        data, sha256 = self._read_json("instruments.v1.json")
        raw_items = data.get("instruments")
        if not isinstance(raw_items, list):
            raise InvalidInputError("instruments.v1.json must contain an 'instruments' list.")
        try:
            items = [InstrumentRef.model_validate(item) for item in raw_items]
        except ValidationError as exc:
            raise InvalidInputError(
                f"Invalid instruments.v1.json entry: {exc}",
                details={"errors": exc.errors()},
            ) from exc
        return items, sha256

    def load_trades(
        self, filename: str = "trades_fy2025_26.v1.json"
    ) -> tuple[list[TradeExecution], str]:
        data, sha256 = self._read_json(filename)
        raw_trades = data.get("trades")
        if not isinstance(raw_trades, list):
            raise InvalidInputError(f"{filename} must contain a 'trades' list.")
        try:
            trades = [TradeExecution.model_validate(item) for item in raw_trades]
        except ValidationError as exc:
            raise InvalidInputError(
                f"Invalid trade record in {filename}: {exc}",
                details={"errors": exc.errors()},
            ) from exc
        return trades, sha256

    def load_golden_cases(self) -> tuple[list[dict[str, Any]], str]:
        data, sha256 = self._read_json("golden_charges.v1.json")
        cases = data.get("cases")
        if not isinstance(cases, list):
            raise InvalidInputError("golden_charges.v1.json must contain a 'cases' list.")
        return cases, sha256

    def load_contract_notes(
        self, filename: str = "contract_notes_synthetic.v1.json"
    ) -> tuple[list[ContractNote], str]:
        data, sha256 = self._read_json(filename)
        raw_notes = data.get("contract_notes")
        if not isinstance(raw_notes, list):
            raise InvalidInputError(f"{filename} must contain a 'contract_notes' list.")
        try:
            notes = [ContractNote.model_validate(item) for item in raw_notes]
        except ValidationError as exc:
            raise InvalidInputError(
                f"Invalid contract note in {filename}: {exc}",
                details={"errors": exc.errors()},
            ) from exc
        return notes, sha256

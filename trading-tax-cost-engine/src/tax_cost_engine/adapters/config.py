"""Validated runtime configuration with fail-closed execution mode enforcement."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from tax_cost_engine.domain.errors import CapabilityMissingError, InvalidInputError
from tax_cost_engine.domain.models import ExecutionMode

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class EngineConfig:
    mode: ExecutionMode
    fixture_root: Path
    db_path: Path
    instrument_master_manifest: Path | None
    api_host: str
    api_port: int
    source_max_age_days: int
    log_level: str

    @classmethod
    def from_env(cls, *, project_root: Path | None = None) -> EngineConfig:
        root = project_root or PROJECT_ROOT
        raw_mode = os.environ.get("TRADING_MODE", "fixture").strip().lower()
        try:
            mode = ExecutionMode(raw_mode)
        except ValueError as exc:
            raise InvalidInputError(
                f"Unsupported TRADING_MODE '{raw_mode}'. Allowed values: fixture, paper, sandbox, live_read_only.",
                details={"trading_mode": raw_mode},
            ) from exc

        if mode != ExecutionMode.FIXTURE:
            raise CapabilityMissingError(
                (
                    f"TRADING_MODE='{mode.value}' is not enabled in this offline MVP. "
                    "Only TRADING_MODE=fixture is supported; refusing to fall back or contact live hosts."
                ),
                details={"requested_mode": mode.value, "supported_modes": ["fixture"]},
            )

        fixture_raw = os.environ.get("TTCE_FIXTURE_ROOT", "fixtures")
        fixture_root = Path(fixture_raw)
        if not fixture_root.is_absolute():
            fixture_root = (root / fixture_root).resolve()

        db_raw = os.environ.get("TTCE_DB_PATH", ".local/tax_cost_engine.sqlite3")
        db_path = Path(db_raw)
        if not db_path.is_absolute():
            db_path = (root / db_path).resolve()

        im_raw = os.environ.get(
            "TTCE_INSTRUMENT_MASTER_FIXTURE",
            "../instrument-master-service/fixtures/2026-11-27/manifest.json",
        ).strip()
        im_path: Path | None = None
        if im_raw:
            candidate = Path(im_raw)
            im_path = candidate if candidate.is_absolute() else (root / candidate).resolve()

        api_host = os.environ.get("TTCE_API_HOST", "127.0.0.1").strip()
        try:
            api_port = int(os.environ.get("TTCE_API_PORT", "8030"))
            source_max_age_days = int(os.environ.get("TTCE_SOURCE_MAX_AGE_DAYS", "180"))
        except ValueError as exc:
            raise InvalidInputError(
                "TTCE_API_PORT and TTCE_SOURCE_MAX_AGE_DAYS must be integers."
            ) from exc

        if not (1 <= api_port <= 65535):
            raise InvalidInputError("TTCE_API_PORT must be between 1 and 65535.")
        if source_max_age_days < 0:
            raise InvalidInputError("TTCE_SOURCE_MAX_AGE_DAYS must be non-negative.")

        log_level = os.environ.get("TTCE_LOG_LEVEL", "INFO").strip().upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise InvalidInputError(f"Unsupported TTCE_LOG_LEVEL '{log_level}'.")

        return cls(
            mode=mode,
            fixture_root=fixture_root,
            db_path=db_path,
            instrument_master_manifest=im_path,
            api_host=api_host,
            api_port=api_port,
            source_max_age_days=source_max_age_days,
            log_level=log_level,
        )

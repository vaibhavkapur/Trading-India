"""Explicit configuration validation. The service fails closed on anything it does not support."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .domain.errors import ErrorCode, ResearchError

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Modes defined by the repository engineering contract. Only `fixture` is implemented here.
KNOWN_MODES = ("fixture", "paper", "sandbox", "live_read_only")
SUPPORTED_MODES = ("fixture",)


@dataclass(frozen=True)
class Settings:
    mode: str
    db_path: Path
    source_registry: Path
    metric_catalog: Path
    instrument_master: Path
    manifest: Path
    golden: Path
    stale_after_days: int
    log_level: str
    host: str
    port: int


def _path(env: Mapping[str, str], name: str, default: str) -> Path:
    raw = env.get(name, "").strip() or default
    path = Path(raw)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _integer(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ResearchError(ErrorCode.INVALID_INPUT, f"{name} must be an integer") from exc
    if not low <= value <= high:
        raise ResearchError(ErrorCode.INVALID_INPUT, f"{name} must be between {low} and {high}")
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    mode = env.get("TRADING_MODE", "").strip() or "fixture"
    if mode not in KNOWN_MODES:
        raise ResearchError(
            ErrorCode.INVALID_INPUT, f"TRADING_MODE={mode!r} is not one of {', '.join(KNOWN_MODES)}"
        )
    if mode not in SUPPORTED_MODES:
        raise ResearchError(
            ErrorCode.UNSUPPORTED_CAPABILITY,
            f"TRADING_MODE={mode!r} is not implemented by this project; only 'fixture' is available",
        )
    level = (env.get("FRA_LOG_LEVEL", "").strip() or "WARNING").upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ResearchError(ErrorCode.INVALID_INPUT, "FRA_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")
    host = env.get("FRA_HOST", "").strip() or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ResearchError(
            ErrorCode.PERMISSION_DENIED,
            "FRA_HOST must be a loopback address: the API has no authentication and is local-only",
        )
    return Settings(
        mode=mode,
        db_path=_path(env, "FRA_DB_PATH", ".state/research.sqlite"),
        source_registry=_path(env, "FRA_SOURCE_REGISTRY", "config/source_registry.v1.json"),
        metric_catalog=_path(env, "FRA_METRIC_CATALOG", "config/metric_catalog.v1.json"),
        instrument_master=_path(
            env, "FRA_INSTRUMENT_MASTER", "fixtures/instrument_master/instruments.v1.json"
        ),
        manifest=_path(env, "FRA_MANIFEST", "fixtures/filings/manifest.v1.json"),
        golden=_path(env, "FRA_GOLDEN", "fixtures/golden/golden.v1.json"),
        stale_after_days=_integer(env, "FRA_STALE_AFTER_DAYS", 120, 1, 3650),
        log_level=level,
        host=host,
        port=_integer(env, "FRA_PORT", 8710, 1024, 65535),
    )

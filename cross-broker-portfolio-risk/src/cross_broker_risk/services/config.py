"""Process settings (environment) and versioned configuration files.

Only ``TRADING_MODE=fixture`` is implemented. Any other mode refuses to
start: the engine never falls back to fixtures when asked for something
else, and never reaches for a production host on its own.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cross_broker_risk.adapters import contracts as c
from cross_broker_risk.domain.models import StressScenario, TradingMode
from cross_broker_risk.errors import ErrorCode, RiskEngineError

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Settings:
    mode: TradingMode
    fixture_root: Path
    config_path: Path
    stress_library_path: Path
    api_host: str
    api_port: int
    log_level: str


@dataclass(frozen=True)
class LoadedConfig:
    config: c.RiskConfigV1
    sha256: str


@dataclass(frozen=True)
class LoadedStressLibrary:
    library_id: str
    scenarios: tuple[StressScenario, ...]
    sha256: str


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    raw_mode = env.get("TRADING_MODE", "fixture")
    try:
        mode = TradingMode(raw_mode)
    except ValueError as exc:
        raise RiskEngineError(
            ErrorCode.CONFIG_INVALID, f"TRADING_MODE '{raw_mode}' is not a known mode"
        ) from exc
    if mode is not TradingMode.FIXTURE:
        raise RiskEngineError(
            ErrorCode.CAPABILITY_MISSING,
            f"TRADING_MODE '{mode.value}' is not implemented; only 'fixture' is available. "
            "Refusing to start instead of falling back.",
        )

    raw_port = env.get("CBPR_API_PORT", "8029")
    if not raw_port.isdigit() or not (1 <= int(raw_port) <= 65535):
        raise RiskEngineError(ErrorCode.CONFIG_INVALID, "CBPR_API_PORT must be a port number")

    log_level = env.get("CBPR_LOG_LEVEL", "INFO").upper()
    if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise RiskEngineError(ErrorCode.CONFIG_INVALID, "CBPR_LOG_LEVEL is not a valid level")

    def path(name: str, default: str) -> Path:
        value = Path(env.get(name, default))
        return value if value.is_absolute() else PROJECT_ROOT / value

    return Settings(
        mode=mode,
        fixture_root=path("CBPR_FIXTURE_ROOT", "fixtures"),
        config_path=path("CBPR_CONFIG_PATH", "config/risk-config.v1.json"),
        stress_library_path=path("CBPR_STRESS_LIBRARY_PATH", "config/stress-scenarios.v1.json"),
        api_host=env.get("CBPR_API_HOST", "127.0.0.1"),
        api_port=int(raw_port),
        log_level=log_level,
    )


def _read_config_file(path: Path) -> bytes:
    if not path.is_file():
        raise RiskEngineError(
            ErrorCode.CONFIG_INVALID, f"configuration file not found: {path.name}"
        )
    return path.read_bytes()


def load_risk_config(path: Path) -> LoadedConfig:
    raw = _read_config_file(path)
    try:
        config = c.parse_document(raw, c.RiskConfigV1, c.RISK_CONFIG_V1, path.name)
    except RiskEngineError as exc:
        raise RiskEngineError(ErrorCode.CONFIG_INVALID, exc.message) from exc
    return LoadedConfig(config, hashlib.sha256(raw).hexdigest())


def load_stress_library(path: Path) -> LoadedStressLibrary:
    raw = _read_config_file(path)
    try:
        library = c.parse_document(raw, c.StressLibraryV1, c.STRESS_LIBRARY_V1, path.name)
    except RiskEngineError as exc:
        raise RiskEngineError(ErrorCode.CONFIG_INVALID, exc.message) from exc
    return LoadedStressLibrary(
        library_id=library.library_id,
        scenarios=tuple(s.to_domain() for s in library.scenarios),
        sha256=hashlib.sha256(raw).hexdigest(),
    )

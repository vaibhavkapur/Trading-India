"""Agent API configuration, read from the environment.

The only mode that starts is ``fixture``. The values below marked "dev
placeholder" are public strings that exist so a clean checkout runs; they are
accepted only when every address involved is loopback.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from atp_india.errors import ConfigError

DEV_API_TOKEN = "dev-api-token"  # noqa: S105 - public dev placeholder, loopback only
DEV_AGENT_TOKEN = "dev-agent-token"  # noqa: S105 - public dev placeholder, loopback only
DEV_PLACEHOLDERS = frozenset({DEV_API_TOKEN, DEV_AGENT_TOKEN})

_UNIMPLEMENTED_MODES = frozenset({"paper", "sandbox", "live_read_only"})
_MIN_TOKEN_LENGTH = 12


@dataclass(frozen=True)
class Settings:
    mode: str
    host: str
    port: int
    api_token: str
    gate_url: str
    gate_agent_token: str
    agent_id: str
    planner: str  # "rule" or "llm"
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    max_planner_steps: int
    proposal_ttl_seconds: int
    http_timeout_seconds: float

    def __repr__(self) -> str:  # never print credentials
        return (
            f"Settings(mode={self.mode!r}, host={self.host!r}, port={self.port}, gate_url={self.gate_url!r}, "
            f"agent_id={self.agent_id!r}, planner={self.planner!r}, llm_model={self.llm_model!r})"
        )

    @property
    def uses_dev_credentials(self) -> bool:
        return self.api_token in DEV_PLACEHOLDERS or self.gate_agent_token in DEV_PLACEHOLDERS


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _int(getenv: Callable[[str], str | None], name: str, default: int, low: int, high: int) -> int:
    raw = (getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


def load(getenv: Callable[[str], str | None]) -> Settings:
    """Build settings from ``getenv``; raise ``ConfigError`` rather than guess."""

    def text(name: str, default: str = "") -> str:
        return (getenv(name) or "").strip() or default

    mode = text("TRADING_MODE", "fixture")
    if mode in _UNIMPLEMENTED_MODES:
        raise ConfigError(f"TRADING_MODE={mode} is not implemented; only fixture mode exists")
    if mode != "fixture":
        raise ConfigError(f"TRADING_MODE={mode!r} is not recognised; there is no live execution mode")

    host = text("ATP_API_HOST", "127.0.0.1")
    port = _int(getenv, "ATP_API_PORT", 8000, 1, 65535)
    gate_url = text("ATP_GATE_URL", "http://127.0.0.1:8080").rstrip("/")
    parts = urlsplit(gate_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ConfigError("ATP_GATE_URL must be an http(s) URL without embedded credentials")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ConfigError("ATP_GATE_URL must not carry a path, query or fragment")

    api_token = text("ATP_API_TOKEN", DEV_API_TOKEN)
    agent_token = text("GATE_AGENT_TOKEN", DEV_AGENT_TOKEN)
    for name, value in (("ATP_API_TOKEN", api_token), ("GATE_AGENT_TOKEN", agent_token)):
        if len(value) < _MIN_TOKEN_LENGTH:
            raise ConfigError(f"{name} must be at least {_MIN_TOKEN_LENGTH} characters")
    if api_token == agent_token:
        raise ConfigError("ATP_API_TOKEN and GATE_AGENT_TOKEN must be different")
    local = is_loopback(host) and is_loopback(parts.hostname)
    if not local and (api_token in DEV_PLACEHOLDERS or agent_token in DEV_PLACEHOLDERS):
        raise ConfigError("the public dev placeholder credentials are accepted on loopback only")
    if parts.scheme == "http" and not is_loopback(parts.hostname):
        raise ConfigError("ATP_GATE_URL must use https unless the gate is on loopback")

    planner = text("ATP_PLANNER", "rule")
    if planner not in {"rule", "llm"}:
        raise ConfigError("ATP_PLANNER must be 'rule' or 'llm'")
    llm_base_url = text("ATP_LLM_BASE_URL").rstrip("/")
    llm_api_key = text("ATP_LLM_API_KEY")
    llm_model = text("ATP_LLM_MODEL")
    if planner == "llm":
        if not (llm_base_url and llm_api_key and llm_model):
            raise ConfigError("ATP_PLANNER=llm needs ATP_LLM_BASE_URL, ATP_LLM_API_KEY and ATP_LLM_MODEL")
        llm_parts = urlsplit(llm_base_url)
        if llm_parts.scheme != "https" and not (
            llm_parts.scheme == "http" and is_loopback(llm_parts.hostname or "")
        ):
            raise ConfigError("ATP_LLM_BASE_URL must use https unless it is on loopback")

    return Settings(
        mode=mode,
        host=host,
        port=port,
        api_token=api_token,
        gate_url=gate_url,
        gate_agent_token=agent_token,
        agent_id=text("GATE_AGENT_ID", "atp-agent"),
        planner=planner,
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
        llm_model=llm_model,
        max_planner_steps=_int(getenv, "ATP_MAX_PLANNER_STEPS", 10, 1, 32),
        proposal_ttl_seconds=_int(getenv, "ATP_PROPOSAL_TTL_SECONDS", 300, 10, 3600),
        http_timeout_seconds=float(_int(getenv, "ATP_HTTP_TIMEOUT_SECONDS", 5, 1, 60)),
    )

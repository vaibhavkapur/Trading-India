"""Versioned, validated configuration.

Research parameters live in a TOML file (``config/baseline.toml``). Deployment settings come
from environment variables (see ``.env.example``). Anything unknown or out of range is
rejected with ``CONFIG_INVALID`` before any data is read.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field, fields
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Type, TypeVar

from factor_engine.domain.factor_definitions import FACTOR_GROUPS
from factor_engine.domain.money import PPM, fraction_to_ppm, inr_to_paise, to_decimal
from factor_engine.domain.timeutil import parse_hhmm
from factor_engine.errors import EngineError, ErrorCode

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

CONFIG_VERSION = 1

MODE_FIXTURE = "fixture"
IMPLEMENTED_MODES = (MODE_FIXTURE,)
# Named in the repository engineering contract but not implemented by this project.
UNIMPLEMENTED_MODES = ("paper", "sandbox", "live_read_only")

NEUTRALIZATIONS = ("sector", "universe")
WEIGHTINGS = ("rank_linear", "equal")
SELECTION_METRICS = ("information_ratio", "active_return", "sharpe")

T = TypeVar("T")


def _bad(message: str, **details: Any) -> EngineError:
    return EngineError(ErrorCode.CONFIG_INVALID, message, details)


def _parse_date(value: Optional[str], name: str) -> Optional[date]:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise _bad(f"{name} must be an ISO date (YYYY-MM-DD)", value=value) from exc


@dataclass(frozen=True)
class DataConfig:
    fixtures_dir: str = "fixtures/synthetic_v1"
    benchmark_id: str = "SYNCAP_TR"
    cost_schedule_file: str = "cost_schedule.json"


@dataclass(frozen=True)
class LagConfig:
    decision_time_ist: str = "15:30"
    execution_lag_sessions: int = 1
    fundamentals_fallback_lag_days: int = 60
    max_fundamental_age_days: int = 200

    def validate(self) -> None:
        parse_hhmm(self.decision_time_ist)
        if not 1 <= self.execution_lag_sessions <= 10:
            raise _bad(
                "lags.execution_lag_sessions must be between 1 and 10 "
                "(1 or more: no same-close execution; 10 or fewer: fills precede the next signal)"
            )
        if self.fundamentals_fallback_lag_days < 0:
            raise _bad("lags.fundamentals_fallback_lag_days must be >= 0")
        if self.max_fundamental_age_days < 1:
            raise _bad("lags.max_fundamental_age_days must be >= 1")


@dataclass(frozen=True)
class UniverseConfig:
    eligible_series: Tuple[str, ...] = ("EQ",)
    min_listing_sessions: int = 252
    liquidity_window_sessions: int = 63
    min_median_traded_value_inr: str = "10000000"
    min_price_inr: str = "20"

    def validate(self) -> None:
        if not self.eligible_series:
            raise _bad("universe.eligible_series must not be empty")
        if self.min_listing_sessions < 1 or self.liquidity_window_sessions < 1:
            raise _bad("universe session counts must be >= 1")
        if self.min_median_traded_value_paise < 0 or self.min_price_paise < 0:
            raise _bad("universe thresholds must be >= 0")

    @property
    def min_median_traded_value_paise(self) -> int:
        return _paise(self.min_median_traded_value_inr)

    @property
    def min_price_paise(self) -> int:
        return _paise(self.min_price_inr)


def _paise(value: str) -> int:
    try:
        return inr_to_paise(value)
    except EngineError as exc:
        raise _bad(exc.message) from exc


def _equal_group_weights() -> Dict[str, float]:
    return {group: 1.0 for group in FACTOR_GROUPS}


@dataclass(frozen=True)
class FactorConfig:
    momentum_lookback_sessions: int = 252
    momentum_skip_sessions: int = 21
    volatility_window_sessions: int = 252
    volatility_min_observations: int = 200
    group_weights: Dict[str, float] = field(default_factory=_equal_group_weights)

    def validate(self) -> None:
        if not 0 <= self.momentum_skip_sessions < self.momentum_lookback_sessions:
            raise _bad("factors: need 0 <= momentum_skip_sessions < momentum_lookback_sessions")
        if not 2 <= self.volatility_min_observations <= self.volatility_window_sessions:
            raise _bad("factors: need 2 <= volatility_min_observations <= window")
        if set(self.group_weights) != set(FACTOR_GROUPS):
            raise _bad(
                "factors.group_weights must name exactly the factor groups",
                expected=list(FACTOR_GROUPS),
                actual=sorted(self.group_weights),
            )
        if any(w < 0 for w in self.group_weights.values()) or sum(self.group_weights.values()) <= 0:
            raise _bad("factors.group_weights must be non-negative with a positive sum")

    @property
    def warmup_sessions(self) -> int:
        """Sessions of history needed before the first signal can be computed."""
        return max(self.momentum_lookback_sessions, self.volatility_window_sessions)


@dataclass(frozen=True)
class RankingConfig:
    winsor_lower_quantile: float = 0.05
    winsor_upper_quantile: float = 0.95
    neutralization: str = "sector"
    min_sector_size: int = 4
    min_factors_present: int = 3

    def validate(self) -> None:
        if not 0.0 <= self.winsor_lower_quantile < self.winsor_upper_quantile <= 1.0:
            raise _bad("ranking: need 0 <= winsor_lower_quantile < winsor_upper_quantile <= 1")
        if self.neutralization not in NEUTRALIZATIONS:
            raise _bad("ranking.neutralization is not supported", allowed=list(NEUTRALIZATIONS))
        if self.min_sector_size < 2:
            raise _bad("ranking.min_sector_size must be >= 2")
        if not 1 <= self.min_factors_present <= len(FACTOR_GROUPS):
            raise _bad("ranking.min_factors_present must be between 1 and the number of groups")


@dataclass(frozen=True)
class PortfolioConfig:
    top_n: int = 20
    buffer_rank: int = 30
    weighting: str = "rank_linear"
    name_cap: str = "0.08"
    sector_cap: str = "0.20"
    turnover_cap: str = "0.15"

    def validate(self) -> None:
        if self.top_n < 1:
            raise _bad("portfolio.top_n must be >= 1")
        if self.buffer_rank < self.top_n:
            raise _bad("portfolio.buffer_rank must be >= top_n")
        if self.weighting not in WEIGHTINGS:
            raise _bad("portfolio.weighting is not supported", allowed=list(WEIGHTINGS))
        for name, ppm in (
            ("name_cap", self.name_cap_ppm),
            ("sector_cap", self.sector_cap_ppm),
            ("turnover_cap", self.turnover_cap_ppm),
        ):
            if ppm <= 0:
                raise _bad(f"portfolio.{name} must be in (0, 1]")
        if self.top_n * self.name_cap_ppm < PPM:
            raise EngineError(
                ErrorCode.INFEASIBLE_CONSTRAINTS,
                "top_n names at the name cap cannot reach 100% invested",
                {"top_n": self.top_n, "name_cap": self.name_cap},
            )

    @property
    def name_cap_ppm(self) -> int:
        return _ppm(self.name_cap, "portfolio.name_cap")

    @property
    def sector_cap_ppm(self) -> int:
        return _ppm(self.sector_cap, "portfolio.sector_cap")

    @property
    def turnover_cap_ppm(self) -> int:
        return _ppm(self.turnover_cap, "portfolio.turnover_cap")


def _ppm(value: str, name: str) -> int:
    try:
        return fraction_to_ppm(value, name)
    except EngineError as exc:
        raise _bad(exc.message) from exc


@dataclass(frozen=True)
class SimulationConfig:
    initial_capital_inr: str = "100000000"
    cost_multiplier: str = "1"
    start_date: Optional[str] = None
    end_date: Optional[str] = None

    def validate(self) -> None:
        if self.initial_capital_paise <= 0:
            raise _bad("simulation.initial_capital_inr must be positive")
        if self.cost_multiplier_decimal < 0:
            raise _bad("simulation.cost_multiplier must be >= 0")
        start, end = self.start, self.end
        if start and end and start >= end:
            raise _bad("simulation.start_date must be before end_date")

    @property
    def initial_capital_paise(self) -> int:
        return _paise(self.initial_capital_inr)

    @property
    def cost_multiplier_decimal(self) -> Decimal:
        try:
            return to_decimal(self.cost_multiplier, "simulation.cost_multiplier")
        except EngineError as exc:
            raise _bad(exc.message) from exc

    @property
    def start(self) -> Optional[date]:
        return _parse_date(self.start_date, "simulation.start_date")

    @property
    def end(self) -> Optional[date]:
        return _parse_date(self.end_date, "simulation.end_date")


@dataclass(frozen=True)
class WalkForwardConfig:
    train_months: int = 24
    test_months: int = 12
    step_months: int = 12
    selection_metric: str = "information_ratio"

    def validate(self) -> None:
        if min(self.train_months, self.test_months, self.step_months) < 1:
            raise _bad("walk_forward month counts must be >= 1")
        if self.selection_metric not in SELECTION_METRICS:
            raise _bad("walk_forward.selection_metric is not supported", allowed=SELECTION_METRICS)


@dataclass(frozen=True)
class ReportConfig:
    demo_signal_date: str = "2021-06-30"

    def validate(self) -> None:
        _parse_date(self.demo_signal_date, "report.demo_signal_date")

    @property
    def demo_date(self) -> date:
        parsed = _parse_date(self.demo_signal_date, "report.demo_signal_date")
        assert parsed is not None  # noqa: S101 - validated above; narrows the Optional
        return parsed


@dataclass(frozen=True)
class Variant:
    """A named set of dotted-key overrides, e.g. ``{"portfolio.top_n": 15}``."""

    name: str
    overrides: Dict[str, Any]


_SECTIONS: Dict[str, Type[Any]] = {
    "data": DataConfig,
    "lags": LagConfig,
    "universe": UniverseConfig,
    "factors": FactorConfig,
    "ranking": RankingConfig,
    "portfolio": PortfolioConfig,
    "simulation": SimulationConfig,
    "walk_forward": WalkForwardConfig,
    "report": ReportConfig,
}


def _coerce(section: str, name: str, default: Any, value: Any, optional: bool) -> Any:
    where = f"{section}.{name}"
    if value is None:
        if optional:
            return None
        raise _bad(f"{where} must not be null")
    if isinstance(default, bool) or isinstance(value, bool):
        raise _bad(f"{where}: booleans are not valid here")
    if isinstance(default, int):
        if not isinstance(value, int):
            raise _bad(f"{where} must be an integer", value=repr(value))
        return value
    if isinstance(default, float):
        if not isinstance(value, (int, float)):
            raise _bad(f"{where} must be a number", value=repr(value))
        return float(value)
    if isinstance(default, tuple):
        if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
            raise _bad(f"{where} must be a list of strings", value=repr(value))
        return tuple(value)
    if isinstance(default, dict):
        if not isinstance(value, Mapping) or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value.values()
        ):
            raise _bad(f"{where} must be a table of numbers", value=repr(value))
        return {str(k): float(v) for k, v in value.items()}
    # String fields, including decimal strings and optional dates.
    if not isinstance(value, str):
        raise _bad(
            f"{where} must be a string (quote decimals so they stay exact)", value=repr(value)
        )
    return value


def _build_section(section: str, cls: Type[T], raw: Any) -> T:
    if not isinstance(raw, Mapping):
        raise _bad(f"[{section}] must be a table")
    defaults = cls()
    known = {f.name: f for f in fields(cls)}  # type: ignore[arg-type]
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise _bad(f"unknown keys in [{section}]", keys=unknown)
    kwargs: Dict[str, Any] = {}
    for name, spec in known.items():
        if name in raw:
            optional = "Optional" in str(spec.type)
            kwargs[name] = _coerce(section, name, getattr(defaults, name), raw[name], optional)
    instance = cls(**kwargs)
    validate = getattr(instance, "validate", None)
    if validate is not None:
        validate()
    return instance


def _section_to_dict(instance: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for spec in fields(instance):
        value = getattr(instance, spec.name)
        if isinstance(value, tuple):
            value = list(value)
        elif isinstance(value, dict):
            value = dict(sorted(value.items()))
        out[spec.name] = value
    return out


@dataclass(frozen=True)
class EngineConfig:
    config_version: int = CONFIG_VERSION
    data: DataConfig = field(default_factory=DataConfig)
    lags: LagConfig = field(default_factory=LagConfig)
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    factors: FactorConfig = field(default_factory=FactorConfig)
    ranking: RankingConfig = field(default_factory=RankingConfig)
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    simulation: SimulationConfig = field(default_factory=SimulationConfig)
    walk_forward: WalkForwardConfig = field(default_factory=WalkForwardConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    variants: Tuple[Variant, ...] = ()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EngineConfig:
        if not isinstance(raw, Mapping):
            raise _bad("configuration root must be a table")
        version = raw.get("config_version")
        if version != CONFIG_VERSION:
            raise _bad(
                "unsupported or missing config_version",
                expected=CONFIG_VERSION,
                actual=repr(version),
            )
        allowed = set(_SECTIONS) | {"config_version", "sensitivity"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise _bad("unknown top-level configuration keys", keys=unknown)
        sections = {
            name: _build_section(name, section_cls, raw.get(name, {}))
            for name, section_cls in _SECTIONS.items()
        }
        config = cls(config_version=CONFIG_VERSION, variants=_parse_variants(raw), **sections)
        for variant in config.variants:
            config.with_overrides(variant.overrides)  # fail at load, not mid-run
        return config

    @classmethod
    def from_file(cls, path: Path) -> EngineConfig:
        try:
            with path.open("rb") as handle:
                raw = tomllib.load(handle)
        except FileNotFoundError as exc:
            raise EngineError(
                ErrorCode.SOURCE_UNAVAILABLE, "configuration file not found", {"path": str(path)}
            ) from exc
        except tomllib.TOMLDecodeError as exc:
            raise _bad(f"configuration file is not valid TOML: {exc}", path=str(path)) from exc
        return cls.from_mapping(raw)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"config_version": self.config_version}
        for name in _SECTIONS:
            out[name] = _section_to_dict(getattr(self, name))
        out["sensitivity"] = {
            "variants": [
                {"name": v.name, "overrides": dict(sorted(v.overrides.items()))}
                for v in self.variants
            ]
        }
        return out

    def sha256(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def with_overrides(self, overrides: Mapping[str, Any]) -> EngineConfig:
        """A copy with dotted-key overrides applied and re-validated. Variants are dropped."""
        raw = self.to_dict()
        raw["sensitivity"] = {"variants": []}
        for dotted, value in overrides.items():
            parts = dotted.split(".")
            if len(parts) < 2 or parts[0] not in _SECTIONS:
                raise _bad("override key must be '<section>.<field>'", key=dotted)
            node = raw
            for part in parts[:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    raise _bad("override key does not address a field", key=dotted)
            node[parts[-1]] = value
        return EngineConfig.from_mapping(raw)


def _parse_variants(raw: Mapping[str, Any]) -> Tuple[Variant, ...]:
    sensitivity = raw.get("sensitivity", {})
    if not isinstance(sensitivity, Mapping) or set(sensitivity) - {"variants"}:
        raise _bad("[sensitivity] may only contain 'variants'")
    entries = sensitivity.get("variants", [])
    if not isinstance(entries, list):
        raise _bad("sensitivity.variants must be an array of tables")
    variants: List[Variant] = []
    seen = {"baseline"}
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {"name", "overrides"}:
            raise _bad("each sensitivity variant needs exactly 'name' and 'overrides'")
        name, overrides = entry["name"], entry["overrides"]
        if not isinstance(name, str) or not name or name in seen:
            raise _bad("variant names must be unique, non-empty and not 'baseline'", name=name)
        if not isinstance(overrides, Mapping) or not overrides:
            raise _bad("variant overrides must be a non-empty table", name=name)
        seen.add(name)
        variants.append(Variant(name=name, overrides=dict(overrides)))
    return tuple(variants)


@dataclass(frozen=True)
class Settings:
    """Deployment settings read from the environment. No secrets exist in fixture mode."""

    trading_mode: str = MODE_FIXTURE
    config_path: str = "config/baseline.toml"
    fixtures_dir: Optional[str] = None
    output_dir: str = "reports/latest"
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Settings:
        settings = cls(
            trading_mode=environ.get("TRADING_MODE", MODE_FIXTURE).strip(),
            config_path=environ.get("FACTOR_ENGINE_CONFIG", cls.config_path),
            fixtures_dir=environ.get("FACTOR_ENGINE_FIXTURES_DIR") or None,
            output_dir=environ.get("FACTOR_ENGINE_OUTPUT_DIR", cls.output_dir),
            log_level=environ.get("FACTOR_ENGINE_LOG_LEVEL", cls.log_level).upper(),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.trading_mode in UNIMPLEMENTED_MODES:
            raise EngineError(
                ErrorCode.MISSING_CAPABILITY,
                f"TRADING_MODE={self.trading_mode} is not implemented by this project; "
                "only 'fixture' is available",
                {"requested": self.trading_mode, "implemented": list(IMPLEMENTED_MODES)},
            )
        if self.trading_mode not in IMPLEMENTED_MODES:
            raise _bad(
                "TRADING_MODE is not a recognised mode",
                requested=self.trading_mode,
                recognised=list(IMPLEMENTED_MODES + UNIMPLEMENTED_MODES),
            )
        if self.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise _bad("FACTOR_ENGINE_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")

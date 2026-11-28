"""Run configuration.

Everything here is hashed into a run's identity, so every value has exactly one
spelling: ``"5"``, ``"5.0"`` and ``5`` all become ``"5"``. Unknown keys are refused, so a
misspelt setting cannot silently fall back to a default.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from .._version import SCHEMA_VERSION
from ..domain.contracts import FillPolicy, check_schema_version
from ..domain.money import bps, fmt_e4, parse_fraction, to_e4
from ..domain.timeutil import parse_date
from ..errors import BacktestError, ErrorCode

FIXTURE_MODE = "fixture"
# Modes named by the shared engineering contract. None of them has an adapter here.
UNIMPLEMENTED_MODES = ("paper", "sandbox", "live_read_only")
COST_MODELS = ("fee_schedule", "zero")
DELISTING_POLICIES = ("freeze", "write_off")
MAX_DECISION_DELAY_MINUTES = 480


def config_error(message: str, **details: Any) -> BacktestError:
    return BacktestError(ErrorCode.CONFIG_INVALID, message, **details)


def check_mode(mode: Any) -> str:
    """Only fixture mode exists. Anything else is refused rather than approximated."""
    if mode == FIXTURE_MODE:
        return FIXTURE_MODE
    if mode in UNIMPLEMENTED_MODES:
        raise BacktestError(
            ErrorCode.PERMISSION_DENIED,
            f"mode {mode!r} needs a broker adapter, consent and entitlement checks that this "
            "project does not have; only 'fixture' mode is available",
            mode=mode,
        )
    raise config_error(
        f"unknown mode {mode!r}", mode=repr(mode), allowed=[FIXTURE_MODE, *UNIMPLEMENTED_MODES]
    )


def mode_from_environment() -> str:
    return check_mode(os.environ.get("TRADING_MODE", FIXTURE_MODE))


def _decimal_text(value: Any, what: str, *, minimum: Fraction | None = Fraction(0)) -> str:
    try:
        number = parse_fraction(value, what)
    except BacktestError as exc:
        raise config_error(exc.message, **exc.details) from exc
    if minimum is not None and number < minimum:
        raise config_error(f"{what} must be >= {minimum}", value=str(value))
    text = format(Decimal(number.numerator) / Decimal(number.denominator), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _integer(value: Any, what: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise config_error(f"{what} must be an integer >= {minimum}", value=repr(value))
    return value


def _section(data: Mapping[str, Any], name: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    section = data.get(name, {})
    if not isinstance(section, Mapping):
        raise config_error(f"{name} must be an object")
    unknown = sorted(set(section) - set(allowed))
    if unknown:
        raise config_error(f"unknown key(s) in {name}", unknown=unknown, allowed=list(allowed))
    return dict(section)


@dataclass(frozen=True)
class ExecutionSettings:
    """How orders become fills.

    fill_policy              which point of the next eligible bar is the reference price
    execution_lag_sessions   sessions between a decision and the first bar that may fill
                             it; at least 1, because the deciding bar has already closed
    slippage_bps             adverse move applied to every fill
    slippage_jitter_bps      extra adverse move, drawn per fill from the run's seed
    max_participation_rate   largest share of a session's volume that may be taken; None
                             means unlimited liquidity, which the report calls out
    order_ttl_sessions       sessions an order keeps working, counting its first
    """

    fill_policy: FillPolicy = FillPolicy.NEXT_OPEN
    execution_lag_sessions: int = 1
    slippage_bps: str = "0"
    slippage_jitter_bps: str = "0"
    max_participation_rate: str | None = None
    order_ttl_sessions: int = 1

    KEYS = (
        "fill_policy",
        "execution_lag_sessions",
        "slippage_bps",
        "slippage_jitter_bps",
        "max_participation_rate",
        "order_ttl_sessions",
    )

    def __post_init__(self) -> None:
        try:
            policy = FillPolicy(self.fill_policy)
        except ValueError:
            raise config_error(
                f"unknown fill_policy {self.fill_policy!r}",
                allowed=[item.value for item in FillPolicy],
            ) from None
        object.__setattr__(self, "fill_policy", policy)
        lag = self.execution_lag_sessions
        if isinstance(lag, bool) or not isinstance(lag, int):
            raise config_error("execution_lag_sessions must be an integer", value=repr(lag))
        if lag < 1:
            raise BacktestError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                "execution_lag_sessions must be at least 1: a decision is made from a "
                "session's closing bar, so that same bar cannot also fill the order",
                execution_lag_sessions=lag,
            )
        _integer(self.order_ttl_sessions, "order_ttl_sessions", minimum=1)
        object.__setattr__(self, "slippage_bps", _decimal_text(self.slippage_bps, "slippage_bps"))
        object.__setattr__(
            self,
            "slippage_jitter_bps",
            _decimal_text(self.slippage_jitter_bps, "slippage_jitter_bps"),
        )
        if self.max_participation_rate is not None:
            rate = _decimal_text(self.max_participation_rate, "max_participation_rate")
            if not 0 < parse_fraction(rate) <= 1:
                raise config_error(
                    "max_participation_rate must be in (0, 1]; use null for unlimited",
                    value=rate,
                )
            object.__setattr__(self, "max_participation_rate", rate)

    @property
    def slippage(self) -> Fraction:
        return bps(self.slippage_bps)

    @property
    def jitter_hundredths_of_bps(self) -> int:
        """The jitter ceiling in units of 0.01 bps, the resolution of the random draw."""
        value = parse_fraction(self.slippage_jitter_bps) * 100
        return value.numerator // value.denominator

    @property
    def participation(self) -> Fraction | None:
        if self.max_participation_rate is None:
            return None
        return parse_fraction(self.max_participation_rate)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fill_policy": self.fill_policy.value,
            "execution_lag_sessions": self.execution_lag_sessions,
            "slippage_bps": self.slippage_bps,
            "slippage_jitter_bps": self.slippage_jitter_bps,
            "max_participation_rate": self.max_participation_rate,
            "order_ttl_sessions": self.order_ttl_sessions,
        }


@dataclass(frozen=True)
class BacktestConfig:
    start_date: date
    end_date: date
    initial_cash_e4: int
    strategy_name: str
    strategy_params: Mapping[str, Any] = field(default_factory=dict)
    seed: int = 0
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)
    cost_model: str = "fee_schedule"
    cost_product: str = "DELIVERY"
    delisting_unknown_value: str = "freeze"
    decision_delay_minutes: int = 15
    max_data_age_sessions: int = 5
    risk_free_rate: str = "0"
    periods_per_year: int = 252
    mode: str = FIXTURE_MODE

    KEYS = (
        "schema_version",
        "mode",
        "start_date",
        "end_date",
        "initial_cash",
        "seed",
        "strategy",
        "execution",
        "costs",
        "delisting",
        "decision_delay_minutes",
        "max_data_age_sessions",
        "risk_free_rate",
        "periods_per_year",
    )

    def __post_init__(self) -> None:
        check_mode(self.mode)
        if self.start_date > self.end_date:
            raise config_error(
                "start_date is after end_date",
                start_date=self.start_date.isoformat(),
                end_date=self.end_date.isoformat(),
            )
        if (
            isinstance(self.initial_cash_e4, bool)
            or not isinstance(self.initial_cash_e4, int)
            or self.initial_cash_e4 <= 0
        ):
            raise config_error("initial_cash must be positive")
        if not self.strategy_name:
            raise config_error("strategy name is empty")
        _integer(self.seed, "seed", minimum=0)
        if self.cost_model not in COST_MODELS:
            raise config_error(f"unknown cost model {self.cost_model!r}", allowed=list(COST_MODELS))
        if self.delisting_unknown_value not in DELISTING_POLICIES:
            raise config_error(
                f"unknown delisting policy {self.delisting_unknown_value!r}",
                allowed=list(DELISTING_POLICIES),
            )
        _integer(self.decision_delay_minutes, "decision_delay_minutes", minimum=0)
        if self.decision_delay_minutes > MAX_DECISION_DELAY_MINUTES:
            raise config_error(
                "decision_delay_minutes must leave the decision inside the same evening",
                maximum=MAX_DECISION_DELAY_MINUTES,
            )
        _integer(self.max_data_age_sessions, "max_data_age_sessions", minimum=0)
        _integer(self.periods_per_year, "periods_per_year", minimum=1)
        object.__setattr__(
            self, "risk_free_rate", _decimal_text(self.risk_free_rate, "risk_free_rate")
        )
        try:
            json.dumps(self.strategy_params, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise config_error("strategy params must be plain JSON values") from exc

    @property
    def risk_free(self) -> Fraction:
        return parse_fraction(self.risk_free_rate)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "mode": self.mode,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "initial_cash": fmt_e4(self.initial_cash_e4),
            "seed": self.seed,
            "strategy": {"name": self.strategy_name, "params": dict(self.strategy_params)},
            "execution": self.execution.to_dict(),
            "costs": {"model": self.cost_model, "product": self.cost_product},
            "delisting": {"unknown_terminal_value": self.delisting_unknown_value},
            "decision_delay_minutes": self.decision_delay_minutes,
            "max_data_age_sessions": self.max_data_age_sessions,
            "risk_free_rate": self.risk_free_rate,
            "periods_per_year": self.periods_per_year,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BacktestConfig:
        if not isinstance(data, Mapping):
            raise config_error("backtest configuration must be an object")
        check_schema_version(data, "backtest configuration")
        unknown = sorted(set(data) - set(cls.KEYS))
        if unknown:
            raise config_error(
                "unknown key(s) in backtest configuration", unknown=unknown, allowed=list(cls.KEYS)
            )
        for name in ("start_date", "end_date", "initial_cash", "strategy"):
            if name not in data:
                raise config_error(f"backtest configuration is missing {name!r}")
        strategy = _section(data, "strategy", ("name", "params"))
        costs = _section(data, "costs", ("model", "product"))
        delisting = _section(data, "delisting", ("unknown_terminal_value",))
        execution = _section(data, "execution", ExecutionSettings.KEYS)
        params = strategy.get("params", {})
        if not isinstance(params, Mapping):
            raise config_error("strategy params must be an object")
        try:
            start = parse_date(data["start_date"], "start_date")
            end = parse_date(data["end_date"], "end_date")
            cash = to_e4(data["initial_cash"], "initial_cash")
        except BacktestError as exc:
            raise config_error(exc.message, **exc.details) from exc
        optional = {
            name: data[name]
            for name in (
                "seed",
                "decision_delay_minutes",
                "max_data_age_sessions",
                "risk_free_rate",
                "periods_per_year",
                "mode",
            )
            if name in data
        }
        return cls(
            start_date=start,
            end_date=end,
            initial_cash_e4=cash,
            strategy_name=str(strategy.get("name", "")),
            strategy_params=dict(params),
            execution=ExecutionSettings(**execution),
            cost_model=str(costs.get("model", "fee_schedule")),
            cost_product=str(costs.get("product", "DELIVERY")),
            delisting_unknown_value=str(delisting.get("unknown_terminal_value", "freeze")),
            **optional,
        )


@dataclass(frozen=True)
class WalkForwardSettings:
    """Rolling train/test evaluation.

    Each fold picks, on ``train_sessions`` of history, the parameter combination with the
    best ``objective``, then runs it once on the following ``test_sessions``.
    """

    train_sessions: int
    test_sessions: int
    param_grid: Mapping[str, tuple[Any, ...]]
    step_sessions: int | None = None
    objective: str = "sharpe"

    KEYS = ("train_sessions", "test_sessions", "step_sessions", "param_grid", "objective")
    OBJECTIVES = ("sharpe", "total_return")

    def __post_init__(self) -> None:
        _integer(self.train_sessions, "train_sessions", minimum=2)
        _integer(self.test_sessions, "test_sessions", minimum=2)
        if self.step_sessions is not None:
            _integer(self.step_sessions, "step_sessions", minimum=1)
        if self.objective not in self.OBJECTIVES:
            raise config_error(
                f"unknown objective {self.objective!r}", allowed=list(self.OBJECTIVES)
            )
        if not self.param_grid:
            raise config_error("param_grid is empty; walk-forward needs something to choose")
        for name, values in self.param_grid.items():
            if not isinstance(values, (list, tuple)) or not values:
                raise config_error(f"param_grid[{name!r}] must be a non-empty list")

    @property
    def step(self) -> int:
        return self.step_sessions or self.test_sessions

    def combinations(self) -> list[dict[str, Any]]:
        """Every parameter combination, in a fixed order."""
        combos: list[dict[str, Any]] = [{}]
        for name in sorted(self.param_grid):
            combos = [{**combo, name: value} for combo in combos for value in self.param_grid[name]]
        return combos

    def to_dict(self) -> dict[str, Any]:
        return {
            "train_sessions": self.train_sessions,
            "test_sessions": self.test_sessions,
            "step_sessions": self.step,
            "objective": self.objective,
            "param_grid": {name: list(self.param_grid[name]) for name in sorted(self.param_grid)},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WalkForwardSettings:
        if not isinstance(data, Mapping):
            raise config_error("walk_forward must be an object")
        unknown = sorted(set(data) - set(cls.KEYS))
        if unknown:
            raise config_error("unknown key(s) in walk_forward", unknown=unknown)
        for name in ("train_sessions", "test_sessions", "param_grid"):
            if name not in data:
                raise config_error(f"walk_forward is missing {name!r}")
        grid = data["param_grid"]
        if not isinstance(grid, Mapping):
            raise config_error("param_grid must be an object of lists")
        return cls(
            train_sessions=data["train_sessions"],
            test_sessions=data["test_sessions"],
            step_sessions=data.get("step_sessions"),
            objective=str(data.get("objective", "sharpe")),
            param_grid={str(k): tuple(v) if isinstance(v, list) else v for k, v in grid.items()},
        )


@dataclass(frozen=True)
class RunSpec:
    """A configuration file: where the data is, what to run, and how to evaluate it."""

    dataset: str
    backtest: BacktestConfig
    walk_forward: WalkForwardSettings | None = None

    KEYS = ("dataset", "backtest", "walk_forward")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunSpec:
        if not isinstance(data, Mapping):
            raise config_error("configuration file must hold a JSON object")
        unknown = sorted(set(data) - set(cls.KEYS))
        if unknown:
            raise config_error("unknown top-level key(s)", unknown=unknown, allowed=list(cls.KEYS))
        if "dataset" not in data or "backtest" not in data:
            raise config_error("configuration needs 'dataset' and 'backtest'")
        walk_forward = data.get("walk_forward")
        return cls(
            dataset=str(data["dataset"]),
            backtest=BacktestConfig.from_dict(data["backtest"]),
            walk_forward=None
            if walk_forward is None
            else WalkForwardSettings.from_dict(walk_forward),
        )


def load_run_spec(path: str | Path) -> RunSpec:
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            f"cannot read configuration {file}: {exc.strerror or exc}",
            path=str(file),
        ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise config_error(f"{file} is not valid JSON: {exc.msg}", path=str(file)) from exc
    return RunSpec.from_dict(data)

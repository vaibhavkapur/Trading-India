"""Versioned run configuration and execution mode enforcement."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from stat_arb import SCHEMA_VERSION
from stat_arb.errors import ErrorCode, StatArbError, require


class ExecutionMode(str, Enum):
    FIXTURE = "fixture"
    PAPER = "paper"
    SANDBOX = "sandbox"
    LIVE_READ_ONLY = "live_read_only"


class BorrowPolicy(str, Enum):
    """How missing/unknown short-borrow data is handled in simulation."""

    STRICT_BLOCK = "strict_block"
    """Block short simulation and flag pair strategy INFEASIBLE when borrow data is missing."""

    FLAG_HYPOTHETICAL = "flag_hypothetical"
    """Allow hypothetical simulation only when explicitly flagged as unverified."""


class MultipleTestingMethod(str, Enum):
    BENJAMINI_HOCHBERG = "benjamini_hochberg"
    BONFERRONI = "bonferroni"


@dataclass(frozen=True)
class UniverseFilterConfig:
    min_adv_inr: Decimal = Decimal("50000000")  # INR 5 crore average daily turnover
    max_missing_ratio: float = 0.05
    max_suspended_ratio: float = 0.02
    allowed_segments: Tuple[str, ...] = ("NSE_EQ", "BSE_EQ")
    allowed_sectors: Optional[Tuple[str, ...]] = None
    same_sector_only: bool = True
    min_history_days: int = 120


@dataclass(frozen=True)
class CointegrationConfig:
    alpha: float = 0.05
    multiple_testing: MultipleTestingMethod = MultipleTestingMethod.BENJAMINI_HOCHBERG
    min_half_life_days: float = 1.5
    max_half_life_days: float = 45.0
    min_correlation: float = 0.50
    min_hedge_ratio: float = 0.20
    max_hedge_ratio: float = 5.00
    use_log_prices: bool = False
    min_train_observations: int = 100


@dataclass(frozen=True)
class TradingCostConfig:
    """Conservative Indian cash-equity transaction cost schedule (effective-dated).

    Rates reflect illustrative NSE cash delivery / intraday equity statutory charges
    and conservative brokerage + market impact slippage assumptions for research.
    """

    effective_date: str = "2026-11-28"
    brokerage_bps: Decimal = Decimal("3.0")  # 0.03% per leg
    stt_buy_bps: Decimal = Decimal("10.0")  # 0.10% delivery STT (conservative)
    stt_sell_bps: Decimal = Decimal("10.0")  # 0.10% delivery STT
    exchange_txn_bps: Decimal = Decimal("0.325")  # NSE cash equity ~0.00325%
    sebi_fee_bps: Decimal = Decimal("0.01")  # INR 10 per crore = 0.0001%
    stamp_duty_buy_bps: Decimal = Decimal("1.5")  # 0.015% on buy side (delivery)
    gst_rate: Decimal = Decimal("0.18")  # 18% GST on brokerage + exchange + SEBI
    slippage_bps: Decimal = Decimal("5.0")  # 5 bps one-way impact/half-spread
    default_hypothetical_borrow_bps_annual: Decimal = Decimal("450.0")
    max_feasible_borrow_bps_annual: Decimal = Decimal("1200.0")


@dataclass(frozen=True)
class BacktestConfig:
    initial_capital_inr: Decimal = Decimal("10000000")  # INR 1 crore paper capital
    entry_zscore: float = 2.0
    exit_zscore: float = 0.5
    stop_loss_zscore: float = 4.0
    max_holding_days: int = 25
    max_gross_exposure_ratio: Decimal = Decimal("1.00")
    max_net_exposure_ratio: Decimal = Decimal("0.20")
    max_pair_allocation_ratio: Decimal = Decimal("0.25")
    max_concurrent_pairs: int = 4
    borrow_policy: BorrowPolicy = BorrowPolicy.STRICT_BLOCK
    allow_short_selling: bool = True
    min_expected_net_edge_bps: Decimal = Decimal("5.0")


@dataclass(frozen=True)
class WalkForwardConfig:
    train_window_days: int = 180
    test_window_days: int = 60
    step_days: int = 60
    purge_days: int = 1  # gap between train_end and test_start
    bootstrap_samples: int = 200
    bootstrap_block_size: int = 10
    rolling_stability_window: int = 60


@dataclass(frozen=True)
class RunConfig:
    config_version: str = SCHEMA_VERSION
    mode: ExecutionMode = ExecutionMode.FIXTURE
    seed: int = 20261128
    universe: UniverseFilterConfig = field(default_factory=UniverseFilterConfig)
    cointegration: CointegrationConfig = field(default_factory=CointegrationConfig)
    costs: TradingCostConfig = field(default_factory=TradingCostConfig)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)
    walk_forward: WalkForwardConfig = field(default_factory=WalkForwardConfig)
    explicit_live_consent: bool = False

    def validate(self) -> None:
        require(
            self.config_version == SCHEMA_VERSION,
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"Unsupported config_version '{self.config_version}'; expected '{SCHEMA_VERSION}'",
            config_version=self.config_version,
            expected=SCHEMA_VERSION,
        )
        if self.mode == ExecutionMode.LIVE_READ_ONLY and not self.explicit_live_consent:
            raise StatArbError(
                ErrorCode.PERMISSION_DENIED,
                "live_read_only mode requires explicit_live_consent=True and entitlement check",
                mode=self.mode.value,
            )
        require(
            self.universe.min_adv_inr >= Decimal("0"),
            ErrorCode.CONFIG_INVALID,
            "min_adv_inr must be non-negative",
        )
        require(
            0.0 <= self.universe.max_missing_ratio < 1.0,
            ErrorCode.CONFIG_INVALID,
            "max_missing_ratio must be in [0, 1)",
        )
        require(
            0.0 < self.cointegration.alpha < 1.0,
            ErrorCode.CONFIG_INVALID,
            "cointegration alpha must be in (0, 1)",
        )
        require(
            self.cointegration.min_half_life_days < self.cointegration.max_half_life_days,
            ErrorCode.CONFIG_INVALID,
            "min_half_life_days must be less than max_half_life_days",
        )
        require(
            self.backtest.initial_capital_inr > Decimal("0"),
            ErrorCode.CONFIG_INVALID,
            "initial_capital_inr must be positive",
        )
        require(
            self.backtest.exit_zscore < self.backtest.entry_zscore < self.backtest.stop_loss_zscore,
            ErrorCode.CONFIG_INVALID,
            "Require exit_zscore < entry_zscore < stop_loss_zscore",
        )
        require(
            self.backtest.max_gross_exposure_ratio > Decimal("0"),
            ErrorCode.CONFIG_INVALID,
            "max_gross_exposure_ratio must be positive",
        )
        require(
            self.backtest.max_pair_allocation_ratio <= self.backtest.max_gross_exposure_ratio,
            ErrorCode.CONFIG_INVALID,
            "max_pair_allocation_ratio cannot exceed max_gross_exposure_ratio",
        )
        require(
            self.walk_forward.train_window_days >= self.cointegration.min_train_observations,
            ErrorCode.CONFIG_INVALID,
            "train_window_days must be >= min_train_observations",
        )
        require(
            self.walk_forward.test_window_days > 0 and self.walk_forward.step_days > 0,
            ErrorCode.CONFIG_INVALID,
            "test_window_days and step_days must be positive",
        )
        require(
            self.walk_forward.purge_days >= 0,
            ErrorCode.CONFIG_INVALID,
            "purge_days must be non-negative",
        )

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(asdict(self))


def _serialize_value(val: Any) -> Any:
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, Enum):
        return val.value
    if isinstance(val, dict):
        return {k: _serialize_value(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_serialize_value(v) for v in val]
    return val

"""Versioned domain contracts for the Nifty Statistical Arbitrage Engine.

Design invariants:
- Monetary values, price ticks, and cost components use exact ``Decimal`` in INR.
- Persisted timestamps use UTC ISO-8601; IST (Asia/Kolkata) is used for session presentation.
- Missing/unknown numeric or boolean values remain ``None`` and are never coerced to zero.
- Every primary contract carries ``schema_version`` and a deterministic stable ID.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from stat_arb import SCHEMA_VERSION

IST_SESSION_LABEL = "NSE_REGULAR_0915_1530_IST"


class SignalAction(str, Enum):
    FLAT = "FLAT"
    ENTER_LONG_SPREAD = "ENTER_LONG_SPREAD"  # Long Y, Short beta * X
    ENTER_SHORT_SPREAD = "ENTER_SHORT_SPREAD"  # Short Y, Long beta * X
    EXIT = "EXIT"
    STOP_LOSS = "STOP_LOSS"
    BLOCKED_MISSING_BORROW = "BLOCKED_MISSING_BORROW"
    BLOCKED_EXPOSURE_CAP = "BLOCKED_EXPOSURE_CAP"


class ExecutionFeasibility(str, Enum):
    FEASIBLE = "FEASIBLE"
    HYPOTHETICAL_SHORT_UNVERIFIED = "HYPOTHETICAL_SHORT_UNVERIFIED"
    INFEASIBLE_MISSING_BORROW = "INFEASIBLE_MISSING_BORROW"
    INFEASIBLE_BORROW_UNAVAILABLE = "INFEASIBLE_BORROW_UNAVAILABLE"
    INFEASIBLE_BORROW_COST_EXCESSIVE = "INFEASIBLE_BORROW_COST_EXCESSIVE"
    INFEASIBLE_NEGATIVE_NET_EDGE = "INFEASIBLE_NEGATIVE_NET_EDGE"


def _to_json_ready(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _to_json_ready(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_json_ready(v) for v in obj]
    return obj


@dataclass(frozen=True)
class InstrumentRecord:
    """Point-in-time instrument master record compatible with NSE/BSE cash equities."""

    instrument_id: str  # e.g. NSE_EQ:IN0000001001
    isin: str
    exchange: str
    segment: str
    trading_symbol: str
    sector: str
    tick_size_inr: Decimal
    lot_size: int
    listing_date: date
    delisting_date: Optional[date]
    effective_date: date
    source: str
    observation_time_utc: datetime
    ingestion_time_utc: datetime
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class BarRecord:
    """Daily OHLCV cash-equity bar preserving missing values as ``None``."""

    instrument_id: str
    trade_date: date
    open_inr: Optional[Decimal]
    high_inr: Optional[Decimal]
    low_inr: Optional[Decimal]
    close_inr: Optional[Decimal]
    adj_close_inr: Optional[Decimal]
    volume: Optional[int]
    turnover_inr: Optional[Decimal]
    is_suspended: bool
    source: str
    observation_time_utc: datetime
    ingestion_time_utc: datetime
    session_label_ist: str = IST_SESSION_LABEL
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class BorrowAvailabilityRecord:
    """Point-in-time Indian cash-equity short borrow / SLBM availability record.

    Missing values remain ``None``; ``borrow_available=None`` or ``borrow_fee_bps_annual=None``
    is treated as an unknown borrow assumption (never silently coerced to 0 or True).
    """

    instrument_id: str
    effective_date: date
    slbm_eligible: Optional[bool]
    borrow_available: Optional[bool]
    borrow_fee_bps_annual: Optional[Decimal]
    max_short_qty: Optional[int]
    recall_risk: str  # LOW | MEDIUM | HIGH | UNKNOWN
    source: str
    observation_time_utc: datetime
    ingestion_time_utc: datetime
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class UniverseSnapshot:
    """Point-in-time liquid universe constructed strictly up to ``as_of_date``."""

    snapshot_id: str
    as_of_date: date
    window_start_date: date
    eligible_instruments: Tuple[InstrumentRecord, ...]
    excluded_reasons: Dict[str, Tuple[str, ...]]
    adv_by_instrument_inr: Dict[str, Optional[Decimal]]
    missing_ratio_by_instrument: Dict[str, float]
    source: str
    mode: str
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class PairCandidate:
    """Screened candidate pair from a point-in-time liquid universe."""

    pair_id: str  # deterministic: "{y_symbol}__{x_symbol}"
    y_instrument_id: str
    x_instrument_id: str
    y_symbol: str
    x_symbol: str
    sector_y: str
    sector_x: str
    as_of_date: date
    train_start: date
    train_end: date
    overlapping_observations: int
    correlation: Optional[float]
    source: str
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class HedgeRatio:
    """OLS hedge ratio estimated strictly on the training window ending at ``train_end``."""

    pair_id: str
    train_start: date
    train_end: date
    beta: Decimal  # units of X per 1 unit of Y (or log-price slope)
    intercept: Decimal
    beta_std_error: Optional[Decimal]
    r_squared: float
    use_log_prices: bool
    observations: int
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class CointegrationFit:
    """Training-window-only cointegration fit (`CointegrationFit(train_end)`).

    All statistics, residual mean/std, half-life, and multiple-testing adjustments
    are strictly computed from observations with ``trade_date <= train_end``.
    """

    fit_id: str
    pair_id: str
    train_start: date
    train_end: date
    hedge_ratio: HedgeRatio
    eg_test_stat: float
    eg_pvalue: float
    adf_test_stat: float
    adf_pvalue: float
    adjusted_pvalue: float
    multiple_testing_method: str
    num_hypotheses_tested: int
    half_life_days: Optional[float]
    spread_mean: Decimal
    spread_std: Decimal
    selected: bool
    rejection_reasons: Tuple[str, ...]
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class SpreadSignal:
    """Causal out-of-sample spread signal derived solely from ``CointegrationFit(train_end)``."""

    signal_id: str
    pair_id: str
    fit_id: str
    trade_date: date
    observation_time_utc: datetime
    y_price_inr: Decimal
    x_price_inr: Decimal
    spread_value: Decimal
    zscore: float
    action: SignalAction
    position_direction: int  # +1 long spread (long Y, short X), -1 short spread, 0 flat
    reason: str
    execution_mode: str
    session_label_ist: str = IST_SESSION_LABEL
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class CostBreakdown:
    """Exact INR transaction and short-carry cost breakdown for a round-trip pair trade."""

    brokerage_inr: Decimal
    stt_inr: Decimal
    exchange_txn_inr: Decimal
    sebi_fee_inr: Decimal
    stamp_duty_inr: Decimal
    gst_inr: Decimal
    slippage_inr: Decimal
    borrow_carry_inr: Decimal
    total_cost_inr: Decimal
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class PaperTrade:
    """Completed or force-closed paper trade in exact INR decimals."""

    trade_id: str
    pair_id: str
    fit_id: str
    direction: int  # +1 long spread (long Y, short X), -1 short spread (short Y, long X)
    entry_date: date
    exit_date: date
    holding_days: int
    y_qty: int
    x_qty: int
    y_entry_inr: Decimal
    x_entry_inr: Decimal
    y_exit_inr: Decimal
    x_exit_inr: Decimal
    gross_notional_inr: Decimal
    gross_pnl_inr: Decimal
    costs: CostBreakdown
    net_pnl_inr: Decimal
    exit_reason: str
    feasibility: ExecutionFeasibility
    is_hypothetical: bool
    warnings: Tuple[str, ...] = field(default_factory=tuple)
    execution_mode: str = "fixture"
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class FoldMetrics:
    """Out-of-sample walk-forward fold performance and feasibility diagnostics."""

    fold_id: str
    fold_index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    universe_size: int
    candidate_pairs_tested: int
    selected_pairs: Tuple[str, ...]
    feasible_pairs: Tuple[str, ...]
    infeasible_pairs: Dict[str, str]
    trades_executed: int
    gross_pnl_inr: Decimal
    total_costs_inr: Decimal
    net_pnl_inr: Decimal
    gross_return_pct: float
    net_return_pct: float
    annualized_sharpe_net: Optional[float]
    max_drawdown_pct: float
    max_gross_exposure_ratio: float
    max_net_exposure_ratio: float
    win_rate: Optional[float]
    avg_holding_days: Optional[float]
    contains_hypothetical_shorts: bool
    warnings: Tuple[str, ...] = field(default_factory=tuple)
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class BaselineComparison:
    """Comparison of walk-forward stat-arb net OOS results against a naive baseline."""

    baseline_name: str
    description: str
    total_net_return_pct: float
    annualized_sharpe: Optional[float]
    max_drawdown_pct: float
    excess_return_vs_baseline_pct: float
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class RegimeSlice:
    """Out-of-sample performance broken down by market volatility or trend regime."""

    regime_name: str
    trading_days: int
    mean_daily_return_bps: float
    cumulative_return_pct: float
    annualized_volatility_pct: float
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class RollingStabilityPoint:
    """Stretch-goal rolling stability monitor point for a selected pair."""

    pair_id: str
    as_of_date: date
    rolling_beta: float
    beta_drift_pct: float
    rolling_adf_pvalue: float
    is_stable: bool
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class BootstrapInterval:
    """Stretch-goal moving block-bootstrap uncertainty interval on OOS metrics."""

    metric_name: str
    point_estimate: float
    ci_lower_95: float
    ci_upper_95: float
    block_size: int
    num_samples: int
    seed: int
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))


@dataclass(frozen=True)
class RobustnessReport:
    """Complete machine-readable walk-forward robustness report."""

    report_id: str
    generated_at_utc: datetime
    execution_mode: str
    disclaimer: str
    config: Dict[str, Any]
    source_metadata: Dict[str, Any]
    folds: Tuple[FoldMetrics, ...]
    aggregate_gross_pnl_inr: Decimal
    aggregate_total_costs_inr: Decimal
    aggregate_net_pnl_inr: Decimal
    aggregate_net_return_pct: float
    aggregate_sharpe_net: Optional[float]
    aggregate_max_drawdown_pct: float
    total_trades: int
    contains_hypothetical_shorts: bool
    baselines: Tuple[BaselineComparison, ...]
    regime_sensitivity: Tuple[RegimeSlice, ...]
    rolling_stability: Tuple[RollingStabilityPoint, ...]
    bootstrap_intervals: Tuple[BootstrapInterval, ...]
    assumptions: Tuple[str, ...]
    observability: Dict[str, Any]
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return _to_json_ready(asdict(self))

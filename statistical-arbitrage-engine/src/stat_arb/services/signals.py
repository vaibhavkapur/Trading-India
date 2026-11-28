"""M3 — Causal spread and z-score signal generation using training-window parameters only."""

from __future__ import annotations

import math
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Tuple

from stat_arb.config import BacktestConfig
from stat_arb.domain.contracts import (
    CointegrationFit,
    SignalAction,
    SpreadSignal,
)
from stat_arb.errors import ErrorCode, require

_DEC6 = Decimal("0.000001")


def compute_spread_and_zscore(
    fit: CointegrationFit,
    y_price_inr: Decimal,
    x_price_inr: Decimal,
) -> Tuple[Decimal, float]:
    """Compute spread and z-score using ONLY parameters frozen at ``fit.train_end``."""
    require(
        y_price_inr > Decimal("0") and x_price_inr > Decimal("0"),
        ErrorCode.INVALID_INPUT,
        "Prices must be strictly positive for spread computation",
        pair_id=fit.pair_id,
    )
    require(
        fit.spread_std > Decimal("0"),
        ErrorCode.INVALID_INPUT,
        "fit.spread_std must be strictly positive",
        fit_id=fit.fit_id,
    )

    if fit.hedge_ratio.use_log_prices:
        y_val = Decimal(str(math.log(float(y_price_inr))))
        x_val = Decimal(str(math.log(float(x_price_inr))))
    else:
        y_val = y_price_inr
        x_val = x_price_inr

    spread = (y_val - (fit.hedge_ratio.intercept + fit.hedge_ratio.beta * x_val)).quantize(
        _DEC6, rounding=ROUND_HALF_UP
    )
    zscore = float((spread - fit.spread_mean) / fit.spread_std)
    return spread, round(zscore, 6)


def evaluate_signal(
    fit: CointegrationFit,
    trade_date: date,
    observation_time_utc: datetime,
    y_price_inr: Decimal,
    x_price_inr: Decimal,
    current_direction: int,
    days_held: int,
    config: BacktestConfig,
    execution_mode: str = "fixture",
) -> SpreadSignal:
    """Evaluate causal entry, exit, or stop-loss action on an out-of-sample bar."""
    require(
        trade_date > fit.train_end,
        ErrorCode.LOOKAHEAD_VIOLATION,
        f"Out-of-sample signal trade_date {trade_date.isoformat()} must be > train_end {fit.train_end.isoformat()}",
        pair_id=fit.pair_id,
        train_end=fit.train_end.isoformat(),
        trade_date=trade_date.isoformat(),
    )

    spread, zscore = compute_spread_and_zscore(fit, y_price_inr, x_price_inr)

    action = SignalAction.FLAT
    next_direction = current_direction
    reason = "HOLD_FLAT" if current_direction == 0 else "HOLD_POSITION"

    if current_direction == 0:
        if zscore <= -config.entry_zscore and abs(zscore) < config.stop_loss_zscore:
            action = SignalAction.ENTER_LONG_SPREAD
            next_direction = 1
            reason = f"ZSCORE_BELOW_NEG_ENTRY ({zscore:.3f} <= -{config.entry_zscore})"
        elif zscore >= config.entry_zscore and abs(zscore) < config.stop_loss_zscore:
            action = SignalAction.ENTER_SHORT_SPREAD
            next_direction = -1
            reason = f"ZSCORE_ABOVE_POS_ENTRY ({zscore:.3f} >= +{config.entry_zscore})"
    else:
        if abs(zscore) >= config.stop_loss_zscore:
            action = SignalAction.STOP_LOSS
            next_direction = 0
            reason = f"STOP_LOSS_BREACHED (|z|={abs(zscore):.3f} >= {config.stop_loss_zscore})"
        elif days_held >= config.max_holding_days:
            action = SignalAction.EXIT
            next_direction = 0
            reason = f"MAX_HOLDING_DAYS_REACHED ({days_held} >= {config.max_holding_days})"
        elif current_direction == 1 and zscore >= -config.exit_zscore:
            action = SignalAction.EXIT
            next_direction = 0
            reason = f"MEAN_REVERSION_EXIT_LONG ({zscore:.3f} >= -{config.exit_zscore})"
        elif current_direction == -1 and zscore <= config.exit_zscore:
            action = SignalAction.EXIT
            next_direction = 0
            reason = f"MEAN_REVERSION_EXIT_SHORT ({zscore:.3f} <= +{config.exit_zscore})"

    return SpreadSignal(
        signal_id=f"sig_{fit.pair_id}_{trade_date.isoformat()}",
        pair_id=fit.pair_id,
        fit_id=fit.fit_id,
        trade_date=trade_date,
        observation_time_utc=observation_time_utc,
        y_price_inr=y_price_inr,
        x_price_inr=x_price_inr,
        spread_value=spread,
        zscore=zscore,
        action=action,
        position_direction=next_direction,
        reason=reason,
        execution_mode=execution_mode,
    )

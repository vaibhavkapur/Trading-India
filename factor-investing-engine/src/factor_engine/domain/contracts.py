"""Output contracts of the pipeline.

``FactorObservation`` -> ``UniverseSnapshot`` -> ``PortfolioWeights`` -> ``Rebalance`` ->
``Attribution``. Each carries a schema version and a stable ID, and each has a ``validate``
method that is called where the object crosses a service boundary.

Unknown values stay unknown: a missing factor value is ``None`` with a reason code, never 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import polars as pl

from factor_engine.domain.money import PPM
from factor_engine.domain.timeutil import iso_utc, to_aware_utc, to_naive_utc
from factor_engine.errors import EngineError, ErrorCode

CONTRACT_SCHEMA_VERSION = "1.0.0"

STATUS_OK = "OK"
STATUS_MISSING = "MISSING"

SIDE_BUY = "BUY"
SIDE_SELL = "SELL"

OBSERVATION_FRAME_SCHEMA: Dict[str, pl.DataType] = {
    "observation_id": pl.String(),
    "instrument_id": pl.String(),
    "factor_id": pl.String(),
    "factor_version": pl.String(),
    "as_of_utc": pl.Datetime("us"),
    "value": pl.Float64(),
    "unit": pl.String(),
    "available_at_utc": pl.Datetime("us"),
    "status": pl.String(),
    "missing_reason": pl.String(),
    "source": pl.String(),
}


def _invalid(message: str, **details: Any) -> EngineError:
    return EngineError(ErrorCode.INVALID_INPUT, message, details)


@dataclass(frozen=True)
class FactorObservation:
    """One factor value for one instrument, with the time its inputs became public."""

    observation_id: str
    instrument_id: str
    factor_id: str
    factor_version: str
    as_of: datetime
    value: Optional[float]
    unit: str
    available_at: Optional[datetime]
    status: str
    missing_reason: Optional[str]
    source: str
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "observation_id": self.observation_id,
            "instrument_id": self.instrument_id,
            "factor_id": self.factor_id,
            "factor_version": self.factor_version,
            "as_of": iso_utc(self.as_of),
            "value": self.value,
            "unit": self.unit,
            "available_at": iso_utc(self.available_at) if self.available_at else None,
            "status": self.status,
            "missing_reason": self.missing_reason,
            "source": self.source,
        }


@dataclass(frozen=True)
class FactorObservationSet:
    """All factor observations for one decision time, in columnar form."""

    as_of: datetime
    dataset_id: str
    frame: pl.DataFrame
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def validate(self) -> FactorObservationSet:
        frame = self.frame
        if dict(frame.schema) != OBSERVATION_FRAME_SCHEMA:
            raise EngineError(
                ErrorCode.SCHEMA_MISMATCH,
                "factor observation frame does not match the contract schema",
                {"actual": {k: str(v) for k, v in frame.schema.items()}},
            )
        as_of_naive = to_naive_utc(self.as_of)
        if frame.filter(pl.col("as_of_utc") != as_of_naive).height:
            raise _invalid("observations carry an as_of different from the set's as_of")
        if frame.select(pl.struct("instrument_id", "factor_id").is_duplicated().any()).item():
            raise _invalid("duplicate (instrument_id, factor_id) observation")

        ok = frame.filter(pl.col("status") == STATUS_OK)
        missing = frame.filter(pl.col("status") == STATUS_MISSING)
        if ok.height + missing.height != frame.height:
            raise _invalid("observation status must be OK or MISSING")

        malformed_ok = ok.filter(
            pl.col("value").is_null()
            | ~pl.col("value").is_finite()
            | pl.col("available_at_utc").is_null()
            | pl.col("missing_reason").is_not_null()
        )
        if malformed_ok.height:
            raise _invalid(
                "OK observations need a finite value, an availability time and no missing reason",
                observation_ids=malformed_ok["observation_id"].to_list()[:10],
            )
        coerced = missing.filter(pl.col("value").is_not_null() | pl.col("missing_reason").is_null())
        if coerced.height:
            raise _invalid(
                "MISSING observations must have a null value and a reason code",
                observation_ids=coerced["observation_id"].to_list()[:10],
            )
        late = ok.filter(pl.col("available_at_utc") > pl.col("as_of_utc"))
        if late.height:
            raise EngineError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                "factor observation uses an input that was not yet available at decision time",
                {
                    "count": late.height,
                    "observation_ids": late["observation_id"].to_list()[:10],
                },
            )
        return self

    def records(self) -> List[FactorObservation]:
        out: List[FactorObservation] = []
        for row in self.frame.iter_rows(named=True):
            available = row["available_at_utc"]
            out.append(
                FactorObservation(
                    observation_id=row["observation_id"],
                    instrument_id=row["instrument_id"],
                    factor_id=row["factor_id"],
                    factor_version=row["factor_version"],
                    as_of=to_aware_utc(row["as_of_utc"]),
                    value=row["value"],
                    unit=row["unit"],
                    available_at=to_aware_utc(available) if available is not None else None,
                    status=row["status"],
                    missing_reason=row["missing_reason"],
                    source=row["source"],
                    schema_version=self.schema_version,
                )
            )
        return out


@dataclass(frozen=True)
class UniverseSnapshot:
    """Point-in-time investable universe: who is in, who is out and why."""

    snapshot_id: str
    as_of: datetime
    dataset_id: str
    rules: Dict[str, Any]
    members: Tuple[str, ...]
    sectors: Dict[str, str]
    exclusions: Dict[str, Tuple[str, ...]]
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def validate(self) -> UniverseSnapshot:
        if list(self.members) != sorted(set(self.members)):
            raise _invalid("universe members must be sorted and unique")
        overlap = set(self.members) & set(self.exclusions)
        if overlap:
            raise _invalid("instrument both included and excluded", instruments=sorted(overlap))
        if set(self.sectors) != set(self.members):
            raise _invalid("every universe member needs exactly one sector")
        if any(not reasons for reasons in self.exclusions.values()):
            raise _invalid("every exclusion needs at least one reason code")
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "snapshot_id": self.snapshot_id,
            "as_of": iso_utc(self.as_of),
            "dataset_id": self.dataset_id,
            "rules": self.rules,
            "members": list(self.members),
            "sectors": dict(sorted(self.sectors.items())),
            "exclusions": {k: list(v) for k, v in sorted(self.exclusions.items())},
        }


@dataclass(frozen=True)
class PortfolioWeights:
    """Long-only target weights in parts-per-million; instruments plus cash sum to exactly PPM.

    ``cap_exempt_instruments`` / ``cap_exempt_sectors`` list holdings that could not be traded
    at decision time and therefore may sit above a cap; the reason is in ``diagnostics``.
    """

    portfolio_id: str
    as_of: datetime
    universe_snapshot_id: str
    weights_ppm: Dict[str, int]
    cash_ppm: int
    sectors: Dict[str, str]
    name_cap_ppm: int
    sector_cap_ppm: int
    cap_exempt_instruments: Tuple[str, ...] = ()
    cap_exempt_sectors: Tuple[str, ...] = ()
    diagnostics: Dict[str, Any] = field(default_factory=dict)
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def sector_weights_ppm(self) -> Dict[str, int]:
        totals: Dict[str, int] = {}
        for instrument, weight in self.weights_ppm.items():
            sector = self.sectors[instrument]
            totals[sector] = totals.get(sector, 0) + weight
        return dict(sorted(totals.items()))

    def validate(self) -> PortfolioWeights:
        for instrument, weight in self.weights_ppm.items():
            if not isinstance(weight, int) or isinstance(weight, bool):
                raise _invalid("weights must be integer ppm", instrument=instrument)
            if weight <= 0:
                raise _invalid("held weights must be positive (long-only)", instrument=instrument)
            if instrument not in self.sectors:
                raise _invalid("weight without a sector", instrument=instrument)
            if weight > self.name_cap_ppm and instrument not in self.cap_exempt_instruments:
                raise _invalid(
                    "name cap breached",
                    instrument=instrument,
                    weight_ppm=weight,
                    name_cap_ppm=self.name_cap_ppm,
                )
        if not isinstance(self.cash_ppm, int) or self.cash_ppm < 0:
            raise _invalid("cash weight must be a non-negative integer ppm")
        total = sum(self.weights_ppm.values()) + self.cash_ppm
        if total != PPM:
            raise _invalid("weights plus cash must sum to exactly 1,000,000 ppm", total_ppm=total)
        for sector, weight in self.sector_weights_ppm().items():
            if weight > self.sector_cap_ppm and sector not in self.cap_exempt_sectors:
                raise _invalid(
                    "sector cap breached",
                    sector=sector,
                    weight_ppm=weight,
                    sector_cap_ppm=self.sector_cap_ppm,
                )
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "portfolio_id": self.portfolio_id,
            "as_of": iso_utc(self.as_of),
            "universe_snapshot_id": self.universe_snapshot_id,
            "weights_ppm": dict(sorted(self.weights_ppm.items())),
            "cash_ppm": self.cash_ppm,
            "sector_weights_ppm": self.sector_weights_ppm(),
            "name_cap_ppm": self.name_cap_ppm,
            "sector_cap_ppm": self.sector_cap_ppm,
            "cap_exempt_instruments": list(self.cap_exempt_instruments),
            "cap_exempt_sectors": list(self.cap_exempt_sectors),
            "diagnostics": self.diagnostics,
        }


@dataclass(frozen=True)
class Trade:
    instrument_id: str
    side: str
    quantity: int
    price_paise: int
    notional_paise: int
    costs_paise: Dict[str, int]

    @property
    def total_cost_paise(self) -> int:
        return sum(self.costs_paise.values())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "side": self.side,
            "quantity": self.quantity,
            "price_paise": self.price_paise,
            "notional_paise": self.notional_paise,
            "costs_paise": dict(sorted(self.costs_paise.items())),
            "total_cost_paise": self.total_cost_paise,
        }


@dataclass(frozen=True)
class Rebalance:
    """A simulated rebalance: decided at ``decision_time``, filled at ``execution_date`` close.

    All money is integer paise, so the ledger identities in ``validate`` hold exactly.
    Simulated fills are not orders; nothing here was sent to a broker.
    """

    rebalance_id: str
    portfolio_id: str
    signal_date: date
    decision_time: datetime
    execution_date: date
    nav_pre_paise: int
    nav_post_paise: int
    cash_pre_paise: int
    cash_post_paise: int
    trades: Tuple[Trade, ...]
    skipped: Tuple[Tuple[str, str], ...]
    execution_mode: str = "simulated"
    schema_version: str = CONTRACT_SCHEMA_VERSION

    @property
    def buy_notional_paise(self) -> int:
        return sum(t.notional_paise for t in self.trades if t.side == SIDE_BUY)

    @property
    def sell_notional_paise(self) -> int:
        return sum(t.notional_paise for t in self.trades if t.side == SIDE_SELL)

    @property
    def costs_paise(self) -> Dict[str, int]:
        totals: Dict[str, int] = {}
        for trade in self.trades:
            for component, amount in trade.costs_paise.items():
                totals[component] = totals.get(component, 0) + amount
        return dict(sorted(totals.items()))

    @property
    def total_cost_paise(self) -> int:
        return sum(t.total_cost_paise for t in self.trades)

    @property
    def turnover_ppm(self) -> int:
        """One-way turnover: half of traded notional over pre-trade NAV, in ppm (floored)."""
        if self.nav_pre_paise <= 0:
            return 0
        traded = self.buy_notional_paise + self.sell_notional_paise
        return traded * PPM // (2 * self.nav_pre_paise)

    def validate(self) -> Rebalance:
        if self.execution_date <= self.signal_date:
            raise EngineError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                "execution must be strictly after the signal date",
                {"signal_date": str(self.signal_date), "execution_date": str(self.execution_date)},
            )
        for trade in self.trades:
            if trade.side not in (SIDE_BUY, SIDE_SELL) or trade.quantity <= 0:
                raise _invalid("malformed trade", instrument=trade.instrument_id)
            if trade.notional_paise != trade.quantity * trade.price_paise:
                raise _invalid("trade notional != quantity * price", instrument=trade.instrument_id)
            if any(amount < 0 for amount in trade.costs_paise.values()):
                raise _invalid("negative cost component", instrument=trade.instrument_id)
        expected_cash = (
            self.cash_pre_paise
            + self.sell_notional_paise
            - self.buy_notional_paise
            - self.total_cost_paise
        )
        if expected_cash != self.cash_post_paise or self.cash_post_paise < 0:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK,
                "cash ledger does not reconcile",
                {"expected_cash_paise": expected_cash, "cash_post_paise": self.cash_post_paise},
            )
        if self.nav_pre_paise - self.total_cost_paise != self.nav_post_paise:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK,
                "NAV change across the rebalance must equal total costs",
                {
                    "nav_pre_paise": self.nav_pre_paise,
                    "nav_post_paise": self.nav_post_paise,
                    "total_cost_paise": self.total_cost_paise,
                },
            )
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "rebalance_id": self.rebalance_id,
            "portfolio_id": self.portfolio_id,
            "execution_mode": self.execution_mode,
            "signal_date": self.signal_date.isoformat(),
            "decision_time": iso_utc(self.decision_time),
            "execution_date": self.execution_date.isoformat(),
            "nav_pre_paise": self.nav_pre_paise,
            "nav_post_paise": self.nav_post_paise,
            "cash_pre_paise": self.cash_pre_paise,
            "cash_post_paise": self.cash_post_paise,
            "buy_notional_paise": self.buy_notional_paise,
            "sell_notional_paise": self.sell_notional_paise,
            "turnover_ppm": self.turnover_ppm,
            "costs_paise": self.costs_paise,
            "total_cost_paise": self.total_cost_paise,
            "trades": [t.to_dict() for t in self.trades],
            "skipped": [{"instrument_id": i, "reason": r} for i, r in self.skipped],
        }


@dataclass(frozen=True)
class Attribution:
    """Exact P&L attribution for one holding period.

    The period runs from just after the rebalance on ``period_start`` to just before the next
    one on ``period_end``. ``cost_paise`` is what the opening rebalance cost. Price P&L by
    instrument sums to the NAV change with a residual of exactly zero paise.
    """

    attribution_id: str
    period_start: date
    period_end: date
    nav_before_costs_paise: int
    nav_start_paise: int
    nav_end_paise: int
    pnl_by_instrument_paise: Dict[str, int]
    pnl_by_sector_paise: Dict[str, int]
    cost_paise: int
    cost_by_component_paise: Dict[str, int]
    benchmark_id: str
    benchmark_return: Optional[float]
    schema_version: str = CONTRACT_SCHEMA_VERSION

    @property
    def price_pnl_paise(self) -> int:
        return sum(self.pnl_by_instrument_paise.values())

    @property
    def residual_paise(self) -> int:
        return self.nav_end_paise - self.nav_start_paise - self.price_pnl_paise

    @property
    def gross_return(self) -> float:
        return self.price_pnl_paise / self.nav_before_costs_paise

    @property
    def net_return(self) -> float:
        return self.nav_end_paise / self.nav_before_costs_paise - 1.0

    @property
    def active_return(self) -> Optional[float]:
        if self.benchmark_return is None:
            return None
        return self.net_return - self.benchmark_return

    def validate(self) -> Attribution:
        if self.nav_before_costs_paise - self.cost_paise != self.nav_start_paise:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK, "attribution: opening costs do not reconcile"
            )
        if sum(self.cost_by_component_paise.values()) != self.cost_paise:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK, "attribution: cost components do not sum to total"
            )
        if sum(self.pnl_by_sector_paise.values()) != self.price_pnl_paise:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK, "attribution: sector P&L != instrument P&L"
            )
        if self.residual_paise != 0:
            raise EngineError(
                ErrorCode.RECONCILIATION_BREAK,
                "attribution: unexplained NAV change",
                {"residual_paise": self.residual_paise},
            )
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "attribution_id": self.attribution_id,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "nav_before_costs_paise": self.nav_before_costs_paise,
            "nav_start_paise": self.nav_start_paise,
            "nav_end_paise": self.nav_end_paise,
            "price_pnl_paise": self.price_pnl_paise,
            "pnl_by_sector_paise": dict(sorted(self.pnl_by_sector_paise.items())),
            "pnl_by_instrument_paise": dict(sorted(self.pnl_by_instrument_paise.items())),
            "cost_paise": self.cost_paise,
            "cost_by_component_paise": dict(sorted(self.cost_by_component_paise.items())),
            "residual_paise": self.residual_paise,
            "gross_return": self.gross_return,
            "net_return": self.net_return,
            "benchmark_id": self.benchmark_id,
            "benchmark_return": self.benchmark_return,
            "active_return": self.active_return,
        }

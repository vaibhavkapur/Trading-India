"""Daily close history, loaded and aligned with Polars.

Input is a long CSV with columns ``date, economic_key, close``. Dates on
which any requested underlying has no close are dropped, so returns are only
ever computed between days where the whole requested set was observed.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from datetime import date

import numpy as np
import polars as pl

from cross_broker_risk.domain.historical import ReturnsTable
from cross_broker_risk.errors import ErrorCode, RiskEngineError

_COLUMNS = ["date", "economic_key", "close"]


class PriceHistory:
    def __init__(self, closes: pl.DataFrame) -> None:
        self._closes = closes
        self.keys = tuple(sorted(closes["economic_key"].unique().to_list()))

    @classmethod
    def from_csv(cls, raw: bytes, label: str) -> PriceHistory:
        try:
            frame = pl.read_csv(
                io.BytesIO(raw),
                schema_overrides={"date": pl.Date, "economic_key": pl.Utf8, "close": pl.Float64},
            )
        except Exception as exc:  # polars raises several unrelated error types
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{label}: could not be read as price history CSV"
            ) from exc
        if frame.columns != _COLUMNS:
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{label}: expected columns {', '.join(_COLUMNS)}"
            )
        if frame.height == 0:
            raise RiskEngineError(ErrorCode.INVALID_INPUT, f"{label}: no rows")
        if sum(frame.null_count().row(0)) > 0:
            raise RiskEngineError(ErrorCode.INVALID_INPUT, f"{label}: contains empty values")
        closes = frame["close"]
        if not bool(closes.is_finite().all()) or float(closes.min()) <= 0:  # type: ignore[arg-type]
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{label}: closes must be finite and positive"
            )
        if frame.select(["date", "economic_key"]).is_duplicated().any():
            raise RiskEngineError(
                ErrorCode.INVALID_INPUT, f"{label}: duplicate (date, economic_key) rows"
            )
        return cls(frame)

    def aligned_returns(self, keys: Sequence[str], until: date) -> ReturnsTable:
        """Simple daily returns for ``keys`` using closes dated on or before ``until``."""
        present = [k for k in keys if k in self.keys]
        missing = tuple(k for k in keys if k not in self.keys)
        if not present:
            return ReturnsTable((), (), np.empty((0, 0)), missing, 0)

        wide = (
            self._closes.filter(pl.col("economic_key").is_in(present) & (pl.col("date") <= until))
            .pivot(on="economic_key", index="date", values="close")
            .sort("date")
        )
        # A key with no rows before `until` produces no column at all.
        for key in present:
            if key not in wide.columns:
                wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(key))
        aligned = wide.select(["date", *present]).drop_nulls()
        dropped = wide.height - aligned.height

        if aligned.height < 2:
            return ReturnsTable(tuple(present), (), np.empty((0, len(present))), missing, dropped)

        closes = aligned.select(present).to_numpy().astype(np.float64)
        returns = closes[1:] / closes[:-1] - 1.0
        dates = tuple(aligned["date"].to_list()[1:])
        return ReturnsTable(tuple(present), dates, returns, missing, dropped)

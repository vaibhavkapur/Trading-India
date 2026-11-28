"""Point-in-time queries over a dataset's Parquet bars, using DuckDB.

The simulator builds its point-in-time view in memory. This store answers the same
question in SQL, directly against the files: "what did the bars look like to someone
standing at this instant?" It is what the ``pit-query`` and ``validate`` commands use,
and the test suite checks that both implementations give the same answer.

Timestamps are compared as epoch microseconds, so no result depends on a session
timezone setting.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from ..domain.timeutil import fmt_ts, from_epoch_us, to_epoch_us
from ..errors import BacktestError, ErrorCode

_COLUMNS = (
    "instrument_id",
    "session_date",
    "revision",
    "open_e4",
    "high_e4",
    "low_e4",
    "close_e4",
    "volume",
    "as_of",
    "available_at",
)


class PitStore:
    def __init__(self, dataset_dir: str | Path) -> None:
        root = Path(dataset_dir)
        self._bars = root / "bars.parquet"
        if not self._bars.exists():
            if (root / "bars.csv").exists():
                raise BacktestError(
                    ErrorCode.MISSING_CAPABILITY,
                    "point-in-time SQL queries need Parquet bars; this dataset has CSV bars",
                    path=str(root),
                )
            raise BacktestError(
                ErrorCode.SOURCE_UNAVAILABLE,
                f"{root} has no bars.parquet",
                path=str(root),
            )
        self._con = duckdb.connect(":memory:")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> PitStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _query(self, sql: str, params: Sequence[Any]) -> list[tuple[Any, ...]]:
        try:
            return self._con.execute(sql, list(params)).fetchall()
        except duckdb.Error as exc:
            raise BacktestError(
                ErrorCode.SOURCE_UNAVAILABLE,
                f"query against {self._bars.name} failed: {type(exc).__name__}",
                path=str(self._bars),
            ) from exc

    def bars_as_of(
        self,
        as_of: datetime,
        *,
        instrument_ids: Sequence[str] | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[dict[str, Any]]:
        """The latest revision of each bar that had been published by ``as_of``."""
        conditions = ["epoch_us(available_at) <= ?"]
        params: list[Any] = [to_epoch_us(as_of)]
        if instrument_ids is not None:
            conditions.append("instrument_id IN (SELECT unnest(?))")
            params.append(list(instrument_ids))
        if start is not None:
            conditions.append("session_date >= ?")
            params.append(start)
        if end is not None:
            conditions.append("session_date <= ?")
            params.append(end)
        sql = (
            "SELECT instrument_id, session_date, revision, open_e4, high_e4, low_e4, "
            "close_e4, volume, epoch_us(as_of), epoch_us(available_at) "
            "FROM read_parquet(?) WHERE " + " AND ".join(conditions) + " "
            "QUALIFY row_number() OVER ("
            "PARTITION BY instrument_id, session_date ORDER BY revision DESC) = 1 "
            "ORDER BY instrument_id, session_date"
        )
        rows = self._query(sql, [str(self._bars), *params])
        out = []
        for row in rows:
            record = dict(zip(_COLUMNS, row))
            record["as_of"] = from_epoch_us(record["as_of"])
            record["available_at"] = from_epoch_us(record["available_at"])
            out.append(record)
        return out

    def revised_bars(self) -> list[dict[str, Any]]:
        """Bars that have been corrected, with when each version became available."""
        rows = self._query(
            "SELECT instrument_id, session_date, count(*), "
            "min(epoch_us(available_at)), max(epoch_us(available_at)) "
            "FROM read_parquet(?) GROUP BY instrument_id, session_date "
            "HAVING count(*) > 1 ORDER BY instrument_id, session_date",
            [str(self._bars)],
        )
        return [
            {
                "instrument_id": row[0],
                "session_date": row[1].isoformat(),
                "revisions": row[2],
                "first_available_at": fmt_ts(from_epoch_us(row[3])),
                "last_available_at": fmt_ts(from_epoch_us(row[4])),
            }
            for row in rows
        ]

    def coverage(self) -> list[dict[str, Any]]:
        """Per instrument: how many sessions have a bar, and over what range."""
        rows = self._query(
            "SELECT instrument_id, count(DISTINCT session_date), count(*), "
            "min(session_date), max(session_date) "
            "FROM read_parquet(?) GROUP BY instrument_id ORDER BY instrument_id",
            [str(self._bars)],
        )
        return [
            {
                "instrument_id": row[0],
                "sessions_with_bar": row[1],
                "bar_rows": row[2],
                "first_session": row[3].isoformat(),
                "last_session": row[4].isoformat(),
            }
            for row in rows
        ]

    def publication_lag(self) -> dict[str, Any]:
        """How long after the close bars were published, in seconds."""
        rows = self._query(
            "SELECT count(*), min(lag), median(lag), max(lag) FROM ("
            "SELECT (epoch_us(available_at) - epoch_us(as_of)) / 1000000.0 AS lag "
            "FROM read_parquet(?))",
            [str(self._bars)],
        )
        count, low, middle, high = rows[0]
        return {
            "bar_rows": count,
            "min_seconds": low,
            "median_seconds": middle,
            "max_seconds": high,
        }

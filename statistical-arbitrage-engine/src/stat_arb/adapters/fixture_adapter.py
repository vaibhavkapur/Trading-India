"""Offline Polars + DuckDB fixture adapter with checksum and freshness validation."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import duckdb
import polars as pl

from stat_arb import SCHEMA_VERSION
from stat_arb.domain.contracts import (
    BarRecord,
    BorrowAvailabilityRecord,
    InstrumentRecord,
)
from stat_arb.domain.validation import (
    validate_bar,
    validate_borrow,
    validate_instrument,
    validate_schema_version,
)
from stat_arb.errors import ErrorCode, StatArbError


def _parse_decimal(val: Optional[str]) -> Optional[Decimal]:
    if val is None:
        return None
    return Decimal(str(val))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class DuckDBFixtureAdapter:
    """Offline synthetic data adapter backed by Polars frames and DuckDB SQL views."""

    def __init__(self, fixture_dir: Path, verify_checksums: bool = True) -> None:
        self.fixture_dir = Path(fixture_dir)
        manifest_path = self.fixture_dir / "manifest.json"
        if not manifest_path.exists():
            raise StatArbError(
                ErrorCode.SOURCE_UNAVAILABLE,
                f"Fixture manifest not found at {manifest_path}",
                fixture_dir=str(self.fixture_dir),
            )
        try:
            self.manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise StatArbError(
                ErrorCode.INVALID_INPUT,
                f"Malformed fixture manifest: {exc}",
                fixture_dir=str(self.fixture_dir),
            ) from exc

        validate_schema_version(
            str(self.manifest.get("schema_version", "")),
            "FixtureManifest",
        )

        for fname in ("instruments.parquet", "bars.parquet", "borrow.parquet"):
            fpath = self.fixture_dir / fname
            if not fpath.exists():
                raise StatArbError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    f"Missing required fixture file '{fname}'",
                    path=str(fpath),
                )
            if verify_checksums:
                expected_hash = self.manifest.get("files", {}).get(fname, {}).get("sha256")
                if expected_hash and _sha256_file(fpath) != expected_hash:
                    raise StatArbError(
                        ErrorCode.INVALID_INPUT,
                        f"Checksum mismatch for fixture file '{fname}'",
                        file=fname,
                    )

        inst_path = self.fixture_dir / "instruments.parquet"
        bars_path = self.fixture_dir / "bars.parquet"
        borrow_path = self.fixture_dir / "borrow.parquet"

        self._bars_schema = pl.read_parquet(bars_path).schema
        self._conn = duckdb.connect(":memory:")
        self._conn.execute(
            "CREATE TABLE instruments_tbl AS SELECT * FROM read_parquet(?)",
            [str(inst_path)],
        )
        self._conn.execute(
            "CREATE TABLE bars_tbl AS SELECT * FROM read_parquet(?)",
            [str(bars_path)],
        )
        self._conn.execute(
            "CREATE TABLE borrow_tbl AS SELECT * FROM read_parquet(?)",
            [str(borrow_path)],
        )

        self._trading_dates: List[date] = sorted(
            date.fromisoformat(row[0])
            for row in self._conn.execute(
                "SELECT DISTINCT trade_date FROM bars_tbl ORDER BY trade_date"
            ).fetchall()
        )
        if not self._trading_dates:
            raise StatArbError(
                ErrorCode.INVALID_INPUT,
                "Fixture bars dataset contains zero trading dates",
            )

    def close(self) -> None:
        self._conn.close()

    def get_source_metadata(self) -> Dict[str, Any]:
        return {
            "source": self.manifest.get("source", "synthetic_fixture_v1"),
            "mode": self.manifest.get("mode", "fixture"),
            "schema_version": self.manifest.get("schema_version", SCHEMA_VERSION),
            "seed": self.manifest.get("seed"),
            "date_range": self.manifest.get("date_range", {}),
            "fixture_dir": str(self.fixture_dir),
            "ground_truth": self.manifest.get("ground_truth", {}),
        }

    def get_trading_dates(self) -> List[date]:
        return list(self._trading_dates)

    def _check_freshness(self, requested_date: date) -> None:
        max_available = self._trading_dates[-1]
        min_available = self._trading_dates[0]
        if requested_date > max_available or requested_date < min_available:
            raise StatArbError(
                ErrorCode.STALE_INPUT,
                f"Requested date {requested_date.isoformat()} outside fixture coverage [{min_available.isoformat()}, {max_available.isoformat()}]",
                requested_date=requested_date.isoformat(),
                min_available=min_available.isoformat(),
                max_available=max_available.isoformat(),
            )

    def get_instruments(self, as_of_date: date) -> List[InstrumentRecord]:
        self._check_freshness(as_of_date)
        rows = self._conn.execute(
            """
            SELECT schema_version, instrument_id, isin, exchange, segment,
                   trading_symbol, sector, tick_size_inr, lot_size,
                   listing_date, delisting_date, effective_date,
                   source, observation_time_utc, ingestion_time_utc
            FROM instruments_tbl
            ORDER BY instrument_id
            """
        ).fetchall()

        records: List[InstrumentRecord] = []
        for r in rows:
            rec = InstrumentRecord(
                schema_version=str(r[0]),
                instrument_id=str(r[1]),
                isin=str(r[2]),
                exchange=str(r[3]),
                segment=str(r[4]),
                trading_symbol=str(r[5]),
                sector=str(r[6]),
                tick_size_inr=Decimal(str(r[7])),
                lot_size=int(r[8]),
                listing_date=date.fromisoformat(str(r[9])),
                delisting_date=date.fromisoformat(str(r[10])) if r[10] is not None else None,
                effective_date=date.fromisoformat(str(r[11])),
                source=str(r[12]),
                observation_time_utc=datetime.fromisoformat(str(r[13])),
                ingestion_time_utc=datetime.fromisoformat(str(r[14])),
            )
            validate_instrument(rec)
            records.append(rec)
        return records

    def get_bars_frame(
        self,
        instrument_ids: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        self._check_freshness(end_date)
        if not instrument_ids:
            return pl.DataFrame(schema=self._bars_schema)

        query = """
            SELECT *
            FROM bars_tbl
            WHERE list_contains(?, instrument_id)
              AND trade_date >= ?
              AND trade_date <= ?
            ORDER BY instrument_id, trade_date
        """
        params: List[Any] = [
            list(instrument_ids),
            start_date.isoformat(),
            end_date.isoformat(),
        ]
        cursor = self._conn.execute(query, params)
        rows = cursor.fetchall()
        col_names = [desc[0] for desc in (cursor.description or [])]
        if not rows:
            return pl.DataFrame(schema=self._bars_schema)
        return pl.DataFrame(rows, schema=col_names, orient="row")

    def get_bars(
        self,
        instrument_ids: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> List[BarRecord]:
        df = self.get_bars_frame(instrument_ids, start_date, end_date)
        records: List[BarRecord] = []
        for row in df.iter_rows(named=True):
            rec = BarRecord(
                schema_version=str(row["schema_version"]),
                instrument_id=str(row["instrument_id"]),
                trade_date=date.fromisoformat(str(row["trade_date"])),
                open_inr=_parse_decimal(row["open_inr"]),
                high_inr=_parse_decimal(row["high_inr"]),
                low_inr=_parse_decimal(row["low_inr"]),
                close_inr=_parse_decimal(row["close_inr"]),
                adj_close_inr=_parse_decimal(row["adj_close_inr"]),
                volume=int(row["volume"]) if row["volume"] is not None else None,
                turnover_inr=_parse_decimal(row["turnover_inr"]),
                is_suspended=bool(row["is_suspended"]),
                source=str(row["source"]),
                observation_time_utc=datetime.fromisoformat(str(row["observation_time_utc"])),
                ingestion_time_utc=datetime.fromisoformat(str(row["ingestion_time_utc"])),
                session_label_ist=str(row["session_label_ist"]),
            )
            validate_bar(rec)
            records.append(rec)
        return records

    def get_borrow_availability(
        self,
        instrument_ids: Sequence[str],
        as_of_date: date,
    ) -> Dict[str, Optional[BorrowAvailabilityRecord]]:
        """Return latest point-in-time borrow record with effective_date <= as_of_date."""
        self._check_freshness(as_of_date)
        result: Dict[str, Optional[BorrowAvailabilityRecord]] = {
            iid: None for iid in instrument_ids
        }
        if not instrument_ids:
            return result

        query = """
            WITH ranked AS (
                SELECT *,
                       ROW_NUMBER() OVER (
                           PARTITION BY instrument_id
                           ORDER BY effective_date DESC
                       ) AS rn
                FROM borrow_tbl
                WHERE list_contains(?, instrument_id)
                  AND effective_date <= ?
            )
            SELECT schema_version, instrument_id, effective_date,
                   slbm_eligible, borrow_available, borrow_fee_bps_annual,
                   max_short_qty, recall_risk, source,
                   observation_time_utc, ingestion_time_utc
            FROM ranked
            WHERE rn = 1
        """
        rows = self._conn.execute(query, [list(instrument_ids), as_of_date.isoformat()]).fetchall()
        for r in rows:
            rec = BorrowAvailabilityRecord(
                schema_version=str(r[0]),
                instrument_id=str(r[1]),
                effective_date=date.fromisoformat(str(r[2])),
                slbm_eligible=bool(r[3]) if r[3] is not None else None,
                borrow_available=bool(r[4]) if r[4] is not None else None,
                borrow_fee_bps_annual=_parse_decimal(r[5]),
                max_short_qty=int(r[6]) if r[6] is not None else None,
                recall_risk=str(r[7]),
                source=str(r[8]),
                observation_time_utc=datetime.fromisoformat(str(r[9])),
                ingestion_time_utc=datetime.fromisoformat(str(r[10])),
            )
            validate_borrow(rec)
            result[rec.instrument_id] = rec
        return result

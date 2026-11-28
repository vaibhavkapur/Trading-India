"""Deterministic SQLite persistence adapter (with documented PostgreSQL DDL parity)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from tax_cost_engine.domain.models import (
    ChargeBreakdown,
    FYSummaryReport,
    RealizedPnL,
    ReconciliationReport,
)

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS charge_breakdowns (
    breakdown_id TEXT PRIMARY KEY,
    trade_id TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    trade_date_ist TEXT NOT NULL,
    authoritative INTEGER NOT NULL,
    total_charges TEXT,
    payload_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS realized_pnl_events (
    realized_id TEXT PRIMARY KEY,
    close_trade_id TEXT NOT NULL,
    close_date_ist TEXT NOT NULL,
    lot_method TEXT NOT NULL,
    tax_bucket TEXT NOT NULL,
    net_pnl_after_all_charges TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliation_reports (
    reconciliation_id TEXT PRIMARY KEY,
    discrepancy_count INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    generated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fy_summary_reports (
    report_id TEXT PRIMARY KEY,
    financial_year TEXT NOT NULL,
    lot_method TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    generated_at_utc TEXT NOT NULL
);
"""


class LocalLedgerStore:
    """Idempotent SQLite store supporting restart and rerun verification offline."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SQLITE_DDL)

    def upsert_breakdowns(self, breakdowns: list[ChargeBreakdown]) -> int:
        with self._connect() as conn:
            for b in breakdowns:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO charge_breakdowns
                        (breakdown_id, trade_id, schedule_id, trade_date_ist, authoritative, total_charges, payload_json, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b.breakdown_id,
                        b.trade_id,
                        b.schedule_id,
                        b.trade_date_ist.isoformat(),
                        1 if b.authoritative else 0,
                        format(b.total_charges, "f") if b.total_charges is not None else None,
                        b.model_dump_json(),
                        b.ingested_at_utc.isoformat(),
                    ),
                )
        return len(breakdowns)

    def list_breakdowns(self) -> list[ChargeBreakdown]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM charge_breakdowns ORDER BY trade_date_ist, trade_id"
            ).fetchall()
        return [ChargeBreakdown.model_validate_json(r["payload_json"]) for r in rows]

    def upsert_realized_events(self, events: list[RealizedPnL]) -> int:
        with self._connect() as conn:
            for ev in events:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO realized_pnl_events
                        (realized_id, close_trade_id, close_date_ist, lot_method, tax_bucket, net_pnl_after_all_charges, payload_json, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev.realized_id,
                        ev.close_trade_id,
                        ev.close_date_ist.isoformat(),
                        ev.lot_method.value,
                        ev.tax_classification.bucket.value,
                        format(ev.net_pnl_after_all_charges, "f"),
                        ev.model_dump_json(),
                        ev.close_date_ist.isoformat(),
                    ),
                )
        return len(events)

    def list_realized_events(self) -> list[RealizedPnL]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM realized_pnl_events ORDER BY close_date_ist, realized_id"
            ).fetchall()
        return [RealizedPnL.model_validate_json(r["payload_json"]) for r in rows]

    def save_reconciliation(self, report: ReconciliationReport) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO reconciliation_reports
                    (reconciliation_id, discrepancy_count, payload_json, generated_at_utc)
                VALUES (?, ?, ?, ?)
                """,
                (
                    report.reconciliation_id,
                    report.discrepancy_count,
                    report.model_dump_json(),
                    report.generated_at_utc.isoformat(),
                ),
            )

    def save_fy_report(self, report: FYSummaryReport) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO fy_summary_reports
                    (report_id, financial_year, lot_method, payload_json, generated_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    report.report_id,
                    report.financial_year,
                    report.lot_method.value,
                    report.model_dump_json(),
                    report.generated_at_utc.isoformat(),
                ),
            )

    def get_fy_report(self, report_id: str) -> FYSummaryReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM fy_summary_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        if row is None:
            return None
        return FYSummaryReport.model_validate_json(row["payload_json"])

    def counts(self) -> dict[str, int]:
        with self._connect() as conn:
            tables = (
                "charge_breakdowns",
                "realized_pnl_events",
                "reconciliation_reports",
                "fy_summary_reports",
            )
            result: dict[str, int] = {}
            for table in tables:
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()  # noqa: S608
                result[table] = int(row["c"]) if row else 0
            return result

    def purge_all(self) -> dict[str, Any]:
        """Local data deletion procedure documented in docs/runbook.md."""
        with self._connect() as conn:
            conn.execute("DELETE FROM charge_breakdowns")
            conn.execute("DELETE FROM realized_pnl_events")
            conn.execute("DELETE FROM reconciliation_reports")
            conn.execute("DELETE FROM fy_summary_reports")
        return {"purged": True, "counts": self.counts(), "db_path": json.dumps(str(self._db_path))}

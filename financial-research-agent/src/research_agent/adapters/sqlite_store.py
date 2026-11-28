"""SQLite storage adapter: the offline default behind the storage port.

Document revisions are immutable rows, so a restatement adds a row and never rewrites history.
Timestamps are stored as fixed-width UTC strings and amounts as exact decimal strings inside the
contract JSON. A PostgreSQL/pgvector adapter is planned against the same method surface.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from ..domain.errors import ErrorCode, ResearchError
from ..domain.ids import db_timestamp
from ..domain.models import Document, Evidence, FinancialFact
from ..services.ports import Chunk

STORAGE_SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    version_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    issuer_id TEXT NOT NULL,
    published_at TEXT NOT NULL,
    status TEXT NOT NULL,
    body TEXT NOT NULL,
    raw BLOB,
    canonical_text TEXT,
    UNIQUE (document_id, revision)
);
CREATE INDEX IF NOT EXISTS documents_point_in_time ON documents (issuer_id, published_at);
CREATE TABLE IF NOT EXISTS facts (
    fact_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES documents (version_id) ON DELETE CASCADE,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS facts_by_version ON facts (version_id);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES documents (version_id) ON DELETE CASCADE,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES documents (version_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    text TEXT NOT NULL,
    context TEXT NOT NULL,
    vector TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_by_version ON chunks (version_id);
CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (
    brief_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


class SqliteStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _connect(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection: Optional[sqlite3.Connection] = None
        try:
            if write:
                connection = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
            else:
                uri = "file:" + quote(str(self.path.resolve())) + "?mode=ro"
                connection = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.execute("COMMIT")
        except sqlite3.Error as exc:
            if connection is not None and connection.in_transaction:
                connection.execute("ROLLBACK")
            raise ResearchError(
                ErrorCode.STORAGE_UNAVAILABLE,
                "the research store is unavailable or not initialised; run `make ingest` first",
            ) from exc
        except BaseException:
            if connection is not None and connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            if connection is not None:
                connection.close()

    # --- lifecycle ---------------------------------------------------------------------------

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(write=True) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, STORAGE_SCHEMA_VERSION):
                raise ResearchError(
                    ErrorCode.UNSUPPORTED_SCHEMA_VERSION,
                    f"the store uses storage schema {version}; this build supports {STORAGE_SCHEMA_VERSION}",
                )
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {STORAGE_SCHEMA_VERSION}")

    def reset(self) -> None:
        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)

    # --- documents ---------------------------------------------------------------------------

    def save_document(
        self,
        document: Document,
        raw: Optional[bytes],
        canonical_text: Optional[str],
        chunks: Sequence[Chunk],
        facts: Sequence[FinancialFact],
        evidence: Sequence[Evidence],
    ) -> None:
        """Write one revision and everything derived from it atomically."""
        with self._connect(write=True) as connection:
            connection.execute("DELETE FROM documents WHERE version_id = ?", (document.version_id,))
            connection.execute(
                "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document.version_id,
                    document.document_id,
                    document.revision,
                    document.issuer_id,
                    db_timestamp(document.published_at),
                    document.status,
                    document.model_dump_json(),
                    raw,
                    canonical_text,
                ),
            )
            connection.executemany(
                "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.chunk_id,
                        c.version_id,
                        c.ordinal,
                        c.kind,
                        c.start,
                        c.end,
                        c.text,
                        c.context,
                        json.dumps(c.vector),
                    )
                    for c in chunks
                ],
            )
            connection.executemany(
                "INSERT INTO facts VALUES (?, ?, ?)",
                [(f.fact_id, f.version_id, f.model_dump_json()) for f in facts],
            )
            connection.executemany(
                "INSERT INTO evidence VALUES (?, ?, ?)",
                [(e.evidence_id, e.version_id, e.model_dump_json()) for e in evidence],
            )

    def get_document(self, version_id: str) -> Optional[Document]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT body FROM documents WHERE version_id = ?", (version_id,)
            ).fetchone()
        return Document.model_validate_json(row["body"]) if row else None

    def get_content(self, version_id: str) -> Optional[tuple[bytes, str]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT raw, canonical_text FROM documents WHERE version_id = ?", (version_id,)
            ).fetchone()
        if row is None or row["raw"] is None or row["canonical_text"] is None:
            return None
        return bytes(row["raw"]), row["canonical_text"]

    def list_documents(
        self, issuer_id: Optional[str] = None, as_of: Optional[datetime] = None
    ) -> list[Document]:
        """Every stored revision published at or before ``as_of`` (all revisions when omitted)."""
        clauses, values = [], []
        if issuer_id is not None:
            clauses.append("issuer_id = ?")
            values.append(issuer_id)
        if as_of is not None:
            clauses.append("published_at <= ?")
            values.append(db_timestamp(as_of))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        query = "SELECT body FROM documents" + where + " ORDER BY document_id, revision"  # noqa: S608
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [Document.model_validate_json(row["body"]) for row in rows]

    # --- derived data ------------------------------------------------------------------------

    def _by_versions(
        self, table: str, columns: str, version_ids: Sequence[str], order: str
    ) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = []
        ids = list(version_ids)
        with self._connect() as connection:
            for offset in range(0, len(ids), 500):
                batch = ids[offset : offset + 500]
                marks = ",".join("?" for _ in batch)
                query = f"SELECT {columns} FROM {table} WHERE version_id IN ({marks}) ORDER BY {order}"  # noqa: S608
                rows.extend(connection.execute(query, batch).fetchall())
        return rows

    def facts_for_versions(self, version_ids: Sequence[str]) -> list[FinancialFact]:
        rows = self._by_versions("facts", "body", version_ids, "rowid")
        return [FinancialFact.model_validate_json(row["body"]) for row in rows]

    def chunks_for_versions(self, version_ids: Sequence[str]) -> list[Chunk]:
        rows = self._by_versions("chunks", "*", version_ids, "version_id, ordinal")
        return [self._chunk(row) for row in rows]

    @staticmethod
    def _chunk(row: sqlite3.Row) -> Chunk:
        return Chunk(
            chunk_id=row["chunk_id"],
            version_id=row["version_id"],
            ordinal=row["ordinal"],
            kind=row["kind"],
            start=row["start_offset"],
            end=row["end_offset"],
            text=row["text"],
            context=row["context"],
            vector=json.loads(row["vector"]),
        )

    def get_chunk(self, chunk_id: str) -> Optional[Chunk]:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM chunks WHERE chunk_id = ?", (chunk_id,)).fetchone()
        return self._chunk(row) if row else None

    def get_evidence(self, evidence_id: str) -> Optional[Evidence]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT body FROM evidence WHERE evidence_id = ?", (evidence_id,)
            ).fetchone()
        return Evidence.model_validate_json(row["body"]) if row else None

    # --- briefs, runs and counters -----------------------------------------------------------

    def save_brief(self, brief_id: str, body: str, created_at: datetime) -> None:
        with self._connect(write=True) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO briefs VALUES (?, ?, ?)", (brief_id, db_timestamp(created_at), body)
            )

    def get_brief(self, brief_id: str) -> Optional[str]:
        with self._connect() as connection:
            row = connection.execute("SELECT body FROM briefs WHERE brief_id = ?", (brief_id,)).fetchone()
        return row["body"] if row else None

    def save_run(self, run_id: str, started_at: datetime, status: str, body: str) -> None:
        with self._connect(write=True) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO ingestion_runs VALUES (?, ?, ?, ?)",
                (run_id, db_timestamp(started_at), status, body),
            )

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT body FROM ingestion_runs ORDER BY started_at DESC, run_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row["body"]) for row in rows]

    def increment(self, name: str, by: int = 1) -> None:
        with self._connect(write=True) as connection:
            connection.execute(
                "INSERT INTO counters VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = value + excluded.value",
                (name, by),
            )

    def counters(self) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute("SELECT name, value FROM counters ORDER BY name").fetchall()
        return {row["name"]: row["value"] for row in rows}

    def stats(self) -> dict[str, Any]:
        with self._connect() as connection:
            by_status = {
                row["status"]: row["n"]
                for row in connection.execute("SELECT status, COUNT(*) AS n FROM documents GROUP BY status")
            }
            facts = connection.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            chunks = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            newest = connection.execute("SELECT MAX(published_at) FROM documents").fetchone()[0]
            run = connection.execute(
                "SELECT run_id, started_at, status FROM ingestion_runs ORDER BY started_at DESC, run_id DESC LIMIT 1"
            ).fetchone()
        return {
            "documents": by_status,
            "facts": facts,
            "chunks": chunks,
            "newest_published_at": newest,
            "last_ingestion_run": dict(run) if run else None,
        }

"""Publish immutable Parquet snapshots and query the information visible at a given time."""

import hashlib
import json
import os
import tempfile
from dataclasses import astuple, fields
from pathlib import Path

import duckdb

from .domain import ContractVersion, Fault, Fixing, HistoricalOptionQuote
from .inputs import market

TABLES = (
    ("contracts", ContractVersion, {"strike", "lot", "tick"}),
    ("quotes", HistoricalOptionQuote, {"bid", "ask", "bid_lots", "ask_lots"}),
    ("fixings", Fixing, {"spot"}),
)


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class Store:
    def __init__(self, data, root):
        parsed = market(data)
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / digest(data)
        self.db = duckdb.connect(
            config={
                "threads": 1,
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
            }
        )
        try:
            if not self.path.exists():
                with tempfile.TemporaryDirectory(dir=root) as staging:
                    snapshot = Path(staging) / "snapshot"
                    snapshot.mkdir()
                    for (name, cls, numeric), records in zip(TABLES, parsed):
                        columns = ", ".join(
                            f'"{f.name}" ' + f"{'BIGINT' if f.name in numeric else 'VARCHAR'}"
                            for f in fields(cls)
                        )
                        self.db.execute(f"CREATE TEMP TABLE staging ({columns})")
                        if records:
                            marks = ", ".join("?" for f in fields(cls))
                            self.db.executemany(
                                f"INSERT INTO staging VALUES ({marks})",
                                [astuple(r) for r in records],
                            )
                        self.db.table("staging").write_parquet(str(snapshot / (name + ".parquet")))
                        self.db.execute("DROP TABLE staging")
                    (snapshot / "manifest.json").write_text(
                        json.dumps(
                            {k: v for k, v in data.items() if k not in {t[0] for t in TABLES}},
                            sort_keys=True,
                        )
                        + "\n"
                    )
                    try:
                        os.rename(snapshot, self.path)
                    except OSError:
                        if not self.path.is_dir():
                            raise
            for name, _, _ in TABLES:
                self.db.read_parquet(str(self.path / (name + ".parquet"))).create_view(name)
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def contract(self, contract_id, at):
        row = self.db.execute(
            """SELECT * FROM contracts WHERE contract_id=? AND effective_at<=? AND
            observed_at<=? AND ingested_at<=? AND expiry>? ORDER BY effective_at DESC,
            observed_at DESC, ingested_at DESC LIMIT 1""",
            [contract_id, at, at, at, at],
        ).fetchone()
        return ContractVersion(*row) if row else None

    def select(self, leg, expiry, at):
        if "contract_id" in leg:
            contract = self.contract(leg["contract_id"], at)
            return contract if contract and contract.expiry == expiry else None
        matches = self.db.execute(
            """SELECT * FROM contracts WHERE underlying=? AND expiry=? AND "right"=? AND strike=?
            AND effective_at<=? AND observed_at<=? AND ingested_at<=? AND expiry>?
            QUALIFY row_number() OVER (PARTITION BY contract_id ORDER BY effective_at DESC,
            observed_at DESC, ingested_at DESC)=1 LIMIT 2""",
            [leg["underlying"], expiry, leg["right"], leg["strike"], at, at, at, at],
        ).fetchall()
        if len(matches) > 1:
            raise Fault("INVALID_INPUT", "ambiguous series for strike selector")
        return ContractVersion(*matches[0]) if matches else None

    def quote(self, version_id, at):
        row = self.db.execute(
            """SELECT * FROM quotes WHERE version_id=? AND observed_at<=? AND ingested_at<=?
            ORDER BY observed_at DESC, ingested_at DESC LIMIT 1""",
            [version_id, at, at],
        ).fetchone()
        return HistoricalOptionQuote(*row) if row else None

    def fixing(self, contract, at):
        row = self.db.execute(
            """SELECT * FROM fixings WHERE underlying=? AND expiry=? AND ingested_at<=?
            ORDER BY observed_at DESC, ingested_at DESC LIMIT 1""",
            [contract.underlying, contract.expiry, at],
        ).fetchone()
        return Fixing(*row) if row else None

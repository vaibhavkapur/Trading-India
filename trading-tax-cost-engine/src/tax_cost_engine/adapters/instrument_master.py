"""Instrument Master adapter compatible with local fixtures and sibling instrument-master-service."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from tax_cost_engine.domain.errors import SourceUnavailableError
from tax_cost_engine.domain.models import Exchange, InstrumentRef, Segment


class InstrumentMasterAdapter:
    """Resolves synthetic instrument metadata without requiring a live instrument-master deployment."""

    def __init__(
        self,
        local_instruments: list[InstrumentRef],
        *,
        upstream_manifest_path: Path | None = None,
    ) -> None:
        self._by_id: dict[str, InstrumentRef] = {i.instrument_id: i for i in local_instruments}
        self._by_symbol_exch: dict[tuple[str, str], InstrumentRef] = {
            (i.symbol.upper(), i.exchange.value): i for i in local_instruments
        }
        self._upstream_manifest_path = upstream_manifest_path
        self._upstream_status = self._inspect_upstream_manifest(upstream_manifest_path)

    def _inspect_upstream_manifest(self, manifest_path: Path | None) -> dict[str, Any]:
        if manifest_path is None or not manifest_path.is_file():
            return {
                "upstream_available": False,
                "source": "local_fixture_contract",
                "reason": "Prerequisite instrument-master-service fixture manifest not found; using local versioned contract.",
            }
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            zerodha_entry = next(
                (s for s in manifest.get("sources", []) if s.get("broker") == "zerodha"),
                None,
            )
            upstream_rows = 0
            if zerodha_entry:
                csv_path = manifest_path.parent / zerodha_entry["file"]
                if csv_path.is_file():
                    with csv_path.open("r", encoding="utf-8", newline="") as handle:
                        reader = csv.DictReader(handle)
                        for row in reader:
                            upstream_rows += 1
                            exch_str = row.get("exchange", "NSE").upper()
                            sym = row.get("tradingsymbol", "").upper()
                            if (sym, exch_str) not in self._by_symbol_exch and exch_str in {
                                "NSE",
                                "BSE",
                            }:
                                inst_type = row.get("instrument_type", "EQ")
                                seg = (
                                    Segment.EQ_DELIVERY
                                    if inst_type == "EQ"
                                    else Segment.FNO_FUT
                                    if inst_type == "FUT"
                                    else Segment.FNO_OPT
                                )
                                ref = InstrumentRef(
                                    instrument_id=f"im1:{exch_str}:CASH:{inst_type}:sym-{sym}",
                                    symbol=sym,
                                    exchange=Exchange(exch_str),
                                    segment=seg,
                                    instrument_type=inst_type,
                                    tick_size=Decimal(row.get("tick_size", "0.05")),
                                    lot_size=int(row.get("lot_size", "1")),
                                    broker_tokens={"zerodha": row.get("instrument_token", "")},
                                )
                                self._by_id[ref.instrument_id] = ref
                                self._by_symbol_exch[(sym, exch_str)] = ref
            return {
                "upstream_available": True,
                "source": "instrument-master-service",
                "effective_date": manifest.get("effective_date"),
                "schema_version": manifest.get("schema_version"),
                "zerodha_rows_read": upstream_rows,
            }
        except (OSError, ValueError, KeyError) as exc:
            return {
                "upstream_available": False,
                "source": "local_fixture_contract",
                "reason": f"Failed to parse upstream manifest ({exc}); fell back to local fixture contract.",
            }

    @property
    def status(self) -> dict[str, Any]:
        return dict(self._upstream_status)

    def resolve_by_id(self, instrument_id: str) -> InstrumentRef:
        inst = self._by_id.get(instrument_id)
        if inst is None:
            raise SourceUnavailableError(
                f"Instrument '{instrument_id}' not found in instrument master fixture.",
                details={"instrument_id": instrument_id},
            )
        return inst

    def resolve_by_symbol(self, symbol: str, exchange: Exchange) -> InstrumentRef:
        inst = self._by_symbol_exch.get((symbol.upper(), exchange.value))
        if inst is None:
            raise SourceUnavailableError(
                f"Instrument '{symbol}' on {exchange.value} not found in instrument master fixture.",
                details={"symbol": symbol, "exchange": exchange.value},
            )
        return inst

    def list_instruments(self) -> list[InstrumentRef]:
        return sorted(self._by_id.values(), key=lambda i: i.instrument_id)

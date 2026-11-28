"""Offline deterministic fixture adapter with sibling-contract compatibility."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from portfolio_intel.adapters.protocols import ScenarioBundle
from portfolio_intel.domain.models import (
    SCHEMA_VERSIONS,
    AccountSnapshot,
    InstrumentRecord,
    InstrumentType,
    OptionRight,
    QuoteRecord,
    RiskSignal,
    Severity,
    TradingMode,
    Venue,
    ensure_utc,
)
from portfolio_intel.domain.normalization import normalize_account_snapshot
from portfolio_intel.errors import AdapterError, ErrorCode, ValidationError


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise AdapterError(
            ErrorCode.INVALID_INPUT,
            f"Fixture file not found: {path.name}",
            details={"path": str(path)},
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Malformed JSON in fixture '{path.name}': {exc}",
        ) from exc
    if not isinstance(data, dict):
        raise ValidationError(
            ErrorCode.INVALID_INPUT,
            f"Fixture '{path.name}' root must be a JSON object.",
        )
    return data


def _parse_iso_utc(raw: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw.replace("Z", "+00:00")))


def translate_cbpr_snapshot(payload: dict[str, Any], *, effective_date: date) -> dict[str, Any]:
    """Translate a `cbpr.broker_snapshot.v1` payload (from cross-broker-portfolio-risk)
    into `pia.account_snapshot.v1`."""
    if payload.get("schema_version") != "cbpr.broker_snapshot.v1":
        raise ValidationError(
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"Expected 'cbpr.broker_snapshot.v1', got {payload.get('schema_version')!r}.",
        )
    broker = payload["broker"]
    alias = payload["account_alias"]
    available = payload.get("status", "OK") == "OK"

    holdings = []
    for idx, row in enumerate(payload.get("holdings", []), start=1):
        inst_id = str(row["instrument_id"])
        parts = inst_id.split(":")
        venue = parts[0] if len(parts) >= 3 else "NSE"
        symbol = parts[2] if len(parts) >= 3 else inst_id
        holdings.append(
            {
                "holding_id": f"{broker}-{alias}-h{idx:03d}",
                "raw_instrument_id": inst_id,
                "symbol": symbol,
                "venue": venue,
                "isin": row.get("isin"),
                "free_quantity": str(row.get("free_quantity", 0)),
                "pledged_quantity": str(row.get("pledged_quantity", 0)),
                "average_cost_inr": row.get("average_cost_inr"),
            }
        )

    positions = []
    for idx, row in enumerate(payload.get("positions", []), start=1):
        inst_id = str(row["instrument_id"])
        parts = inst_id.split(":")
        inst_type = "FUTURE" if ":FUT:" in inst_id else "OPTION"
        symbol = parts[2] if len(parts) >= 3 else inst_id
        positions.append(
            {
                "position_id": f"{broker}-{alias}-p{idx:03d}",
                "raw_instrument_id": inst_id,
                "symbol": symbol,
                "venue": "NFO",
                "instrument_type": inst_type,
                "quantity": str(row["quantity"]),
                "quantity_unit": row.get("quantity_unit", "UNITS"),
                "lot_size": int(row.get("reported_lot_size", 1)),
                "average_price_inr": row.get("average_price_inr"),
            }
        )

    return {
        "schema_version": SCHEMA_VERSIONS["account_snapshot"],
        "snapshot_id": payload["snapshot_id"],
        "broker": broker,
        "account_alias": alias,
        "available": available,
        "status": payload.get("status", "OK"),
        "error_code": None if available else ErrorCode.BROKER_UNAVAILABLE.value,
        "source": payload.get("source", "adapter:cross-broker-portfolio-risk"),
        "effective_date": effective_date.isoformat(),
        "as_of": payload.get("as_of"),
        "observed_at": payload.get("ingested_at") or payload.get("as_of"),
        "execution_mode": "fixture",
        "holdings": holdings,
        "positions": positions,
        "cash": None,
    }


def translate_mcp_gateway_fixture(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Translate a `fixture/v1` payload (from multi-broker-mcp-gateway) into
    `pia.account_snapshot.v1` payloads."""
    if payload.get("schema_version") != "fixture/v1":
        raise ValidationError(
            ErrorCode.SCHEMA_VERSION_MISMATCH,
            f"Expected 'fixture/v1', got {payload.get('schema_version')!r}.",
        )
    now_str = str(payload["now"])
    eff_date = now_str[:10]
    converted: list[dict[str, Any]] = []

    for acct in payload.get("accounts", []):
        ref = str(acct["ref"])
        broker, _, alias = ref.partition(":")
        datasets = acct.get("datasets", {})

        holdings = []
        for idx, row in enumerate(datasets.get("holdings", []), start=1):
            raw_id = str(row["instrument"])
            parts = raw_id.split(":")
            venue = parts[1] if len(parts) >= 5 else "NSE"
            symbol = parts[4] if len(parts) >= 5 else raw_id
            holdings.append(
                {
                    "holding_id": f"{broker}-{alias}-mcp-h{idx:03d}",
                    "raw_instrument_id": raw_id,
                    "symbol": symbol,
                    "venue": venue,
                    "isin": row.get("isin"),
                    "free_quantity": str(row.get("quantity_shares", 0)),
                    "pledged_quantity": str(row.get("pledged_shares", 0)),
                    "average_cost_inr": row.get("average_price_inr"),
                }
            )

        funds = datasets.get("funds", [])
        cash_obj = None
        if funds:
            cash_obj = {
                "cash_id": f"{ref}:cash",
                "available_cash_inr": str(funds[0].get("available_cash_inr", "0")),
                "utilized_margin_inr": str(funds[0].get("utilized_margin_inr", "0")),
            }

        converted.append(
            {
                "schema_version": SCHEMA_VERSIONS["account_snapshot"],
                "snapshot_id": f"mcp-{broker}-{alias}-{eff_date}",
                "broker": broker,
                "account_alias": alias or "demo",
                "available": True,
                "status": "OK",
                "source": "adapter:multi-broker-mcp-gateway",
                "effective_date": eff_date,
                "as_of": acct.get("as_of"),
                "observed_at": acct.get("observed_at") or now_str,
                "execution_mode": "fixture",
                "holdings": holdings,
                "positions": [],
                "cash": cash_obj,
            }
        )
    return converted


class FixturePortfolioAdapter:
    """Loads synthetic offline scenarios from versioned JSON files under `fixtures/`."""

    def __init__(self, fixture_dir: Path) -> None:
        self._fixture_dir = fixture_dir

    def list_scenarios(self) -> tuple[str, ...]:
        scenarios_dir = self._fixture_dir / "scenarios"
        if not scenarios_dir.exists():
            return ()
        return tuple(
            sorted(
                p.name
                for p in scenarios_dir.iterdir()
                if p.is_dir() and (p / "manifest.json").exists()
            )
        )

    def load_instruments(self, rel_path: str) -> tuple[InstrumentRecord, ...]:
        data = _read_json(self._fixture_dir / rel_path)
        if data.get("schema_version") != SCHEMA_VERSIONS["instrument_master"]:
            raise ValidationError(
                ErrorCode.SCHEMA_VERSION_MISMATCH,
                f"Expected instrument master '{SCHEMA_VERSIONS['instrument_master']}', "
                f"got {data.get('schema_version')!r}.",
            )
        records: list[InstrumentRecord] = []
        for row in data.get("instruments", []):
            right_raw = row.get("right")
            expiry_raw = row.get("expiry")
            strike_raw = row.get("strike")
            records.append(
                InstrumentRecord(
                    instrument_id=row["instrument_id"],
                    exchange=Venue(row["exchange"]),
                    segment=row["segment"],
                    instrument_type=InstrumentType(row["instrument_type"]),
                    symbol=row["symbol"],
                    lot_size=int(row.get("lot_size", 1)),
                    isin=row.get("isin"),
                    sector=row.get("sector", "Unclassified"),
                    asset_class=row.get("asset_class", "Cash Equity"),
                    underlying_id=row.get("underlying_id"),
                    expiry=date.fromisoformat(expiry_raw) if expiry_raw else None,
                    strike=Decimal(str(strike_raw)) if strike_raw is not None else None,
                    right=OptionRight(right_raw) if right_raw else None,
                    tick_size=Decimal(str(row.get("tick_size", "0.05"))),
                    aliases=tuple(row.get("aliases", ())),
                )
            )
        return tuple(records)

    def load_quotes(self, rel_path: str) -> tuple[QuoteRecord, ...]:
        data = _read_json(self._fixture_dir / rel_path)
        if data.get("schema_version") != SCHEMA_VERSIONS["quote_bundle"]:
            raise ValidationError(
                ErrorCode.SCHEMA_VERSION_MISMATCH,
                f"Expected quote bundle '{SCHEMA_VERSIONS['quote_bundle']}', "
                f"got {data.get('schema_version')!r}.",
            )
        source = str(data.get("source", "fixture:quotes"))
        quotes: list[QuoteRecord] = []
        for row in data.get("quotes", []):
            quotes.append(
                QuoteRecord(
                    instrument_id=row["instrument_id"],
                    isin=row.get("isin"),
                    last_price_inr=(
                        Decimal(str(row["last_price_inr"]))
                        if row.get("last_price_inr") is not None
                        else None
                    ),
                    bid_inr=(
                        Decimal(str(row["bid_inr"])) if row.get("bid_inr") is not None else None
                    ),
                    ask_inr=(
                        Decimal(str(row["ask_inr"])) if row.get("ask_inr") is not None else None
                    ),
                    as_of=_parse_iso_utc(row["as_of"]) if row.get("as_of") else None,
                    observed_at=_parse_iso_utc(row["observed_at"]),
                    source=row.get("source", source),
                )
            )
        return tuple(quotes)

    def load_scenario(self, scenario: str) -> ScenarioBundle:
        manifest_path = self._fixture_dir / "scenarios" / scenario / "manifest.json"
        if not manifest_path.exists():
            available = self.list_scenarios()
            raise AdapterError(
                ErrorCode.INVALID_INPUT,
                f"Unknown scenario '{scenario}'. Available: {list(available)}.",
            )

        manifest = _read_json(manifest_path)
        reference_now = _parse_iso_utc(manifest["reference_now"])
        ingested_at = datetime.now(UTC)

        instruments = self.load_instruments(manifest["instruments_file"])
        quotes = self.load_quotes(manifest["quotes_file"])

        snapshots: list[AccountSnapshot] = []
        for snap_rel in manifest["snapshot_files"]:
            raw_snap = _read_json(self._fixture_dir / snap_rel)
            snapshots.append(
                normalize_account_snapshot(
                    raw_snap,
                    ingested_at=ingested_at,
                    expected_mode=TradingMode.FIXTURE,
                )
            )

        ext_signals: list[RiskSignal] = []
        risk_file = manifest.get("risk_signals_file")
        if risk_file:
            risk_data = _read_json(self._fixture_dir / risk_file)
            for row in risk_data.get("signals", []):
                ext_signals.append(
                    RiskSignal(
                        signal_id=row["signal_id"],
                        category=row["category"],
                        severity=Severity(row["severity"]),
                        message=row["message"],
                        metric_value=row.get("metric_value"),
                        threshold=row.get("threshold"),
                    )
                )

        return ScenarioBundle(
            scenario=scenario,
            reference_now=reference_now,
            snapshots=tuple(snapshots),
            instruments=instruments,
            quotes=quotes,
            external_risk_signals=tuple(ext_signals),
        )

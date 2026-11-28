"""Explicit broker capability matrix with fail-closed enforcement for live/write actions."""

from __future__ import annotations

from typing import Any

from tax_cost_engine.domain.errors import CapabilityMissingError, PermissionDeniedError
from tax_cost_engine.domain.models import ExecutionMode

BROKER_CAPABILITY_MATRIX: dict[str, dict[str, Any]] = {
    "zerodha": {
        "broker": "zerodha",
        "verified_on": "2026-11-28",
        "fixture_schedules_supported": ["EQ_DELIVERY", "EQ_INTRADAY", "FNO_FUT", "FNO_OPT"],
        "exchanges": ["NSE"],
        "live_api_verified": False,
        "contract_note_import_formats": ["synthetic_json_v1"],
        "write_actions_allowed": False,
        "notes": "Offline fixture mode only; Kite Connect live tradebook/tax P&L APIs not called.",
    },
    "groww": {
        "broker": "groww",
        "verified_on": "2026-11-28",
        "fixture_schedules_supported": ["EQ_DELIVERY"],
        "exchanges": ["BSE"],
        "live_api_verified": False,
        "contract_note_import_formats": ["synthetic_json_v1"],
        "write_actions_allowed": False,
        "notes": "Offline fixture mode only; Groww write/order MCP tools explicitly denied.",
    },
    "upstox": {
        "broker": "upstox",
        "verified_on": "2026-11-28",
        "fixture_schedules_supported": [],
        "exchanges": [],
        "live_api_verified": False,
        "contract_note_import_formats": ["synthetic_json_v1"],
        "write_actions_allowed": False,
        "notes": "Source register tracked; schedules unpopulated in fixture MVP to exercise explicit SCHEDULE_NOT_FOUND.",
    },
    "dhan": {
        "broker": "dhan",
        "verified_on": "2026-11-28",
        "fixture_schedules_supported": ["FNO_OPT (incomplete rate sentinel)"],
        "exchanges": ["BSE"],
        "live_api_verified": False,
        "contract_note_import_formats": ["synthetic_json_v1"],
        "write_actions_allowed": False,
        "notes": "Deliberately carries missing exchange_txn_rate on BSE F&O to verify fail-closed authoritative blocking; Dhan write tools denied.",
    },
}


class BrokerCapabilityGuard:
    """Boundary guard enforcing read-only, fixture-only, fail-closed broker interactions."""

    def list_capabilities(self, broker: str | None = None) -> dict[str, Any]:
        if broker is not None:
            key = broker.lower().strip()
            if key not in BROKER_CAPABILITY_MATRIX:
                raise CapabilityMissingError(
                    f"Unknown broker '{broker}' in capability matrix.",
                    details={"broker": broker, "known_brokers": sorted(BROKER_CAPABILITY_MATRIX)},
                )
            return {
                "schema_version": "1.0.0",
                "execution_mode": ExecutionMode.FIXTURE.value,
                "broker": BROKER_CAPABILITY_MATRIX[key],
            }
        return {
            "schema_version": "1.0.0",
            "execution_mode": ExecutionMode.FIXTURE.value,
            "brokers": [BROKER_CAPABILITY_MATRIX[k] for k in sorted(BROKER_CAPABILITY_MATRIX)],
        }

    def fetch_live_tradebook(self, broker: str, mode: ExecutionMode) -> None:
        """Always fails closed in the offline MVP."""
        raise CapabilityMissingError(
            (
                f"Live/sandbox tradebook fetch for broker '{broker}' is unsupported in mode '{mode.value}'. "
                "Supply synthetic or redacted fixture files instead."
            ),
            details={"broker": broker, "mode": mode.value, "live_api_verified": False},
        )

    def execute_broker_write(self, broker: str, action: str) -> None:
        """Unconditionally denies any broker order/fund/write action at the boundary."""
        raise PermissionDeniedError(
            f"Write action '{action}' on broker '{broker}' is unconditionally prohibited by this read-only tax & cost engine.",
            details={"broker": broker, "action": action},
        )

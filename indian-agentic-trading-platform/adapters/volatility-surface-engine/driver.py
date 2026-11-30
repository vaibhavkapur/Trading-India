"""Runs inside .build/volatility-surface-engine/venv. One JSON payload on stdin; the last stdout line is one JSON document."""
import json
import sys

from pydantic import ValidationError

import india_vol_surface.domain.contracts as contracts
from india_vol_surface.config import EngineSettings, ExecutionMode
from india_vol_surface.errors import SurfaceEngineError
from india_vol_surface.services.engine import SurfaceEngineService


def main():
    p = json.load(sys.stdin)
    try:
        settings = EngineSettings(trading_mode=ExecutionMode.FIXTURE, log_level="CRITICAL", **p.get("settings", {}))
        service = SurfaceEngineService(settings)
        if p["action"] == "health":
            out = service.health()
        else:
            try:
                snapshot = contracts.ChainSnapshot.model_validate(p["snapshot"])
            except ValidationError as exc:
                print("\n" + json.dumps({"ok": False, "error": {"error_code": "INVALID_INPUT", "http_status": 422, "details": {},
                                                               "message": "; ".join("%s: %s" % (".".join(map(str, e["loc"])), e["msg"]) for e in exc.errors()[:3])}}))
                return
            result = service.build_from_snapshot(
                snapshot, preferred_model=contracts.SmileModel(p["model"]), reject_on_arbitrage=p["reject_on_arbitrage"],
                enforce_freshness=p["enforce_freshness"], require_tick_alignment=False, correlation_id=p["correlation_id"])
            out = json.loads(result.model_dump_json())
        print("\n" + json.dumps({"ok": True, "native": out, "schema_version": contracts.SCHEMA_VERSION,
                                 "settings": {"max_quote_age_seconds": settings.max_quote_age_seconds, "min_slice_quotes": settings.min_slice_quotes,
                                              "sparse_slice_threshold": settings.sparse_slice_threshold,
                                              "bootstrap_samples": settings.bootstrap_samples, "random_seed": settings.random_seed}}))
    except SurfaceEngineError as exc:
        print("\n" + json.dumps({"ok": False, "error": {"error_code": exc.code.value, "message": exc.message, "http_status": exc.http_status,
                                                       "details": json.loads(json.dumps(exc.details, default=str))}}))


main()

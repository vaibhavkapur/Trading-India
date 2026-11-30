"""Driver run by the component's isolated environment (never imported by the adapter itself).

stdin: {"op": "run", "scenarios": ["pre-trade", "post-trade"]} | {"op": "health"}
env:   CBPR_FIXTURE_ROOT, CBPR_CONFIG_PATH, CBPR_STRESS_LIBRARY_PATH, TRADING_MODE (read by the component)
stdout: one JSON object {"ok": true, ...} or {"ok": false, "error": {"code", "message", "details"}}.
Uses the component's own entry points: load_settings -> build_engine -> provider.load -> engine.run.
"""
import contextlib
import io
import json
import sys

from cross_broker_risk import __version__ as engine_version
from cross_broker_risk.errors import RiskEngineError
from cross_broker_risk.services.cli import build_engine
from cross_broker_risk.services.config import load_risk_config, load_settings
from cross_broker_risk.services.observability import configure_logging


def handle(req: dict) -> None:
    try:
        settings = load_settings()
        configure_logging("ERROR")
        engine, provider = build_engine(settings)
        if req["op"] == "health":
            cfg = load_risk_config(settings.config_path)
            out = {"mode": settings.mode.value, "engine_version": engine_version, "config_id": cfg.config.config_id, "config_sha256": cfg.sha256,
                   "limits": {k: (None if v is None else str(v)) for k, v in cfg.config.limits.model_dump().items()},
                   "quote_stale_after_seconds": cfg.config.valuation.quote_stale_after_seconds,
                   "snapshot_stale_after_seconds": cfg.config.valuation.snapshot_stale_after_seconds,
                   "stress_scenarios": [s.scenario_id for s in engine.scenarios], "write_capabilities": []}
        elif req["op"] == "run":
            out = {"reports": {sid: engine.run(provider.load(sid), correlation_id="flagship-" + sid) for sid in req["scenarios"]}}
        else:
            raise ValueError("unknown driver op %r" % req["op"])
        print(json.dumps({"ok": True, "result": out}, ensure_ascii=False))
    except RiskEngineError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code.value, "message": exc.message, "details": exc.details}}, default=str))


def main() -> int:
    if "--serve" not in sys.argv:
        handle(json.loads(sys.stdin.read()))
        return 0
    # Kept alive by a serve-mode adapter worker: one {"env", "request"} per line, one answer line each. The request's
    # environment is applied first, so the component reads the same settings a fresh process would.
    import os
    wire = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        os.environ.update(msg.get("env") or {})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                handle(msg["request"])
            except Exception as exc:  # the one-shot driver would have exited non-zero
                print(json.dumps({"ok": False, "error": {"code": "DRIVER_CRASH", "error_code": "DRIVER_CRASH", "message": "%s: %s" % (type(exc).__name__, exc)}}))
        answer = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        wire.write((answer[-1] if answer else "") + "\n")
        wire.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

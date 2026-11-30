"""Driver run by the component's isolated Python 3.12 environment (never by the system python).

stdin: {"op": "calculate", "trade": {...TradeExecution...}} | {"op": "health"}
stdout: one JSON object {"ok": true, "result": ...} or {"ok": false, "error": {...}}.
The service is constructed with persist=False, so nothing is written to TTCE_DB_PATH.
"""
import contextlib
import io
import json
import sys

from pydantic import ValidationError

from tax_cost_engine import SCHEMA_VERSION
from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.domain.errors import EngineError
from tax_cost_engine.domain.models import TradeExecution
from tax_cost_engine.services.engine import TaxCostEngineService


def handle(req: dict) -> None:
    try:
        svc = TaxCostEngineService(EngineConfig.from_env(), persist=False)
        base = {"schema_version": SCHEMA_VERSION, "fee_schedules_sha256": svc.schedules_sha256, "storage_enabled": svc.store is not None}
        if req["op"] == "health":
            out = dict(base, health=svc.health(), schedule_ids=sorted(s.schedule_id for s in svc.schedules))
        elif req["op"] == "calculate":
            trade = TradeExecution.model_validate(req["trade"])
            breakdown = svc.calculate_charges([trade], strict=True, persist_results=False)[0]
            out = dict(base, breakdown=breakdown.model_dump(mode="json"))
        else:
            raise ValueError("unknown driver op %r" % req["op"])
        print(json.dumps({"ok": True, "result": out}))
    except EngineError as exc:
        print(json.dumps({"ok": False, "error": dict(exc.to_dict(), http_status=exc.http_status, kind="engine")}, default=str))
    except ValidationError as exc:
        errs = [{"loc": [str(x) for x in e["loc"]], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        print(json.dumps({"ok": False, "error": {"error_code": "VALIDATION", "message": "; ".join(e["msg"] for e in errs), "details": errs,
                                                 "http_status": 422, "kind": "validation"}}))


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

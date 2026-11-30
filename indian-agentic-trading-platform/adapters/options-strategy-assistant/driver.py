"""Runs inside .build/options-strategy-assistant/venv (Python 3.12). One JSON payload on stdin, one JSON line on stdout.

Calls the component's own library functions; nothing here re-implements them.
"""
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from strategy_assistant.api import STATUS  # the component's own code -> HTTP status table
from strategy_assistant.contracts import Code, Problem, ScenarioRequest
from strategy_assistant.fixtures import freshness, load_snapshot
from strategy_assistant.language import parse
from strategy_assistant.service import analyze


def main():
    p = json.load(sys.stdin)
    try:
        if p["action"] == "parse":
            out = parse(p["text"]).model_dump(mode="json")
        else:
            snapshot = load_snapshot(Path(p["snapshot"]))
            if p["action"] == "health":
                out = {"status": "ok", "mode": snapshot.mode, "snapshot_id": snapshot.snapshot_id,
                       "replay_age_seconds": freshness(snapshot, snapshot.replay_at),
                       "listed_contracts": len(snapshot.contracts),
                       "premiums_available": sum(c.premium_paise is not None for c in snapshot.contracts),
                       "volatilities_available": sum(c.iv_bps is not None for c in snapshot.contracts),
                       "costs_available": snapshot.fee_paise_per_lot is not None,
                       "short_margin_available": snapshot.short_margin_bps is not None}
            else:
                try:
                    request = ScenarioRequest.model_validate(p["request"])
                except ValidationError as exc:
                    # api.py maps RequestValidationError to Code.INVALID with this message
                    raise Problem(Code.INVALID, "Request does not match scenario schema 1.0. (%s)"
                                  % "; ".join("%s: %s" % (".".join(map(str, e["loc"])), e["msg"]) for e in exc.errors()[:3]))
                out = json.loads(analyze(request, snapshot).model_dump_json())
        print(json.dumps({"ok": True, "native": out}))
    except Problem as exc:
        print(json.dumps({"ok": False, "error": {"schema_version": "1.0", "code": exc.code.value, "message": str(exc),
                                                 "http_status": STATUS.get(exc.code, 422)}}))


main()

"""Runs inside .build/fo-margin-optimization/venv (Python 3.12). One JSON payload on stdin, one JSON line on stdout."""
import json
import logging
import sys
from pathlib import Path

import fo_margin.service as service
from fo_margin.domain import Error

# fo_margin/api.py maps domain errors to these HTTP statuses (everything else is 422)
HTTP_STATUS = {"PERMISSION_DENIED": 403, "STALE_INPUT": 409, "SOURCE_UNAVAILABLE": 503}


def main():
    logging.disable(logging.CRITICAL)
    p = json.load(sys.stdin)
    replay = service.REPLAY_TIME.isoformat()
    try:
        engine = service.Engine({"TRADING_MODE": p["mode"]}, fixture_dir=Path(p["fixture_dir"]))
        if p["action"] == "health":
            market = service.load_record(service.Market, engine.market_path)
            market.check_fresh(service.REPLAY_TIME)
            out = dict(engine.health(), market_snapshot_id=market.snapshot_id, contracts=len(market.contracts))
        else:
            out = engine.evaluate(p["request"])
        print(json.dumps({"ok": True, "native": out, "replay_time": replay, "model": service.MODEL, "book": service.BOOK}))
    except Error as exc:
        print(json.dumps({"ok": False, "replay_time": replay,
                          "error": {"error_code": exc.code, "message": str(exc), "http_status": HTTP_STATUS.get(exc.code, 422)}}))


main()

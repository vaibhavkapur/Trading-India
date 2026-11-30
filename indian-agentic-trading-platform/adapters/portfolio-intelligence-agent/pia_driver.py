"""Driver executed inside the component's Python 3.12 environment (never by the system interpreter).

usage: python pia_driver.py analyze <scenario> | health
Environment: PIA_FIXTURE_DIR (absolute), TRADING_MODE=fixture. Prints exactly one JSON document:
the native PortfolioReport / health document, or {"error": {...}} carrying the component's own error code.
"""
import json
import sys


def main() -> int:
    from pathlib import Path

    import pydantic
    from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
    from portfolio_intel.config import Settings
    from portfolio_intel.errors import PortfolioIntelError
    from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService

    try:
        settings = Settings.from_env(base_dir=Path.cwd())
        svc = PortfolioIntelligenceService(settings=settings, adapter=FixturePortfolioAdapter(settings.fixture_dir))
        if sys.argv[1] == "analyze":
            out = svc.generate_report(scenario=sys.argv[2], correlation_id="iatp-" + sys.argv[2]).model_dump(mode="json")
        elif sys.argv[1] == "health":
            out = svc.health_status()
        else:
            out = {"error": {"code": "UNSUPPORTED_CAPABILITY", "message": "driver command %r" % sys.argv[1], "details": {}}}
    except PortfolioIntelError as exc:
        out = {"error": dict(exc.to_dict(), exception=type(exc).__name__)}
    except pydantic.ValidationError as exc:
        out = {"error": {"code": "INVALID_INPUT", "message": "native model validation failed", "exception": "pydantic.ValidationError",
                         "details": {"errors": [{"loc": [str(p) for p in e["loc"]], "type": e["type"], "msg": e["msg"]} for e in exc.errors()[:10]]}}}
    sys.stdout.write(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

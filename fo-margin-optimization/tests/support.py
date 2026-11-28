import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fo_margin.domain import IST, MarginRequest, Market
from fo_margin.service import ROOT


def example(name="request"):
    return json.loads((ROOT / "examples" / f"{name}.json").read_text())


def market():
    return Market.model_validate_json((ROOT / "fixtures/market.v1.json").read_bytes())


def live_inputs():
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    contract = dict(
        market().contracts[0].model_dump(),
        expiry=today + timedelta(days=7),
        kite_symbol="NIFTYDEMO25000CE",
    )
    mapped = Market.model_validate(
        dict(
            market().model_dump(),
            mode="live_read_only",
            contracts=[contract],
            ingested_at=now,
            observed_at=now,
            effective_date=today,
        )
    )
    env = {
        "TRADING_MODE": "live_read_only",
        "KITE_PREVIEW_AUTHORIZED": "yes",
        "KITE_API_KEY": "demo",  # pragma: allowlist secret
        "KITE_ACCESS_TOKEN": "demo",  # pragma: allowlist secret
    }
    return env, mapped, MarginRequest.model_validate(example())


def copy_fixtures(target):
    for path in (ROOT / "fixtures").glob("*.json"):
        (Path(target) / path.name).write_bytes(path.read_bytes())

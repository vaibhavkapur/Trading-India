import os
from datetime import UTC, datetime

from .domain import Code, ConsentGrant, Fault, View
from .fixtures import fixture_clock, load_fixture
from .kite import KiteFunds
from .service import Gateway


def configure(env=None, **options):
    env = os.environ if env is None else env
    mode = env.get("TRADING_MODE", "fixture")
    if mode == "fixture":
        bundle, providers = load_fixture()
        return Gateway(
            providers, bundle.grants, "demo-reader", mode, fixture_clock(bundle), **options
        )
    if mode != "live_read_only" or env.get("GATEWAY_KITE_FUNDS_CONSENT") != "granted":
        raise Fault(Code.DENIED)
    now = datetime.now(UTC)
    try:
        expiry = datetime.fromisoformat(env["GATEWAY_CONSENT_EXPIRES_AT"])
        if expiry.tzinfo is None or expiry <= now:
            raise Fault(Code.DENIED)
        provider = KiteFunds(env["KITE_API_KEY"], env["KITE_ACCESS_TOKEN"])
        grant = ConsentGrant(
            schema_version="consent/v1",
            id="grant-local-kite",
            principal="local-owner",
            account=provider.account,
            views=[View.FUNDS],
            starts_at=now,
            expires_at=expiry,
            revoked=False,
        )
    except (ValueError, KeyError):
        raise Fault(Code.INVALID) from None
    return Gateway(
        {provider.account: provider},
        [grant],
        grant.principal,
        mode,
        lambda: datetime.now(UTC),
        **options,
    )

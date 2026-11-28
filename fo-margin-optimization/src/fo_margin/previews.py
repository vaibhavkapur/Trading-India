"""Adapters for an exact ordered fixture basket and a restricted Kite preview."""

import http.client
import json
import re
import threading
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .domain import Error, Id, Leg, Paise, Record, Snapshot


class Components(Record):
    stress_loss_paise: Paise
    short_addon_paise: Paise
    long_premium_paise: Paise


class Basket(Record):
    legs: Annotated[list[Leg], Field(min_length=1, max_length=8)]
    initial_paise: Paise
    required_paise: Paise
    components: Components | None = None

    @model_validator(mode="after")
    def reconcile(self):
        if self.components and sum(self.components.model_dump().values()) != self.required_paise:
            raise ValueError("reported components do not reconcile")
        return self


class PreviewBook(Snapshot):
    mode: Literal["fixture"]
    account_mode: Literal["flat"]
    market_snapshot_id: Id
    available_paise: Paise | None
    baskets: list[Basket]

    @model_validator(mode="after")
    def unique(self):
        keys = [tuple((x.instrument_id, x.side, x.quantity) for x in b.legs) for b in self.baskets]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate ordered basket")
        return self

    def preview(self, legs, market, now):
        self.check_fresh(now)
        if self.market_snapshot_id != market.snapshot_id:
            raise Error("STALE_INPUT", "preview refers to another market snapshot")
        for basket in self.baskets:
            if basket.legs == legs:
                return dict(
                    required_paise=basket.required_paise,
                    incremental_paise=basket.required_paise,
                    initial_paise=basket.initial_paise,
                    available_paise=self.available_paise,
                    evidence={
                        "ordered_fixture": self.snapshot_id,
                        "source": self.source,
                        "components": basket.components.model_dump() if basket.components else None,
                    },
                )
        raise Error("SOURCE_UNAVAILABLE", "no observation for this ordered basket")


KITE_HOST = "api.kite.trade"
BASKET_PATH = "/margins/basket?consider_positions=false"


def _paise(value):
    if type(value) not in (int, Decimal) or value < 0 or value > 10**14:
        raise ValueError("invalid total")
    return int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class KitePreview:
    """One allowed method, authority and path. http.client does not follow redirects."""

    def __init__(self, env):
        if (
            env.get("TRADING_MODE") != "live_read_only"
            or env.get("KITE_PREVIEW_AUTHORIZED") != "yes"
        ):
            raise Error("PERMISSION_DENIED", "explicit preview entitlement and consent required")
        key, token = (env.get(k, "") for k in ("KITE_API_KEY", "KITE_ACCESS_TOKEN"))
        if not all(re.fullmatch(r"[A-Za-z0-9_-]{4,256}", v) for v in (key, token)):
            raise Error("PERMISSION_DENIED", "preview credentials missing or malformed")
        self._auth = f"token {key}:{token}"
        self._lock = threading.Lock()
        self._next = 0.0

    def preview(self, request, market):
        now = datetime.now(timezone.utc)
        if market.mode != "live_read_only":
            raise Error("PERMISSION_DENIED", "a current, authorized instrument mapping is required")
        contracts = market.validate_request(request, now)
        payload = []
        for leg in request.legs:
            symbol = contracts[leg.instrument_id].kite_symbol
            if not symbol:
                raise Error("UNSUPPORTED_CAPABILITY", "missing verified broker symbol")
            payload.append(
                dict(
                    exchange="NFO",
                    tradingsymbol=symbol,
                    variety="regular",
                    product="NRML",
                    order_type="MARKET",
                    transaction_type=leg.side,
                    quantity=leg.quantity,
                )
            )
        for attempt in range(2):
            try:
                data = self._post(payload)
                if data["status"] != "success":
                    raise ValueError("unsuccessful preview")
                initial = _paise(data["data"]["initial"]["total"])
                final = _paise(data["data"]["final"]["total"])
                return dict(
                    required_paise=final,
                    incremental_paise=final,
                    initial_paise=initial,
                    evidence={"endpoint": BASKET_PATH, "timestamp_basis": "local response receipt"},
                )
            except (OSError, http.client.HTTPException):
                if attempt:
                    raise Error("SOURCE_UNAVAILABLE", "preview connection failed") from None
                time.sleep(1)
                market.check_fresh(datetime.now(timezone.utc))
            except (KeyError, TypeError, ValueError, InvalidOperation, RecursionError):
                raise Error("SOURCE_UNAVAILABLE", "invalid preview response") from None

    def _post(self, payload):
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                raise Error("RATE_LIMITED", "one preview per second per service instance")
            self._next = now + 1
        conn = http.client.HTTPSConnection(KITE_HOST, timeout=3)
        try:
            conn.request(
                "POST",
                BASKET_PATH,
                body=json.dumps(payload),
                headers={
                    "Authorization": self._auth,
                    "X-Kite-Version": "3",
                    "Content-Type": "application/json",
                },
            )
            res = conn.getresponse()
            if res.status in (401, 403):
                raise Error("PERMISSION_DENIED", "broker denied preview access")
            if res.status == 429:
                raise Error("RATE_LIMITED", "broker rate limit")
            if res.status != 200:
                raise Error("SOURCE_UNAVAILABLE", "broker did not return a preview")
            body = res.read(65537)
            if len(body) > 65536:
                raise ValueError("oversized response")
            return json.loads(body, parse_float=Decimal)
        finally:
            conn.close()

"""One credential-bound, fixed-origin Kite equity margin read."""

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic

import httpx
from pydantic import SecretStr, ValidationError

from .domain import Code, Fault, Funds, Snapshot, View


class KiteFunds:
    source = "kite.connect.v3"
    account = "zerodha:local"
    url = "https://api.kite.trade/user/margins/equity"

    def __init__(self, key: str, token: str, *, transport=None):
        if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,256}", s) for s in (key, token)):
            raise Fault(Code.INVALID)
        self.authorization = SecretStr(f"token {key}:{token}")
        self.transport = transport
        self.lock = asyncio.Lock()
        self.next_read = 0.0
        self.invalid_session = False

    async def read(self, account: str, view: View) -> Snapshot:
        if account != self.account:
            raise Fault(Code.DENIED)
        if view != View.FUNDS:
            raise Fault(Code.UNSUPPORTED)
        async with self.lock:
            if self.invalid_session:
                raise Fault(Code.DENIED)
            if monotonic() < self.next_read:
                raise Fault(Code.RATE)
            async with httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=2, transport=self.transport
            ) as client:
                for attempt in range(2):
                    self.next_read = monotonic() + 1
                    try:
                        return await self._fetch(client)
                    except (httpx.TimeoutException, httpx.NetworkError) as exc:
                        if attempt:
                            raise Fault(
                                Code.TIMEOUT
                                if isinstance(exc, httpx.TimeoutException)
                                else Code.UNAVAILABLE
                            ) from None
                        await asyncio.sleep(1)
                    except httpx.HTTPError:
                        raise Fault(Code.UNAVAILABLE) from None
        raise Fault(Code.UNAVAILABLE)

    async def _fetch(self, client: httpx.AsyncClient) -> Snapshot:
        headers = {"Authorization": self.authorization.get_secret_value(), "X-Kite-Version": "3"}
        async with client.stream("GET", self.url, headers=headers) as response:
            if response.status_code in (401, 403):
                self.invalid_session = True
                raise Fault(Code.DENIED)
            if response.status_code == 429:
                # Require a fresh operator session if the broker's cooldown is unknown.
                delay = response.headers.get("retry-after", "")
                self.next_read = (
                    monotonic() + max(1, int(delay))
                    if re.fullmatch(r"[0-9]{1,9}", delay)
                    else float("inf")
                )
                raise Fault(Code.RATE)
            if response.status_code != 200:
                raise Fault(Code.UNAVAILABLE)
            body = bytearray()
            async for chunk in response.aiter_bytes(16384):
                if len(body) + len(chunk) > 65536:
                    raise Fault(Code.BAD_SOURCE)
                body.extend(chunk)
        try:
            payload = json.loads(body, parse_float=Decimal)
            if payload["status"] != "success" or payload["data"]["enabled"] is not True:
                raise Fault(Code.DENIED)
            cash = payload["data"]["available"].get("cash")
            if cash is not None and (type(cash) not in (int, Decimal) or len(str(cash)) > 64):
                raise ValueError("invalid amount")
            if isinstance(cash, Decimal) and abs(cash.as_tuple().exponent) > 18:
                raise ValueError("invalid precision")
            row = Funds(
                available_cash_inr=format(cash, "f")
                if isinstance(cash, Decimal)
                else str(cash)
                if cash is not None
                else None
            )
            return Snapshot(
                schema_version="snapshot/v1",
                account=self.account,
                view=View.FUNDS,
                as_of=None,
                observed_at=datetime.now(UTC),
                rows=[row],
            )
        except (KeyError, TypeError, ValueError, AttributeError, ValidationError, RecursionError):
            raise Fault(Code.BAD_SOURCE) from None

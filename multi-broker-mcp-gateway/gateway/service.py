import asyncio
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime
from time import perf_counter
from typing import Protocol
from uuid import uuid4

from pydantic import ValidationError

from .domain import (
    TOOLS,
    BrokerResult,
    Code,
    ConsentGrant,
    Fault,
    Mode,
    PortfolioQuery,
    Response,
    Snapshot,
    View,
)


class Provider(Protocol):
    source: str

    async def read(self, account: str, view: View) -> Snapshot: ...


def trace(event: dict):
    print(json.dumps(event, separators=(",", ":")), file=sys.stderr, flush=True)


class Gateway:
    def __init__(
        self,
        providers: Mapping[str, Provider],
        grants: list[ConsentGrant],
        principal: str,
        mode: Mode,
        now: Callable[[], datetime],
        *,
        deadline=4.0,
        emit=trace,
    ):
        self.providers = dict(providers)
        self.grants = tuple(grants)
        self.principal = principal
        self.mode = mode
        self.now = now
        self.deadline = deadline
        self.emit = emit
        self.active = 0
        self.counts = Counter()

    def grant_expiry(self, account, view):
        now = self.now()
        return max(
            (
                g.expires_at
                for g in self.grants
                if g.account == account and g.permits(self.principal, view, now)
            ),
            default=None,
        )

    def allowed(self, account, view):
        return self.grant_expiry(account, view) is not None

    async def query(self, name: str, arguments: dict) -> Response:
        correlation = uuid4().hex
        start = perf_counter()
        outcome = "cancelled"
        coverage = 0
        attempted = 0
        oldest_age = None
        admitted = False
        errors = Counter()
        try:
            if name not in TOOLS:
                raise Fault(Code.UNSUPPORTED)
            try:
                query = PortfolioQuery.model_validate(arguments)
            except ValidationError:
                raise Fault(Code.INVALID) from None
            view = TOOLS[name].view
            if not all(self.allowed(account, view) for account in query.accounts):
                raise Fault(Code.DENIED)
            if self.active >= 16:
                raise Fault(Code.RATE)
            self.active += 1
            admitted = True
            attempted = len(query.accounts)
            results = await asyncio.gather(
                *(self._read(ref, view, query.max_age_seconds) for ref in query.accounts)
            )
            # Recheck before disclosure, including grants that expired during a slow read.
            if not all(self.allowed(account, view) for account in query.accounts):
                raise Fault(Code.DENIED)
            errors.update(r.error.value for r in results if r.error)
            coverage = sum(not r.partial for r in results)
            oldest_age = max(
                ((r.ingested_at - r.as_of).total_seconds() for r in results if r.as_of),
                default=None,
            )
            outcome = "partial" if errors else "ok"
            return Response(correlation_id=correlation, partial=bool(errors), results=results)
        except Fault as exc:
            outcome = exc.code.value
            raise
        finally:
            if admitted:
                self.active -= 1
            self.counts[outcome] += 1
            self.emit(
                {
                    "event": "query",
                    "correlation_id": correlation,
                    "outcome": outcome,
                    "request_counts": dict(self.counts),
                    "source_errors": dict(errors),
                    "sources_requested": attempted,
                    "sources_complete": coverage,
                    "oldest_age_seconds": oldest_age,
                    "duration_ms": round((perf_counter() - start) * 1000, 3),
                }
            )

    async def _read(self, account, view, max_age):
        provider = self.providers.get(account)
        source = provider.source if provider else "unconfigured"
        snapshot = None
        code = None
        try:
            if provider is None:
                raise Fault(Code.UNAVAILABLE)
            expiry = self.grant_expiry(account, view)
            if expiry is None:
                raise Fault(Code.DENIED)
            budget = min(self.deadline, (expiry - self.now()).total_seconds())
            async with asyncio.timeout(budget):
                raw = await provider.read(account, view)
            snapshot = Snapshot.model_validate(raw)
            if (
                snapshot.account != account
                or snapshot.view != view
                or snapshot.observed_at > self.now()
            ):
                snapshot = None
                raise Fault(Code.BAD_SOURCE)
            if max_age is not None and (
                snapshot.as_of is None or (self.now() - snapshot.as_of).total_seconds() > max_age
            ):
                raise Fault(Code.STALE)
        except TimeoutError:
            code = Code.TIMEOUT
        except Fault as exc:
            code = exc.code
        except (ValidationError, ValueError, TypeError):
            code = Code.BAD_SOURCE
        except Exception:
            # Providers can include credentials or identifiers in exception messages.
            code = Code.UNAVAILABLE
        return BrokerResult(
            source=source,
            scope=account,
            view=view,
            mode=self.mode,
            as_of=snapshot.as_of if snapshot else None,
            observed_at=snapshot.observed_at if snapshot else None,
            ingested_at=self.now(),
            partial=code is not None,
            error=code,
            rows=snapshot.rows if snapshot and code is None else [],
        )

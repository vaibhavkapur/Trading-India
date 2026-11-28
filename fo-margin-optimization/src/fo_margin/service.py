import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from .domain import IST, Error, MarginQuote, MarginRequest, Market, stable_id
from .model import modeled, rank
from .previews import KitePreview, PreviewBook

ROOT = Path(__file__).resolve().parents[2]
REPLAY_TIME = datetime(2026, 11, 23, 4, 30, 2, tzinfo=timezone.utc)
MODEL = "synthetic-stress-v1"
BOOK = "synthetic-basket-preview"
ORDERING = "Submitted leg order retained. Provider initial and final totals only. Intermediate peak unknown."
LIMITS = [
    "Synthetic expiry-payoff grid with five spot shocks and a fixed short add-on. No exchange certification.",
    "Finite shocks omit tail moves, volatility, time value, fees and intraday repricing.",
    "Cross-expiry relief excluded. Existing holdings and expiry-day contracts unsupported.",
    "Ranked alternatives use model evidence only. Each adds at most one further-strike hedge.",
]


def load_record(cls, path):
    try:
        return cls.model_validate_json(Path(path).read_bytes())
    except OSError:
        raise Error("SOURCE_UNAVAILABLE", "source file unavailable") from None
    except ValidationError:
        raise Error("INVALID_INPUT", "source does not satisfy the version 1 schema") from None


def quote(request_id, source, mode, snapshot=None, *, values=None, code=None, received=None):
    as_of = snapshot.observed_at if snapshot else None
    ingested = snapshot.ingested_at if snapshot else received
    effective = (
        snapshot.effective_date
        if snapshot
        else (received.astimezone(IST).date() if received else None)
    )
    fields = dict(
        schema_version="1.0",
        source=source,
        mode=mode,
        as_of=as_of,
        ingested_at=ingested,
        effective_date=effective,
        status="unavailable" if code else "ok",
        error_code=code,
        ordering=ORDERING,
    )
    fields.update(values or {})
    identity = [
        request_id,
        source,
        snapshot.snapshot_id if snapshot else None,
        str(ingested),
        code,
        values,
    ]
    return MarginQuote(quote_id=stable_id("quote", identity), **fields).model_dump(mode="json")


class Engine:
    def __init__(self, env=None, fixture_dir=ROOT / "fixtures"):
        env = {} if env is None else env
        self.mode = env.get("TRADING_MODE", "fixture")
        self.fixture_dir = Path(fixture_dir)
        self.kite = None
        if self.mode == "live_read_only":
            self.kite = KitePreview(env)
            if not env.get("MARGIN_MARKET_FILE"):
                raise Error("INVALID_INPUT", "a local authorized live market file is required")
            self.market_path = Path(env["MARGIN_MARKET_FILE"])
        elif self.mode == "fixture":
            self.market_path = self.fixture_dir / "market.v1.json"
        else:
            raise Error("UNSUPPORTED_CAPABILITY", "unsupported execution mode")
        self.counts = Counter()
        self.elapsed = 0.0
        self.lock = Lock()

    def health(self):
        with self.lock:
            return {
                "schema_version": "1.0",
                "status": "ready",
                "mode": self.mode,
                "counts": dict(self.counts),
                "processing_seconds": round(self.elapsed, 6),
            }

    def evaluate(self, raw):
        correlation = uuid4().hex
        start = monotonic()
        counts = Counter(requests=1)
        outcome = "INTERNAL_ERROR"
        try:
            try:
                request = MarginRequest.model_validate(raw)
            except ValidationError:
                raise Error(
                    "INVALID_INPUT", "request does not satisfy the version 1 schema"
                ) from None
            result = self._evaluate(request)
            for row in result["quotes"]:
                counts[f"source.{row['source']}.{row['status']}"] += 1
                if row["error_code"]:
                    counts[row["error_code"]] += 1
            outcome = result["status"]
            return result
        except Error as exc:
            outcome = exc.code
            raise
        finally:
            counts[outcome] += 1
            duration = monotonic() - start
            with self.lock:
                self.counts.update(counts)
                self.elapsed += duration
            logging.getLogger("fo_margin").info(
                json.dumps(
                    dict(
                        correlation_id=correlation,
                        mode=self.mode,
                        outcome=outcome,
                        duration_ms=round(duration * 1000, 2),
                    )
                )
            )

    def _evaluate(self, request):
        now = REPLAY_TIME if self.mode == "fixture" else datetime.now(timezone.utc)
        market = load_record(Market, self.market_path)
        if market.mode != self.mode:
            raise Error("PERMISSION_DENIED", "instrument source mode mismatch")
        contracts = market.validate_request(request, now)
        request_id = stable_id("request", request.model_dump(mode="json"))
        expiries = sorted({contracts[x.instrument_id].expiry for x in request.legs})
        report = dict(
            schema_version="1.0",
            request_id=request_id,
            mode=self.mode,
            currency="INR",
            unit="paise",
            account_mode=request.account_mode,
            legs=[leg.model_dump() for leg in request.legs],
            as_of=now.isoformat(),
            market_snapshot_id=market.snapshot_id,
            market_source=market.source,
            market_observed_at=market.observed_at.isoformat(),
            market_ingested_at=market.ingested_at.isoformat(),
            market_effective_date=market.effective_date.isoformat(),
            market_age_seconds=int((now - market.observed_at).total_seconds()),
            expiry_risk=[
                {
                    "expiry": d.isoformat(),
                    "calendar_days": (d - now.astimezone(IST).date()).days,
                    "within_two_days": (d - now.astimezone(IST).date()).days <= 2,
                }
                for d in expiries
            ],
            quotes=[],
            scenarios=[],
            constraint=request.constraint.model_dump(),
            constraint_id=stable_id("constraint", request.constraint.model_dump()),
            difference_components_paise=None,
            provider_minus_model_paise=None,
        )
        if self.mode == "fixture":
            result = modeled(request.legs, market, contracts)
            report["quotes"].append(quote(request_id, MODEL, self.mode, market, values=result))
            report["scenarios"] = [
                s.model_dump(mode="json")
                for s in rank(request, market, contracts, result["required_paise"])
            ]
            report["limitations"] = LIMITS
            book = None
            try:
                book = load_record(PreviewBook, self.fixture_dir / "previews.v1.json")
                values = book.preview(request.legs, market, now)
                report["provider_minus_model_paise"] = (
                    values["required_paise"] - result["required_paise"]
                )
                components = values["evidence"]["components"]
                if components is not None:
                    report["difference_components_paise"] = {
                        key: amount - result["evidence"][key] for key, amount in components.items()
                    }
                observation = quote(request_id, BOOK, self.mode, book, values=values)
            except Error as exc:
                observation = quote(request_id, BOOK, self.mode, book, code=exc.code)
        else:
            report["limitations"] = [
                "Kite basket preview using supplied NFO mapping. Flat account basis.",
                "Expiry risk uses calendar days. Peak, standalone gross, balance and offsets unknown.",
                "Scenario search is available in fixture mode.",
            ]
            try:
                values = self.kite.preview(request, market)
                observation = quote(
                    request_id,
                    "kite-basket-v3",
                    self.mode,
                    values=values,
                    received=datetime.now(timezone.utc),
                )
            except Error as exc:
                observation = quote(request_id, "kite-basket-v3", self.mode, code=exc.code)
        report["quotes"].append(observation)
        known = sum(row["status"] == "ok" for row in report["quotes"])
        report["coverage"] = {"available": known, "requested": len(report["quotes"])}
        report["status"] = (
            "ok" if known == len(report["quotes"]) else "partial" if known else "unavailable"
        )
        return report

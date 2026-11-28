"""Pure point-in-time analytics shared by the report, dashboard and HTTP API."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal as D
from math import exp
from typing import Optional

from .domain import IST, VERSION, YEAR, Fault, integer, utc
from .pricing import GreekEstimate, estimate


@dataclass(frozen=True)
class QuoteQuality:
    flags: list
    age_seconds: Optional[float]


def age(snapshot, observed):
    return (snapshot.as_of - observed).total_seconds() if observed else None


def quality(snap, quote, contract, settings):
    flags = []
    if snap.as_of >= contract.closes:
        flags.append("expired")
    seconds = age(snap, quote.observed) if quote else None
    if not quote or quote.bid is None or quote.ask is None:
        flags.append("missing_quote")
    elif min(quote.bid, quote.ask) <= 0:
        flags.append("nonpositive_quote")
    elif quote.bid > quote.ask:
        flags.append("crossed_quote")
    if quote:
        if seconds is None:
            flags.append("unknown_quote_time")
        elif seconds > settings.age_seconds:
            flags.append("stale_input")
    spot_age = age(snap, snap.spot_time)
    if snap.spot is None or spot_age is None:
        flags.append("missing_spot")
    elif spot_age > settings.age_seconds:
        flags.append("stale_spot")
    return QuoteQuality(flags, seconds)


def oi_change(current, previous, key, max_age):
    quote = current.quotes.get(key)
    if quote is None or quote.oi is None:
        return None, "missing_oi"
    if previous is None:
        return None, "missing_baseline"
    if (
        current.source != previous.source
        or current.oi_unit != previous.oi_unit
        or previous.as_of >= current.as_of
        or previous.as_of.astimezone(IST).date() != current.as_of.astimezone(IST).date()
    ):
        return None, "incomparable_baseline"
    before = previous.quotes.get(key)
    if before is None or before.oi is None:
        return None, "missing_baseline_oi"
    if not quote.observed or not before.observed or before.observed >= quote.observed:
        return None, "incomparable_observations"
    session = current.as_of.astimezone(IST).date()
    if any(t.astimezone(IST).date() != session for t in (quote.observed, before.observed)):
        return None, "incomparable_observations"
    if age(current, quote.observed) > max_age or age(previous, before.observed) > max_age:
        return None, "stale_oi"
    return quote.oi - before.oi, "ok"


def row_for(bundle, key, contract):
    snap, cfg = bundle.current, bundle.settings
    quote = snap.quotes.get(key)
    qa = quality(snap, quote, contract, cfg)
    t = (contract.closes - snap.as_of).total_seconds() / YEAR
    mid = None
    if qa.flags:
        model = GreekEstimate(qa.flags[0])
    else:
        mid = (quote.bid + quote.ask) / 2
        model = estimate(
            float(snap.spot),
            float(contract.strike),
            t,
            float(cfg.rate),
            float(cfg.yield_rate),
            float(mid),
            contract.right,
        )
    change, oi_status = oi_change(snap, bundle.previous, key, cfg.age_seconds)
    return {
        "contract_id": contract.id,
        "provider_key": key,
        "expiry": contract.expiry.isoformat(),
        "expiry_at": utc(contract.closes.astimezone(snap.as_of.tzinfo)),
        "strike_inr": str(contract.strike),
        "right": contract.right,
        "listed": contract.listed.isoformat(),
        "lot": contract.lot,
        "lot_effective_from": contract.lot_from.isoformat(),
        "bid_inr": str(quote.bid) if quote and quote.bid is not None else None,
        "ask_inr": str(quote.ask) if quote and quote.ask is not None else None,
        "mid_inr": str(mid) if mid is not None else None,
        "observed_at": utc(quote.observed) if quote else None,
        "ingested_at": utc(quote.ingested) if quote else None,
        "oi": quote.oi if quote else None,
        "oi_delta": change,
        "oi_status": oi_status,
        "quality": {"flags": qa.flags, "age_seconds": qa.age_seconds},
        "model": model.fields(),
        "vendor": quote.vendor if quote else {},
    }


def parity_check(pair, theoretical, tolerance):
    if set(pair) != {"C", "P"} or any(row["mid_inr"] is None for row in pair.values()):
        return {"status": "unavailable"}
    c, p = pair["C"], pair["P"]
    low = D(c["bid_inr"]) - D(p["ask_inr"])
    high = D(c["ask_inr"]) - D(p["bid_inr"])
    gap = max(low - theoretical, theoretical - high, D(0))
    return {
        "status": "discrepancy" if gap > tolerance else "ok",
        "low_inr": str(low),
        "high_inr": str(high),
        "theoretical_inr": f"{theoretical:.6f}",
        "outside_interval_inr": f"{gap:.6f}",
    }


def analyze(bundle):
    snap, cfg = bundle.current, bundle.settings
    rows = []
    pairs = defaultdict(dict)
    for key, contract in sorted(
        bundle.contracts.items(), key=lambda item: (item[1].expiry, item[1].strike, item[1].right)
    ):
        if contract.listed > snap.as_of.astimezone(IST).date():
            continue
        row = row_for(bundle, key, contract)
        rows.append(row)
        pairs[(contract.expiry, contract.closes, contract.strike)][contract.right] = row
    parity, alerts, expiries = [], [], defaultdict(list)
    for (expiry, close, strike), pair in pairs.items():
        t = (close - snap.as_of).total_seconds() / YEAR
        check = {"status": "unavailable"}
        if t > 0 and snap.spot is not None:
            theoretical = float(snap.spot) * exp(-float(cfg.yield_rate) * t) - float(strike) * exp(
                -float(cfg.rate) * t
            )
            check = parity_check(pair, D(str(theoretical)), cfg.parity_tolerance)
        parity.append({"expiry": expiry.isoformat(), "strike_inr": str(strike), **check})
        if check["status"] == "discrepancy":
            alerts.append(
                {
                    "code": "parity_discrepancy",
                    "contracts": [row["contract_id"] for row in pair.values()],
                }
            )
        for row in pair.values():
            row["parity_status"] = check["status"]
            if row["model"]["status"] != "ok":
                for flag in row["quality"]["flags"] or [row["model"]["status"]]:
                    alerts.append({"code": flag, "contracts": [row["contract_id"]]})
        if t > 0:
            expiries[expiry].append((strike, pair, t))
    term = []
    for expiry, entries in expiries.items():
        # Always use the listed strike nearest the forward. Missing legs stay missing.
        t = entries[0][2]
        forward = None
        iv, strike = None, None
        if snap.spot and snap.spot_time and age(snap, snap.spot_time) <= cfg.age_seconds:
            forward = D(str(float(snap.spot) * exp(float(cfg.rate - cfg.yield_rate) * t)))
            strike, pair, _ = min(entries, key=lambda item: (abs(item[0] - forward), item[0]))
            if set(pair) == {"C", "P"} and all(
                row["model"]["iv"] is not None and row["parity_status"] == "ok"
                for row in pair.values()
            ):
                iv = sum(row["model"]["iv"] for row in pair.values()) / 2
        term.append(
            {
                "expiry": expiry.isoformat(),
                "forward_inr": f"{forward:.4f}" if forward is not None else None,
                "atm_strike_inr": str(strike) if strike is not None else None,
                "atm_iv": iv,
            }
        )
    coverage = sum(row["model"]["iv"] is not None for row in rows)
    ages = [
        row["quality"]["age_seconds"] for row in rows if row["quality"]["age_seconds"] is not None
    ]
    return {
        "schema_version": VERSION,
        "snapshot_id": snap.id,
        "source": snap.source,
        "mode": "fixture",
        "universe": "NSE:NIFTY",
        "as_of": utc(snap.as_of),
        "spot_inr": str(snap.spot) if snap.spot else None,
        "spot_observed_at": utc(snap.spot_time),
        "oi_unit": snap.oi_unit,
        "previous_snapshot_id": bundle.previous.id if bundle.previous else None,
        "settings": {
            "rate": str(cfg.rate),
            "dividend_yield": str(cfg.yield_rate),
            "max_age_seconds": cfg.age_seconds,
            "parity_tolerance_inr": str(cfg.parity_tolerance),
        },
        "rows": rows,
        "parity": parity,
        "term_structure": term,
        "alerts": alerts,
        "summary": {
            "contracts": len(rows),
            "priced": coverage,
            "alerts": len(alerts),
            "oldest_observation_seconds": max(ages, default=None),
            "model_status": dict(Counter(row["model"]["status"] for row in rows)),
        },
    }


def payoff(row, settles, lots=1):
    integer(lots, -1000, 1000)
    if not lots:
        raise Fault("invalid_input", "lots must be nonzero")
    if row["mid_inr"] is None or row["model"]["status"] != "ok":
        raise Fault("unavailable_premium", "a valid reference premium is required")
    strike, premium = D(row["strike_inr"]), D(row["mid_inr"])
    side = 1 if row["right"] == "C" else -1
    points = []
    for settle in settles:
        if settle < 0:
            raise Fault("invalid_input", "settlement must be nonnegative")
        intrinsic = max(D(0), side * (settle - strike))
        points.append(
            {
                "settlement_inr": str(settle),
                "pnl_inr": str((intrinsic - premium) * row["lot"] * lots),
            }
        )
    return {
        "contract_id": row["contract_id"],
        "premium_inr": str(premium),
        "lots": lots,
        "lot": row["lot"],
        "points": points,
    }

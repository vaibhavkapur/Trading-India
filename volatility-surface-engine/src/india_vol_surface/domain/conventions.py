"""M1: Indian index-option conventions, time-to-expiry, quote eligibility, and forward derivation."""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np

from india_vol_surface.domain.contracts import (
    IST,
    ChainSnapshot,
    ExpiryCurveInput,
    InstrumentContract,
    OptionQuoteRecord,
    OptionRight,
    QuoteRejectionRecord,
    SurfaceInput,
    ensure_utc,
    format_ist,
)
from india_vol_surface.errors import ErrorCode, InvalidInputError, StaleInputError

# Standard NSE/BSE index options close and expire at 15:30 Asia/Kolkata (10:00 UTC).
NSE_EXPIRY_TIME_IST = time(15, 30, 0)
SECONDS_PER_YEAR_ACT365F = 365.0 * 86400.0


@dataclass(frozen=True)
class EligibilityConfig:
    """Deterministic quote-hygiene and Indian market convention filters."""

    max_quote_age_seconds: int = 30
    min_bid_inr: Decimal = Decimal("0.05")
    max_relative_spread: float = 0.40
    max_absolute_spread_inr: Decimal = Decimal("150.00")
    min_time_to_expiry_years: float = 1.0 / 365.0 / 24.0  # 1 hour minimum
    min_moneyness_ratio: float = 0.65
    max_moneyness_ratio: float = 1.45
    require_tick_alignment: bool = True
    enforce_freshness: bool = True
    prefer_parity_forward: bool = False
    max_forward_deviation_rel: float = 0.02
    min_parity_pairs: int = 2
    use_otm_wings: bool = True


def expiry_close_utc(expiry_date: date) -> datetime:
    """Return the exact UTC expiry timestamp corresponding to 15:30 IST on expiry_date."""
    ist_dt = datetime.combine(expiry_date, NSE_EXPIRY_TIME_IST, tzinfo=IST)
    return ist_dt.astimezone(timezone.utc)


def compute_time_to_expiry_act365f(as_of: datetime, expiry_date: date) -> float:
    """Compute ACT/365F year fraction from UTC as_of to 15:30 IST expiry close."""
    as_of_utc = ensure_utc(as_of)
    exp_utc = expiry_close_utc(expiry_date)
    delta_seconds = (exp_utc - as_of_utc).total_seconds()
    return delta_seconds / SECONDS_PER_YEAR_ACT365F


def is_tick_aligned(price: Decimal, tick_size: Decimal) -> bool:
    """Check whether a Decimal price is an exact integer multiple of tick_size."""
    if tick_size <= Decimal("0"):
        return False
    remainder = price % tick_size
    return remainder == Decimal("0")


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    sorted_vals = values[order]
    sorted_w = weights[order]
    cum_w = np.cumsum(sorted_w)
    cutoff = 0.5 * cum_w[-1]
    idx = int(np.searchsorted(cum_w, cutoff))
    idx = min(max(idx, 0), len(sorted_vals) - 1)
    return float(sorted_vals[idx])


def _stable_input_id(snapshot_id: str, expiry_date: date) -> str:
    raw = f"{snapshot_id}:{expiry_date.isoformat()}".encode()
    return f"sin-{hashlib.sha256(raw).hexdigest()[:12]}"


def normalize_and_filter_chain(
    snapshot: ChainSnapshot,
    instruments: Optional[Mapping[str, InstrumentContract]] = None,
    config: Optional[EligibilityConfig] = None,
) -> Tuple[
    Dict[date, SurfaceInput],
    Dict[date, List[OptionQuoteRecord]],
    List[QuoteRejectionRecord],
    Dict[str, int],
    List[str],
]:
    """Normalize NSE/BSE expiry conventions, derive/verify forwards, and filter eligible quotes.

    Returns:
        (surface_inputs_by_expiry, eligible_quotes_by_expiry, rejections, rejection_counts, warnings)
    """
    cfg = config or EligibilityConfig()
    warnings: List[str] = []
    rejections: List[QuoteRejectionRecord] = []
    rejection_counts: Counter[str] = Counter()

    def _reject(q: OptionQuoteRecord, code: ErrorCode, reason: str, detail: str) -> None:
        rejections.append(
            QuoteRejectionRecord(
                quote_id=q.quote_id,
                instrument_id=q.instrument_id,
                expiry_date=q.expiry_date,
                strike=q.strike,
                right=q.right,
                error_code=code.value,
                reason=reason,
                detail=detail,
            )
        )
        rejection_counts[reason] += 1

    # Check snapshot-level ingestion staleness
    snapshot_age = (snapshot.ingestion_time - snapshot.as_of).total_seconds()
    if snapshot_age < -5.0:
        raise InvalidInputError(
            f"Snapshot ingestion_time ({snapshot.ingestion_time.isoformat()}) precedes as_of "
            f"({snapshot.as_of.isoformat()}).",
            details={"snapshot_id": snapshot.snapshot_id},
        )

    expiry_curves: Dict[date, ExpiryCurveInput] = {}
    for exp in snapshot.expiries:
        if exp.expiry_date in expiry_curves:
            raise InvalidInputError(
                f"Duplicate expiry entry for {exp.expiry_date.isoformat()}.",
                details={"expiry_date": exp.expiry_date.isoformat()},
            )
        expiry_curves[exp.expiry_date] = exp

    # Compute time-to-expiry per expiry and verify positive maturity
    t_by_expiry: Dict[date, float] = {}
    for exp_date in sorted(expiry_curves):
        t_years = compute_time_to_expiry_act365f(snapshot.as_of, exp_date)
        t_by_expiry[exp_date] = t_years

    # Stage 1: basic schema, freshness, instrument master, and spread checks
    preliminary_by_expiry: Dict[date, List[OptionQuoteRecord]] = defaultdict(list)
    stale_count = 0

    for q in snapshot.quotes:
        if q.expiry_date not in expiry_curves:
            _reject(
                q,
                ErrorCode.INVALID_INPUT,
                "unknown_expiry",
                f"Quote expiry {q.expiry_date.isoformat()} not listed in snapshot expiries.",
            )
            continue

        if q.strike <= Decimal("0"):
            _reject(
                q,
                ErrorCode.INVALID_INPUT,
                "invalid_strike",
                f"Strike must be positive, got {q.strike}.",
            )
            continue

        t_years = t_by_expiry[q.expiry_date]
        if t_years < cfg.min_time_to_expiry_years:
            _reject(
                q,
                ErrorCode.INVALID_INPUT,
                "expired_or_near_expiry",
                f"T={t_years:.6f}y below minimum {cfg.min_time_to_expiry_years:.6f}y.",
            )
            continue

        # Preserve unknown/missing bid or ask as None rather than coercing to zero
        if q.bid is None or q.ask is None:
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "missing_bid_or_ask",
                "Quote has missing bid or ask price (unknown values are never coerced to zero).",
            )
            continue

        if not (math.isfinite(float(q.bid)) and math.isfinite(float(q.ask))):
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "non_finite_price",
                "Bid or ask price is not finite.",
            )
            continue

        if q.bid < Decimal("0") or q.ask <= Decimal("0"):
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "non_positive_price",
                f"Bid ({q.bid}) must be >= 0 and ask ({q.ask}) must be > 0.",
            )
            continue

        if q.bid > q.ask:
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "crossed_quote",
                f"Crossed market: bid={q.bid} > ask={q.ask}.",
            )
            continue

        if q.bid < cfg.min_bid_inr:
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "below_min_bid",
                f"Bid {q.bid} INR below min_bid_inr {cfg.min_bid_inr} INR.",
            )
            continue

        # Freshness check against snapshot as_of
        quote_age = (snapshot.as_of - q.observation_time).total_seconds()
        if cfg.enforce_freshness and quote_age > cfg.max_quote_age_seconds:
            stale_count += 1
            _reject(
                q,
                ErrorCode.STALE_INPUT,
                "stale_quote",
                f"Quote age {quote_age:.1f}s exceeds max_quote_age_seconds={cfg.max_quote_age_seconds}s.",
            )
            continue
        if quote_age < -5.0:
            _reject(
                q,
                ErrorCode.INVALID_INPUT,
                "future_quote_timestamp",
                f"Quote observation_time {q.observation_time.isoformat()} is ahead of snapshot as_of.",
            )
            continue

        # Optional instrument master cross-check (effective-dated contract & tick size)
        if instruments is not None:
            contract = instruments.get(q.instrument_id)
            if contract is None:
                _reject(
                    q,
                    ErrorCode.INVALID_INPUT,
                    "unknown_instrument",
                    f"Instrument {q.instrument_id} not found in instrument master.",
                )
                continue
            if contract.expiry_date != q.expiry_date or contract.strike != q.strike:
                _reject(
                    q,
                    ErrorCode.INVALID_INPUT,
                    "instrument_metadata_mismatch",
                    f"Quote ({q.expiry_date}, {q.strike}) disagrees with master "
                    f"({contract.expiry_date}, {contract.strike}).",
                )
                continue
            if contract.right != q.right:
                _reject(
                    q,
                    ErrorCode.INVALID_INPUT,
                    "instrument_right_mismatch",
                    f"Quote right {q.right.value} disagrees with master {contract.right.value}.",
                )
                continue
            if snapshot.effective_date < contract.effective_from or (
                contract.effective_until is not None
                and snapshot.effective_date >= contract.effective_until
            ):
                _reject(
                    q,
                    ErrorCode.INVALID_INPUT,
                    "instrument_not_effective",
                    f"Contract {q.instrument_id} is not effective on {snapshot.effective_date}.",
                )
                continue
            if cfg.require_tick_alignment and (
                not is_tick_aligned(q.bid, contract.tick_size)
                or not is_tick_aligned(q.ask, contract.tick_size)
            ):
                _reject(
                    q,
                    ErrorCode.INVALID_PRICE,
                    "tick_size_misaligned",
                    f"Bid/ask ({q.bid}/{q.ask}) not aligned to tick_size {contract.tick_size}.",
                )
                continue

        mid = q.mid
        assert mid is not None
        abs_spread = q.ask - q.bid
        rel_spread = float(abs_spread / mid)
        if abs_spread > cfg.max_absolute_spread_inr:
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "wide_absolute_spread",
                f"Spread {abs_spread} INR > max_absolute_spread_inr {cfg.max_absolute_spread_inr}.",
            )
            continue
        if rel_spread > cfg.max_relative_spread:
            _reject(
                q,
                ErrorCode.INVALID_PRICE,
                "wide_relative_spread",
                f"Relative spread {rel_spread:.4f} > max_relative_spread {cfg.max_relative_spread:.4f}.",
            )
            continue

        preliminary_by_expiry[q.expiry_date].append(q)

    # If ALL quotes in the snapshot were rejected purely due to staleness, surface explicit StaleInputError
    if not any(preliminary_by_expiry.values()) and stale_count == len(snapshot.quotes):
        raise StaleInputError(
            f"All {stale_count} quotes in snapshot '{snapshot.snapshot_id}' exceeded "
            f"max_quote_age_seconds={cfg.max_quote_age_seconds}s.",
            details={"snapshot_id": snapshot.snapshot_id, "stale_quotes": stale_count},
        )

    # Stage 2: derive/verify per-expiry forwards via put-call parity + cost-of-carry fallback
    surface_inputs: Dict[date, SurfaceInput] = {}
    eligible_by_expiry: Dict[date, List[OptionQuoteRecord]] = {}

    for exp_date in sorted(expiry_curves):
        t_years = t_by_expiry[exp_date]
        if t_years < cfg.min_time_to_expiry_years:
            continue
        curve = expiry_curves[exp_date]
        rate = (
            curve.risk_free_rate
            if curve.risk_free_rate is not None
            else snapshot.default_risk_free_rate
        )
        div_yield = (
            curve.dividend_yield
            if curve.dividend_yield is not None
            else snapshot.default_dividend_yield
        )
        df = math.exp(-float(rate) * t_years)

        # Match CE/PE pairs at identical strikes for put-call parity forward: F = K + (C - P) / DF
        by_strike: Dict[Decimal, Dict[OptionRight, OptionQuoteRecord]] = defaultdict(dict)
        for q in preliminary_by_expiry.get(exp_date, []):
            by_strike[q.strike][q.right] = q

        parity_forwards: List[float] = []
        parity_weights: List[float] = []
        for strike, pair in sorted(by_strike.items()):
            if OptionRight.CE in pair and OptionRight.PE in pair:
                ce_q = pair[OptionRight.CE]
                pe_q = pair[OptionRight.PE]
                assert ce_q.mid is not None and pe_q.mid is not None
                assert ce_q.bid is not None and ce_q.ask is not None
                assert pe_q.bid is not None and pe_q.ask is not None
                f_hat = float(strike) + float(ce_q.mid - pe_q.mid) / df
                if math.isfinite(f_hat) and f_hat > 0.0:
                    spread_sum = max(float((ce_q.ask - ce_q.bid) + (pe_q.ask - pe_q.bid)), 0.05)
                    parity_forwards.append(f_hat)
                    parity_weights.append(1.0 / (spread_sum * spread_sum))

        parity_est: Optional[Decimal] = None
        if len(parity_forwards) >= cfg.min_parity_pairs:
            f_med = _weighted_median(
                np.asarray(parity_forwards, dtype=float),
                np.asarray(parity_weights, dtype=float),
            )
            parity_est = Decimal(f"{f_med:.4f}")

        # Choose used forward with explicit provenance
        carry_forward = Decimal(
            f"{float(snapshot.spot) * math.exp((float(rate) - float(div_yield)) * t_years):.4f}"
        )
        if curve.forward is not None:
            if parity_est is not None:
                rel_diff = abs(float(parity_est) - float(curve.forward)) / float(curve.forward)
                if rel_diff > cfg.max_forward_deviation_rel:
                    warnings.append(
                        f"Forward parity discrepancy for {exp_date.isoformat()}: "
                        f"supplied={curve.forward}, parity_est={parity_est} (rel_diff={rel_diff:.2%})."
                    )
                if cfg.prefer_parity_forward:
                    used_forward = parity_est
                    fwd_source = "parity_estimated"
                else:
                    used_forward = curve.forward
                    fwd_source = "supplied_verified"
            else:
                used_forward = curve.forward
                fwd_source = "supplied"
        elif parity_est is not None:
            used_forward = parity_est
            fwd_source = "parity_estimated"
        else:
            used_forward = carry_forward
            fwd_source = "spot_cost_of_carry"
            warnings.append(
                f"Expiry {exp_date.isoformat()}: forward derived from spot cost-of-carry "
                f"(r={rate}, q={div_yield}) due to insufficient parity pairs."
            )

        exp_utc = expiry_close_utc(exp_date)
        surface_inputs[exp_date] = SurfaceInput(
            surface_input_id=_stable_input_id(snapshot.snapshot_id, exp_date),
            underlying=snapshot.underlying,
            expiry_date=exp_date,
            expiry_timestamp_utc=exp_utc,
            expiry_timestamp_ist=format_ist(exp_utc),
            as_of=snapshot.as_of,
            as_of_ist=format_ist(snapshot.as_of),
            effective_date=snapshot.effective_date,
            time_to_expiry_years=t_years,
            spot=snapshot.spot,
            forward=used_forward,
            supplied_forward=curve.forward,
            parity_estimated_forward=parity_est,
            forward_source=fwd_source,
            parity_pairs_used=len(parity_forwards),
            rate=rate,
            dividend_yield=div_yield,
            discount_factor=df,
            source=snapshot.source,
            execution_mode=snapshot.execution_mode,
        )

        # Stage 3: moneyness bounds and OTM wing preference
        kept: List[OptionQuoteRecord] = []
        used_fwd_f = float(used_forward)
        for q in preliminary_by_expiry.get(exp_date, []):
            moneyness = float(q.strike) / used_fwd_f
            if not (cfg.min_moneyness_ratio <= moneyness <= cfg.max_moneyness_ratio):
                _reject(
                    q,
                    ErrorCode.INVALID_INPUT,
                    "extreme_moneyness",
                    f"K/F={moneyness:.4f} outside [{cfg.min_moneyness_ratio}, {cfg.max_moneyness_ratio}].",
                )
                continue
            kept.append(q)

        if cfg.use_otm_wings:
            grouped: Dict[Decimal, List[OptionQuoteRecord]] = defaultdict(list)
            for q in kept:
                grouped[q.strike].append(q)
            selected: List[OptionQuoteRecord] = []
            for strike, items in sorted(grouped.items()):
                if len(items) == 1:
                    selected.append(items[0])
                    continue
                preferred_right = OptionRight.PE if float(strike) < used_fwd_f else OptionRight.CE
                pref = [item for item in items if item.right == preferred_right]
                chosen = pref[0] if pref else items[0]
                selected.append(chosen)
                for other in items:
                    if other.quote_id != chosen.quote_id:
                        _reject(
                            other,
                            ErrorCode.INVALID_INPUT,
                            "itm_wing_superseded",
                            f"Superseded by OTM {chosen.right.value} quote {chosen.quote_id} at K={strike}.",
                        )
            eligible_by_expiry[exp_date] = selected
        else:
            eligible_by_expiry[exp_date] = sorted(kept, key=lambda x: (x.strike, x.right.value))

    return surface_inputs, eligible_by_expiry, rejections, dict(rejection_counts), warnings

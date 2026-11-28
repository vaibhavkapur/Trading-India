"""M3: Valuation, deterministic concentration, allocation, P&L, risk signals, and shock analysis."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any

import polars as pl

from portfolio_intel.config import Settings
from portfolio_intel.domain.consolidation import (
    ConsolidationResult,
    InstrumentDirectory,
    MergedHoldingGroup,
)
from portfolio_intel.domain.models import (
    AccountCoverageSummary,
    AccountSnapshot,
    AllocationSlice,
    AssetBucket,
    BrokerCashSummary,
    ConcentrationMetrics,
    ConfidenceLevel,
    ConsolidatedDerivativePosition,
    ConsolidatedHolding,
    CoverageStatus,
    DataGap,
    ExposureBreakdown,
    OverlapEntry,
    PnLSummary,
    PositionSnapshot,
    QuoteRecord,
    RiskSignal,
    ScenarioHoldingImpact,
    ScenarioResult,
    ScenarioShock,
    Severity,
    Valuation,
    ensure_utc,
    format_ist,
    quantize_inr,
    quantize_pct,
)
from portfolio_intel.errors import ErrorCode

HUNDRED = Decimal("100")
ZERO = Decimal("0")


class QuoteDirectory:
    """Lookup index over synthetic or authorized market quotes."""

    def __init__(self, quotes: tuple[QuoteRecord, ...]) -> None:
        self._by_id: dict[str, QuoteRecord] = {}
        self._by_isin: dict[str, list[QuoteRecord]] = defaultdict(list)
        for q in quotes:
            self._by_id[q.instrument_id] = q
            if q.isin:
                self._by_isin[q.isin.upper()].append(q)

    def for_isin(self, isin: str) -> QuoteRecord | None:
        candidates = self._by_isin.get(isin.upper(), [])
        for q in candidates:
            if q.instrument_id.startswith("NSE:"):
                return q
        return candidates[0] if candidates else None

    def for_instrument_id(self, instrument_id: str) -> QuoteRecord | None:
        return self._by_id.get(instrument_id)


def _extract_price(quote: QuoteRecord) -> tuple[Decimal | None, str | None]:
    if quote.last_price_inr is not None and quote.last_price_inr > ZERO:
        return quote.last_price_inr, "LAST"
    if (
        quote.bid_inr is not None
        and quote.ask_inr is not None
        and quote.bid_inr > ZERO
        and quote.ask_inr >= quote.bid_inr
    ):
        mid = quantize_inr((quote.bid_inr + quote.ask_inr) / Decimal("2"))
        return mid, "MID"
    return None, None


def _value_holding(
    group: MergedHoldingGroup,
    quote: QuoteRecord | None,
    *,
    reference_now: datetime,
    quote_stale_seconds: int,
    gaps: list[DataGap],
    gap_counter: list[int],
) -> Valuation:
    def _next_gap_id() -> str:
        gap_counter[0] += 1
        return f"GAP-VAL-{gap_counter[0]:03d}"

    val_id = f"val:eq:{group.isin}"
    if quote is None:
        gaps.append(
            DataGap(
                gap_id=_next_gap_id(),
                code=ErrorCode.MISSING_VALUATION,
                severity=Severity.WARNING,
                scope=group.isin,
                description=f"No quote available for {group.primary_symbol} ({group.isin}).",
                impact="Excluded from market value, allocation weights, and unrealized P&L.",
            )
        )
        return Valuation(
            valuation_id=val_id,
            as_of=None,
            confidence=ConfidenceLevel.UNAVAILABLE,
            unit_price_inr=None,
            market_value_inr=None,
            free_market_value_inr=None,
            pledged_market_value_inr=None,
            missing_reason=ErrorCode.MISSING_VALUATION,
        )

    unit_price, basis = _extract_price(quote)
    if unit_price is None:
        gaps.append(
            DataGap(
                gap_id=_next_gap_id(),
                code=ErrorCode.MISSING_VALUATION,
                severity=Severity.WARNING,
                scope=group.isin,
                description=(
                    f"Quote for {group.primary_symbol} ({group.isin}) has no usable last/mid price."
                ),
                impact="Excluded from market value, allocation weights, and unrealized P&L.",
            )
        )
        return Valuation(
            valuation_id=val_id,
            as_of=quote.as_of or quote.observed_at,
            confidence=ConfidenceLevel.UNAVAILABLE,
            unit_price_inr=None,
            market_value_inr=None,
            free_market_value_inr=None,
            pledged_market_value_inr=None,
            source=quote.source,
            missing_reason=ErrorCode.MISSING_VALUATION,
        )

    ts = quote.as_of or quote.observed_at
    age_seconds = max(0, int((reference_now - ts).total_seconds()))
    stale = age_seconds > quote_stale_seconds
    if stale:
        confidence = ConfidenceLevel.LOW
        gaps.append(
            DataGap(
                gap_id=_next_gap_id(),
                code=ErrorCode.STALE_QUOTE,
                severity=Severity.WARNING,
                scope=group.isin,
                description=(
                    f"Quote for {group.primary_symbol} ({group.isin}) is {age_seconds}s old "
                    f"(threshold: {quote_stale_seconds}s)."
                ),
                impact="Marked with LOW valuation confidence.",
            )
        )
    elif quote.as_of is not None:
        confidence = ConfidenceLevel.HIGH
    else:
        confidence = ConfidenceLevel.MEDIUM

    free_mv = quantize_inr(group.free_quantity * unit_price)
    pledged_mv = quantize_inr(group.pledged_quantity * unit_price)
    total_mv = quantize_inr(free_mv + pledged_mv)

    return Valuation(
        valuation_id=val_id,
        as_of=ts,
        confidence=confidence,
        unit_price_inr=quantize_inr(unit_price),
        market_value_inr=total_mv,
        free_market_value_inr=free_mv,
        pledged_market_value_inr=pledged_mv,
        price_basis=basis,
        age_seconds=age_seconds,
        stale=stale,
        source=quote.source,
    )


def _value_position(
    pos: PositionSnapshot,
    quote: QuoteRecord | None,
    *,
    reference_now: datetime,
    quote_stale_seconds: int,
    gaps: list[DataGap],
    gap_counter: list[int],
) -> ConsolidatedDerivativePosition:
    def _next_gap_id() -> str:
        gap_counter[0] += 1
        return f"GAP-VAL-{gap_counter[0]:03d}"

    val_id = f"val:pos:{pos.account.key}:{pos.position_id}"
    signed_units = pos.signed_units

    if quote is None:
        gaps.append(
            DataGap(
                gap_id=_next_gap_id(),
                code=ErrorCode.MISSING_VALUATION,
                severity=Severity.WARNING,
                scope=f"{pos.account.key}/{pos.position_id}",
                description=f"No quote available for open position {pos.raw_instrument_id}.",
                impact="Excluded from derivatives notional exposure.",
            )
        )
        valuation = Valuation(
            valuation_id=val_id,
            as_of=None,
            confidence=ConfidenceLevel.UNAVAILABLE,
            unit_price_inr=None,
            market_value_inr=None,
            missing_reason=ErrorCode.MISSING_VALUATION,
        )
        return ConsolidatedDerivativePosition(
            position_id=pos.position_id,
            account_key=pos.account.key,
            broker=pos.account.broker,
            venue=pos.venue,
            instrument_id=pos.raw_instrument_id,
            symbol=pos.symbol,
            instrument_type=pos.instrument_type,
            signed_units=signed_units,
            lot_size=pos.lot_size,
            average_price_inr=pos.average_price_inr,
            valuation=valuation,
            gross_notional_inr=None,
            signed_notional_inr=None,
            unrealized_pnl_inr=None,
            expiry=pos.expiry,
            strike=pos.strike,
            right=pos.right,
        )

    unit_price, basis = _extract_price(quote)
    if unit_price is None:
        valuation = Valuation(
            valuation_id=val_id,
            as_of=quote.as_of or quote.observed_at,
            confidence=ConfidenceLevel.UNAVAILABLE,
            unit_price_inr=None,
            market_value_inr=None,
            source=quote.source,
            missing_reason=ErrorCode.MISSING_VALUATION,
        )
        return ConsolidatedDerivativePosition(
            position_id=pos.position_id,
            account_key=pos.account.key,
            broker=pos.account.broker,
            venue=pos.venue,
            instrument_id=pos.raw_instrument_id,
            symbol=pos.symbol,
            instrument_type=pos.instrument_type,
            signed_units=signed_units,
            lot_size=pos.lot_size,
            average_price_inr=pos.average_price_inr,
            valuation=valuation,
            gross_notional_inr=None,
            signed_notional_inr=None,
            unrealized_pnl_inr=None,
            expiry=pos.expiry,
            strike=pos.strike,
            right=pos.right,
        )

    ts = quote.as_of or quote.observed_at
    age_seconds = max(0, int((reference_now - ts).total_seconds()))
    stale = age_seconds > quote_stale_seconds
    confidence = (
        ConfidenceLevel.LOW
        if stale
        else (ConfidenceLevel.HIGH if quote.as_of is not None else ConfidenceLevel.MEDIUM)
    )
    if stale:
        gaps.append(
            DataGap(
                gap_id=_next_gap_id(),
                code=ErrorCode.STALE_QUOTE,
                severity=Severity.WARNING,
                scope=f"{pos.account.key}/{pos.position_id}",
                description=(
                    f"Quote for open derivative {pos.raw_instrument_id} is {age_seconds}s old."
                ),
                impact="Derivative notional marked with LOW confidence.",
            )
        )

    signed_notional = quantize_inr(signed_units * unit_price)
    gross_notional = quantize_inr(abs(signed_notional))
    unrealized_pnl: Decimal | None = None
    if pos.average_price_inr is not None:
        unrealized_pnl = quantize_inr((unit_price - pos.average_price_inr) * signed_units)

    valuation = Valuation(
        valuation_id=val_id,
        as_of=ts,
        confidence=confidence,
        unit_price_inr=quantize_inr(unit_price),
        market_value_inr=signed_notional,
        price_basis=basis,
        age_seconds=age_seconds,
        stale=stale,
        source=quote.source,
    )
    return ConsolidatedDerivativePosition(
        position_id=pos.position_id,
        account_key=pos.account.key,
        broker=pos.account.broker,
        venue=pos.venue,
        instrument_id=pos.raw_instrument_id,
        symbol=pos.symbol,
        instrument_type=pos.instrument_type,
        signed_units=signed_units,
        lot_size=pos.lot_size,
        average_price_inr=pos.average_price_inr,
        valuation=valuation,
        gross_notional_inr=gross_notional,
        signed_notional_inr=signed_notional,
        unrealized_pnl_inr=unrealized_pnl,
        expiry=pos.expiry,
        strike=pos.strike,
        right=pos.right,
    )


def _build_polars_sector_summary(
    holdings: list[ConsolidatedHolding],
) -> tuple[dict[str, Any], ...]:
    """Use Polars for tabular sector verification alongside exact Decimal totals."""
    rows = [
        {
            "isin": h.isin,
            "symbol": h.primary_symbol,
            "sector": h.sector,
            "free_value_inr": float(h.valuation.free_market_value_inr or ZERO),
            "pledged_value_inr": float(h.valuation.pledged_market_value_inr or ZERO),
            "total_value_inr": float(h.valuation.market_value_inr),
            "account_count": len(h.accounts),
        }
        for h in holdings
        if h.valuation.market_value_inr is not None
    ]
    if not rows:
        return ()

    df = pl.DataFrame(rows)
    grouped = (
        df.group_by("sector")
        .agg(
            pl.len().alias("security_count"),
            pl.col("total_value_inr").sum().round(2).alias("total_value_inr"),
            pl.col("pledged_value_inr").sum().round(2).alias("pledged_value_inr"),
            pl.col("account_count").max().alias("max_account_overlap"),
        )
        .sort("total_value_inr", descending=True)
    )
    return tuple(grouped.to_dicts())


def compute_exposure_breakdown(
    *,
    breakdown_id: str,
    snapshots: tuple[AccountSnapshot, ...],
    consolidation: ConsolidationResult,
    directory: InstrumentDirectory,
    quotes: QuoteDirectory,
    reference_now: datetime,
    settings: Settings,
    external_risk_signals: tuple[RiskSignal, ...] = (),
) -> ExposureBreakdown:
    """Compute exact Decimal exposure, overlap, concentration, P&L, and risk signals."""
    ref_utc = ensure_utc(reference_now)
    gaps: list[DataGap] = list(consolidation.data_gaps)
    gap_counter = [0]

    def _next_gap_id(prefix: str) -> str:
        gap_counter[0] += 1
        return f"GAP-{prefix}-{gap_counter[0]:03d}"

    # 1. Account coverage & cash summaries (cash strictly separate from holdings/pledged)
    account_coverages: list[AccountCoverageSummary] = []
    unavailable_accounts: list[str] = []
    cash_summaries: list[BrokerCashSummary] = []
    total_available_cash = ZERO
    total_utilized_margin = ZERO

    for snap in snapshots:
        acct_key = snap.account.key
        if not snap.available:
            unavailable_accounts.append(acct_key)
            err = snap.error_code or ErrorCode.BROKER_UNAVAILABLE
            account_coverages.append(
                AccountCoverageSummary(
                    account_key=acct_key,
                    broker=snap.account.broker,
                    status=CoverageStatus.UNAVAILABLE,
                    error_code=err,
                    detail=snap.error_detail or f"Broker {snap.account.broker.value} unavailable.",
                    snapshot_as_of=snap.as_of,
                )
            )
            gaps.append(
                DataGap(
                    gap_id=_next_gap_id("BRK"),
                    code=err,
                    severity=Severity.CRITICAL,
                    scope=acct_key,
                    description=(
                        f"Account {acct_key} is unavailable ({snap.error_detail or err.value})."
                    ),
                    impact=(
                        "Portfolio totals, overlap, and concentration reflect partial coverage "
                        "and exclude this account."
                    ),
                )
            )
            continue

        snap_ts = snap.as_of or snap.observed_at
        snap_age = max(0, int((ref_utc - snap_ts).total_seconds()))
        snap_stale = snap_age > settings.snapshot_stale_seconds
        if snap_stale:
            gaps.append(
                DataGap(
                    gap_id=_next_gap_id("SNP"),
                    code=ErrorCode.STALE_INPUT,
                    severity=Severity.WARNING,
                    scope=acct_key,
                    description=(
                        f"Snapshot for {acct_key} is {snap_age}s old "
                        f"(threshold: {settings.snapshot_stale_seconds}s)."
                    ),
                    impact="Holdings or cash balances may be out of date.",
                )
            )

        dedup_count = consolidation.deduplicated_by_account.get(acct_key, 0)
        account_coverages.append(
            AccountCoverageSummary(
                account_key=acct_key,
                broker=snap.account.broker,
                status=CoverageStatus.PARTIAL if snap_stale else CoverageStatus.COMPLETE,
                error_code=ErrorCode.STALE_INPUT if snap_stale else None,
                detail="OK" if not snap_stale else "Snapshot stale",
                snapshot_as_of=snap.as_of,
                snapshot_stale=snap_stale,
                holdings_count=len(snap.holdings) - dedup_count,
                deduplicated_holdings_count=dedup_count,
                positions_count=len(snap.positions),
                has_cash=snap.cash is not None,
            )
        )

        if snap.cash is not None:
            avail_c = quantize_inr(snap.cash.available_cash_inr)
            util_m = quantize_inr(snap.cash.utilized_margin_inr)
            collat_c = (
                quantize_inr(snap.cash.collateral_credit_inr)
                if snap.cash.collateral_credit_inr is not None
                else None
            )
            total_available_cash += avail_c
            total_utilized_margin += util_m
            cash_summaries.append(
                BrokerCashSummary(
                    account_key=acct_key,
                    broker=snap.account.broker,
                    available_cash_inr=avail_c,
                    utilized_margin_inr=util_m,
                    collateral_credit_inr=collat_c,
                )
            )

    expected_accounts = len(snapshots)
    available_accounts = expected_accounts - len(unavailable_accounts)
    if available_accounts == 0:
        coverage_status = CoverageStatus.UNAVAILABLE
    elif unavailable_accounts or consolidation.rejected_holdings_count > 0:
        coverage_status = CoverageStatus.PARTIAL
    else:
        coverage_status = CoverageStatus.COMPLETE

    # 2. Value consolidated holdings & compute P&L strictly where cost basis is known
    preliminary_holdings: list[tuple[MergedHoldingGroup, Valuation]] = []
    total_free_equity = ZERO
    total_pledged_equity = ZERO

    for group in consolidation.holding_groups:
        quote = quotes.for_isin(group.isin)
        valuation = _value_holding(
            group,
            quote,
            reference_now=ref_utc,
            quote_stale_seconds=settings.quote_stale_seconds,
            gaps=gaps,
            gap_counter=gap_counter,
        )
        if valuation.free_market_value_inr is not None:
            total_free_equity += valuation.free_market_value_inr
        if valuation.pledged_market_value_inr is not None:
            total_pledged_equity += valuation.pledged_market_value_inr
        preliminary_holdings.append((group, valuation))

    total_free_equity = quantize_inr(total_free_equity)
    total_pledged_equity = quantize_inr(total_pledged_equity)
    total_equity_holdings = quantize_inr(total_free_equity + total_pledged_equity)
    total_available_cash = quantize_inr(total_available_cash)
    total_utilized_margin = quantize_inr(total_utilized_margin)
    total_cash_and_equity = quantize_inr(total_equity_holdings + total_available_cash)

    pledged_ratio = (
        quantize_pct((total_pledged_equity / total_equity_holdings) * HUNDRED)
        if total_equity_holdings > ZERO
        else None
    )

    # 3. Build ConsolidatedHolding objects, P&L summary, broker/sector rollups, overlap
    consolidated_holdings: list[ConsolidatedHolding] = []
    overlaps: list[OverlapEntry] = []

    known_cost_basis_total = ZERO
    known_cost_mv_total = ZERO
    known_pnl_total = ZERO
    holdings_known_cost = 0
    holdings_missing_cost = 0
    holdings_partial_cost = 0
    missing_cost_isins: list[str] = []

    sector_values: dict[str, Decimal] = defaultdict(lambda: ZERO)
    sector_counts: dict[str, int] = defaultdict(int)
    broker_values: dict[str, Decimal] = defaultdict(lambda: ZERO)
    broker_counts: dict[str, int] = defaultdict(int)

    for group, valuation in preliminary_holdings:
        mv = valuation.market_value_inr
        unit_price = valuation.unit_price_inr

        cost_complete = group.unknown_cost_quantity == ZERO and group.known_cost_quantity > ZERO
        if cost_complete:
            holdings_known_cost += 1
            weighted_avg_cost = quantize_inr(group.known_cost_total_inr / group.known_cost_quantity)
            total_cost_basis = quantize_inr(group.known_cost_total_inr)
            if mv is not None:
                unrealized_pnl = quantize_inr(mv - total_cost_basis)
                unrealized_pnl_pct = (
                    quantize_pct((unrealized_pnl / total_cost_basis) * HUNDRED)
                    if total_cost_basis > ZERO
                    else None
                )
                known_cost_basis_total += total_cost_basis
                known_cost_mv_total += mv
                known_pnl_total += unrealized_pnl
            else:
                unrealized_pnl = None
                unrealized_pnl_pct = None
        else:
            # Missing cost basis MUST NEVER be coerced to zero.
            missing_cost_isins.append(group.isin)
            weighted_avg_cost = None
            total_cost_basis = None
            unrealized_pnl = None
            unrealized_pnl_pct = None

            if group.known_cost_quantity == ZERO:
                holdings_missing_cost += 1
                gaps.append(
                    DataGap(
                        gap_id=_next_gap_id("COST"),
                        code=ErrorCode.MISSING_COST_BASIS,
                        severity=Severity.WARNING,
                        scope=group.isin,
                        description=(
                            f"Cost basis is missing for {group.primary_symbol} ({group.isin}); "
                            "unrealized P&L is marked unknown (never coerced to zero)."
                        ),
                        impact="Excluded from unrealized P&L totals.",
                    )
                )
            else:
                holdings_partial_cost += 1
                gaps.append(
                    DataGap(
                        gap_id=_next_gap_id("COST"),
                        code=ErrorCode.MISSING_COST_BASIS,
                        severity=Severity.WARNING,
                        scope=group.isin,
                        description=(
                            f"Cost basis is partially missing for {group.primary_symbol} "
                            f"({group.isin}): {group.known_cost_quantity} shares known, "
                            f"{group.unknown_cost_quantity} shares unknown."
                        ),
                        impact=(
                            "Holding-level P&L marked unknown; portfolio P&L includes only "
                            "lots with known cost basis."
                        ),
                    )
                )
                # Aggregate only the lineage entries whose cost basis is explicitly known
                if unit_price is not None:
                    for entry in group.lineage:
                        if entry.average_cost_inr is not None:
                            lot_cost = quantize_inr(entry.total_quantity * entry.average_cost_inr)
                            lot_mv = quantize_inr(entry.total_quantity * unit_price)
                            known_cost_basis_total += lot_cost
                            known_cost_mv_total += lot_mv
                            known_pnl_total += quantize_inr(lot_mv - lot_cost)

        weight_eq = (
            quantize_pct((mv / total_equity_holdings) * HUNDRED)
            if mv is not None and total_equity_holdings > ZERO
            else None
        )
        weight_nw = (
            quantize_pct((mv / total_cash_and_equity) * HUNDRED)
            if mv is not None and total_cash_and_equity > ZERO
            else None
        )

        ch = ConsolidatedHolding(
            consolidated_id=f"hold:{group.isin}",
            isin=group.isin,
            primary_symbol=group.primary_symbol,
            sector=group.sector,
            asset_class=group.asset_class,
            free_quantity=group.free_quantity,
            pledged_quantity=group.pledged_quantity,
            total_quantity=group.total_quantity,
            known_cost_quantity=group.known_cost_quantity,
            unknown_cost_quantity=group.unknown_cost_quantity,
            weighted_average_cost_inr=weighted_avg_cost,
            total_cost_basis_inr=total_cost_basis,
            cost_basis_complete=cost_complete,
            valuation=valuation,
            unrealized_pnl_inr=unrealized_pnl,
            unrealized_pnl_pct=unrealized_pnl_pct,
            weight_of_equity_pct=weight_eq,
            weight_of_net_worth_pct=weight_nw,
            venues=group.venues,
            accounts=group.accounts,
            lineage=group.lineage,
        )
        consolidated_holdings.append(ch)

        if mv is not None:
            sector_values[group.sector] += mv
            sector_counts[group.sector] += 1
            if unit_price is not None:
                for entry in group.lineage:
                    entry_mv = quantize_inr(entry.total_quantity * unit_price)
                    broker_values[entry.account_key] += entry_mv
                    broker_counts[entry.account_key] += 1

        if len(group.accounts) >= 2:
            per_acct_qty: dict[str, Decimal] = defaultdict(lambda: ZERO)
            for entry in group.lineage:
                per_acct_qty[entry.account_key] += entry.total_quantity
            per_acct_weights = {
                k: quantize_pct((qty / group.total_quantity) * HUNDRED)
                for k, qty in sorted(per_acct_qty.items())
            }
            overlaps.append(
                OverlapEntry(
                    isin=group.isin,
                    primary_symbol=group.primary_symbol,
                    account_count=len(group.accounts),
                    accounts=group.accounts,
                    venues=group.venues,
                    total_quantity=group.total_quantity,
                    total_market_value_inr=mv,
                    per_account_quantities=dict(sorted(per_acct_qty.items())),
                    per_account_weights_pct=per_acct_weights,
                )
            )

    # Sort holdings deterministically by market value desc, then ISIN
    consolidated_holdings.sort(
        key=lambda h: (
            h.valuation.market_value_inr is None,
            -(h.valuation.market_value_inr or ZERO),
            h.isin,
        )
    )
    overlaps.sort(
        key=lambda o: (
            -o.account_count,
            -(o.total_market_value_inr or ZERO),
            o.isin,
        )
    )

    # Include available cash in broker-level capital allocation (cash + equity per account)
    for cs in cash_summaries:
        broker_values[cs.account_key] += cs.available_cash_inr

    # 4. Open derivatives positions (strictly separate from cash equity holdings)
    derivative_positions: list[ConsolidatedDerivativePosition] = []
    total_deriv_gross = ZERO
    total_deriv_net = ZERO

    for snap in snapshots:
        if not snap.available:
            continue
        for pos in snap.positions:
            inst = directory.resolve_by_id(pos.raw_instrument_id)
            quote_key = inst.instrument_id if inst else pos.raw_instrument_id
            quote = quotes.for_instrument_id(quote_key)
            valued_pos = _value_position(
                pos,
                quote,
                reference_now=ref_utc,
                quote_stale_seconds=settings.quote_stale_seconds,
                gaps=gaps,
                gap_counter=gap_counter,
            )
            derivative_positions.append(valued_pos)
            if valued_pos.gross_notional_inr is not None:
                total_deriv_gross += valued_pos.gross_notional_inr
            if valued_pos.signed_notional_inr is not None:
                total_deriv_net += valued_pos.signed_notional_inr

    derivative_positions.sort(key=lambda p: (p.account_key, p.instrument_id, p.position_id))
    total_deriv_gross = quantize_inr(total_deriv_gross)
    total_deriv_net = quantize_inr(total_deriv_net)

    # 5. Allocations (Asset bucket, Sector, Broker)
    asset_buckets: list[AllocationSlice] = []
    if total_cash_and_equity > ZERO:
        for bucket, val, count in [
            (
                AssetBucket.EQUITY_FREE,
                total_free_equity,
                sum(1 for h in consolidated_holdings if h.free_quantity > ZERO),
            ),
            (
                AssetBucket.EQUITY_PLEDGED,
                total_pledged_equity,
                sum(1 for h in consolidated_holdings if h.pledged_quantity > ZERO),
            ),
            (
                AssetBucket.CASH,
                total_available_cash,
                len(cash_summaries),
            ),
        ]:
            asset_buckets.append(
                AllocationSlice(
                    key=bucket.value,
                    label=bucket.value.replace("_", " ").title(),
                    market_value_inr=val,
                    weight_pct=quantize_pct((val / total_cash_and_equity) * HUNDRED),
                    item_count=count,
                )
            )

    allocation_by_sector: list[AllocationSlice] = []
    sector_warnings: list[str] = []
    if total_equity_holdings > ZERO:
        for sector, val in sorted(sector_values.items(), key=lambda kv: (-kv[1], kv[0])):
            w = quantize_pct((val / total_equity_holdings) * HUNDRED)
            allocation_by_sector.append(
                AllocationSlice(
                    key=sector,
                    label=sector,
                    market_value_inr=quantize_inr(val),
                    weight_pct=w,
                    item_count=sector_counts[sector],
                )
            )
            if w > Decimal(str(settings.concentration_sector_warn_pct)):
                sector_warnings.append(sector)

    allocation_by_broker: list[AllocationSlice] = []
    if total_cash_and_equity > ZERO:
        for acct_key, val in sorted(broker_values.items(), key=lambda kv: (-kv[1], kv[0])):
            qval = quantize_inr(val)
            allocation_by_broker.append(
                AllocationSlice(
                    key=acct_key,
                    label=acct_key,
                    market_value_inr=qval,
                    weight_pct=quantize_pct((qval / total_cash_and_equity) * HUNDRED),
                    item_count=broker_counts[acct_key],
                )
            )

    # 6. Concentration metrics (on valued equity holdings)
    valued_eq = [h for h in consolidated_holdings if h.weight_of_equity_pct is not None]
    single_stock_warnings: list[str] = []
    if valued_eq:
        weights = [h.weight_of_equity_pct for h in valued_eq if h.weight_of_equity_pct is not None]
        top_1_h = valued_eq[0]
        top_1_w = weights[0]
        top_3_w = quantize_pct(sum(weights[:3], ZERO))
        top_5_w = quantize_pct(sum(weights[:5], ZERO))
        hhi = quantize_inr(sum((w * w for w in weights), ZERO))
        eff_pos = quantize_inr(Decimal("10000") / hhi) if hhi > ZERO else None
        for h in valued_eq:
            if h.weight_of_equity_pct is not None and h.weight_of_equity_pct > Decimal(
                str(settings.concentration_single_stock_warn_pct)
            ):
                single_stock_warnings.append(h.isin)
        concentration = ConcentrationMetrics(
            top_1_isin=top_1_h.isin,
            top_1_symbol=top_1_h.primary_symbol,
            top_1_weight_pct=top_1_w,
            top_3_weight_pct=top_3_w,
            top_5_weight_pct=top_5_w,
            hhi=hhi,
            effective_positions=eff_pos,
            single_stock_warning_isins=tuple(single_stock_warnings),
            sector_warning_sectors=tuple(sector_warnings),
        )
    else:
        concentration = ConcentrationMetrics(
            top_1_isin=None,
            top_1_symbol=None,
            top_1_weight_pct=None,
            top_3_weight_pct=None,
            top_5_weight_pct=None,
            hhi=None,
            effective_positions=None,
        )

    # 7. P&L summary
    known_cost_basis_total = quantize_inr(known_cost_basis_total)
    known_cost_mv_total = quantize_inr(known_cost_mv_total)
    known_pnl_total = quantize_inr(known_pnl_total)
    known_pnl_pct = (
        quantize_pct((known_pnl_total / known_cost_basis_total) * HUNDRED)
        if known_cost_basis_total > ZERO
        else None
    )
    pnl_cov_pct = (
        quantize_pct((known_cost_mv_total / total_equity_holdings) * HUNDRED)
        if total_equity_holdings > ZERO
        else None
    )
    pnl_summary = PnLSummary(
        known_cost_basis_inr=known_cost_basis_total,
        known_cost_market_value_inr=known_cost_mv_total,
        known_unrealized_pnl_inr=known_pnl_total,
        known_unrealized_pnl_pct=known_pnl_pct,
        holdings_with_known_cost=holdings_known_cost,
        holdings_with_missing_cost=holdings_missing_cost,
        holdings_with_partial_cost=holdings_partial_cost,
        missing_cost_basis_isins=tuple(sorted(missing_cost_isins)),
        pnl_value_coverage_pct=pnl_cov_pct,
    )

    # 8. Risk signals
    risk_signals: list[RiskSignal] = list(external_risk_signals)
    sig_seq = len(risk_signals)

    def _next_sig_id() -> str:
        nonlocal sig_seq
        sig_seq += 1
        return f"RSK-{sig_seq:03d}"

    if unavailable_accounts:
        risk_signals.append(
            RiskSignal(
                signal_id=_next_sig_id(),
                category="coverage",
                severity=Severity.CRITICAL,
                message=(
                    f"Partial broker coverage: {available_accounts}/{expected_accounts} "
                    f"accounts available (missing: {', '.join(unavailable_accounts)})."
                ),
                metric_value=f"{available_accounts}/{expected_accounts}",
                threshold=f"{expected_accounts}/{expected_accounts}",
            )
        )

    for isin in single_stock_warnings:
        h = next(item for item in valued_eq if item.isin == isin)
        risk_signals.append(
            RiskSignal(
                signal_id=_next_sig_id(),
                category="concentration",
                severity=Severity.WARNING,
                message=(
                    f"Single-stock concentration: {h.primary_symbol} ({isin}) represents "
                    f"{h.weight_of_equity_pct}% of valued equity holdings."
                ),
                metric_value=f"{h.weight_of_equity_pct}%",
                threshold=f"{settings.concentration_single_stock_warn_pct}%",
            )
        )

    for sector in sector_warnings:
        s = next(item for item in allocation_by_sector if item.key == sector)
        risk_signals.append(
            RiskSignal(
                signal_id=_next_sig_id(),
                category="sector_concentration",
                severity=Severity.WARNING,
                message=(
                    f"Sector concentration: {sector} accounts for {s.weight_pct}% "
                    "of valued equity holdings."
                ),
                metric_value=f"{s.weight_pct}%",
                threshold=f"{settings.concentration_sector_warn_pct}%",
            )
        )

    if total_deriv_gross > ZERO:
        risk_signals.append(
            RiskSignal(
                signal_id=_next_sig_id(),
                category="derivatives_exposure",
                severity=Severity.INFO,
                message=(
                    f"Open derivatives exposure: gross notional INR {total_deriv_gross} "
                    f"(net INR {total_deriv_net}) across {len(derivative_positions)} contract(s), "
                    "tracked separately from delivery equity holdings."
                ),
                metric_value=f"INR {total_deriv_gross}",
            )
        )

    if pledged_ratio is not None and pledged_ratio > Decimal("20.0000"):
        risk_signals.append(
            RiskSignal(
                signal_id=_next_sig_id(),
                category="pledged_collateral",
                severity=Severity.WARNING,
                message=(
                    f"Pledged holdings represent {pledged_ratio}% of total equity value "
                    f"(INR {total_pledged_equity} pledged vs INR {total_free_equity} free)."
                ),
                metric_value=f"{pledged_ratio}%",
                threshold="20%",
            )
        )

    polars_summary = _build_polars_sector_summary(consolidated_holdings)

    return ExposureBreakdown(
        breakdown_id=breakdown_id,
        as_of=ref_utc,
        as_of_ist=format_ist(ref_utc),
        coverage_status=coverage_status,
        expected_accounts=expected_accounts,
        available_accounts=available_accounts,
        unavailable_accounts=tuple(unavailable_accounts),
        account_coverage=tuple(account_coverages),
        total_free_equity_inr=total_free_equity,
        total_pledged_equity_inr=total_pledged_equity,
        total_equity_holdings_inr=total_equity_holdings,
        total_available_cash_inr=total_available_cash,
        total_utilized_margin_inr=total_utilized_margin,
        total_cash_and_equity_inr=total_cash_and_equity,
        total_derivatives_gross_notional_inr=total_deriv_gross,
        total_derivatives_net_notional_inr=total_deriv_net,
        pledged_ratio_of_equity_pct=pledged_ratio,
        holdings=tuple(consolidated_holdings),
        holdings_overlap=tuple(overlaps),
        derivative_positions=tuple(derivative_positions),
        cash_by_account=tuple(cash_summaries),
        allocation_by_asset_bucket=tuple(asset_buckets),
        allocation_by_sector=tuple(allocation_by_sector),
        allocation_by_broker=tuple(allocation_by_broker),
        concentration=concentration,
        pnl_summary=pnl_summary,
        risk_signals=tuple(risk_signals),
        data_gaps=tuple(gaps),
        polars_sector_summary=polars_summary,
    )


def apply_scenario_shock(exposure: ExposureBreakdown, shock: ScenarioShock) -> ScenarioResult:
    """Stretch goal: deterministic user-defined what-if equity shock analysis."""
    base_total = ZERO
    shocked_total = ZERO
    unvalued: list[str] = []
    impacts: list[ScenarioHoldingImpact] = []

    for h in exposure.holdings:
        if h.isin in shock.isin_shocks_pct:
            pct = shock.isin_shocks_pct[h.isin]
        elif h.sector in shock.sector_shocks_pct:
            pct = shock.sector_shocks_pct[h.sector]
        else:
            pct = shock.default_equity_shock_pct

        base_mv = h.valuation.market_value_inr
        if base_mv is None:
            unvalued.append(h.isin)
            impacts.append(
                ScenarioHoldingImpact(
                    isin=h.isin,
                    symbol=h.primary_symbol,
                    sector=h.sector,
                    applied_shock_pct=pct,
                    base_value_inr=None,
                    shocked_value_inr=None,
                    pnl_impact_inr=None,
                )
            )
            continue

        factor = Decimal("1") + (pct / HUNDRED)
        shocked_mv = quantize_inr(base_mv * factor)
        pnl_impact = quantize_inr(shocked_mv - base_mv)
        base_total += base_mv
        shocked_total += shocked_mv
        impacts.append(
            ScenarioHoldingImpact(
                isin=h.isin,
                symbol=h.primary_symbol,
                sector=h.sector,
                applied_shock_pct=pct,
                base_value_inr=base_mv,
                shocked_value_inr=shocked_mv,
                pnl_impact_inr=pnl_impact,
            )
        )

    base_total = quantize_inr(base_total)
    shocked_total = quantize_inr(shocked_total)
    total_impact = quantize_inr(shocked_total - base_total)
    total_pct = quantize_pct((total_impact / base_total) * HUNDRED) if base_total > ZERO else None

    return ScenarioResult(
        scenario_name=shock.name,
        base_equity_value_inr=base_total,
        shocked_equity_value_inr=shocked_total,
        total_equity_impact_inr=total_impact,
        total_equity_impact_pct=total_pct,
        unvalued_isins_excluded=tuple(unvalued),
        impacts=tuple(impacts),
        note=(
            "Hypothetical linear equity shock applied to valued cash equity holdings only; "
            "not a forecast or trade recommendation."
        ),
    )

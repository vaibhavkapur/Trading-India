"""M2: ISIN-based security merging with deduplication and full account/venue lineage."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from portfolio_intel.domain.isin import is_valid_isin, normalize_isin
from portfolio_intel.domain.models import (
    AccountSnapshot,
    DataGap,
    HoldingSnapshot,
    InstrumentRecord,
    LineageEntry,
    Severity,
    Venue,
)
from portfolio_intel.errors import ErrorCode


@dataclass(frozen=True)
class MergedHoldingGroup:
    """Pre-valuation merged equity/ETF holding group keyed by valid ISIN."""

    isin: str
    primary_symbol: str
    sector: str
    asset_class: str
    free_quantity: Decimal
    pledged_quantity: Decimal
    total_quantity: Decimal
    known_cost_quantity: Decimal
    unknown_cost_quantity: Decimal
    known_cost_total_inr: Decimal
    venues: tuple[Venue, ...]
    accounts: tuple[str, ...]
    lineage: tuple[LineageEntry, ...]


@dataclass(frozen=True)
class ConsolidationResult:
    holding_groups: tuple[MergedHoldingGroup, ...]
    deduplicated_by_account: dict[str, int]
    rejected_holdings_count: int
    data_gaps: tuple[DataGap, ...]


class InstrumentDirectory:
    """Lookup index over canonical NSE/BSE instrument master records."""

    def __init__(self, records: tuple[InstrumentRecord, ...]) -> None:
        self._by_id: dict[str, InstrumentRecord] = {}
        self._by_alias: dict[str, InstrumentRecord] = {}
        self._by_isin: dict[str, list[InstrumentRecord]] = defaultdict(list)

        for rec in records:
            self._by_id[rec.instrument_id] = rec
            self._by_alias[rec.instrument_id] = rec
            for alias in rec.aliases:
                self._by_alias[alias] = rec
            if rec.isin:
                self._by_isin[rec.isin.upper()].append(rec)

    def resolve_holding(self, holding: HoldingSnapshot) -> InstrumentRecord | None:
        if holding.raw_instrument_id in self._by_alias:
            return self._by_alias[holding.raw_instrument_id]
        venue_key = f"{holding.venue.value}:EQ:{holding.symbol.upper()}"
        if venue_key in self._by_id:
            return self._by_id[venue_key]
        if holding.isin:
            candidates = self._by_isin.get(holding.isin.upper(), [])
            for rec in candidates:
                if rec.exchange == holding.venue:
                    return rec
            if candidates:
                return candidates[0]
        return None

    def resolve_by_id(self, raw_instrument_id: str) -> InstrumentRecord | None:
        return self._by_alias.get(raw_instrument_id)

    def primary_for_isin(self, isin: str) -> InstrumentRecord | None:
        candidates = self._by_isin.get(isin.upper(), [])
        for rec in candidates:
            if rec.exchange == Venue.NSE:
                return rec
        return candidates[0] if candidates else None


def consolidate_holdings(
    snapshots: tuple[AccountSnapshot, ...],
    directory: InstrumentDirectory,
) -> ConsolidationResult:
    """Merge cash equity/ETF holdings by valid ISO 6166 ISIN while preserving lineage.

    Invariants enforced:
    1. Duplicate holding identifiers within the same account (identical ``holding_id`` OR
       duplicate rows for the same valid ISIN within one account snapshot) are deduplicated
       deterministically so they NEVER double-count.
    2. Invalid or missing ISINs (that cannot be resolved from the instrument master) are
       excluded from ISIN-merged holdings and surfaced as explicit ``INVALID_ISIN`` data gaps.
    3. Holdings for the same valid ISIN across DIFFERENT brokerage accounts or venues are
       merged into one canonical holding while keeping full ``LineageEntry`` provenance.
    4. Missing cost basis (``average_cost_inr is None``) is tracked separately in
       ``unknown_cost_quantity`` and never treated as zero cost.
    """
    gaps: list[DataGap] = []
    deduplicated_by_account: dict[str, int] = defaultdict(int)
    rejected_count = 0
    grouped_entries: dict[str, list[tuple[LineageEntry, InstrumentRecord | None]]] = defaultdict(
        list
    )

    gap_seq = 0

    def _next_gap_id() -> str:
        nonlocal gap_seq
        gap_seq += 1
        return f"GAP-CONS-{gap_seq:03d}"

    for snap in snapshots:
        if not snap.available:
            continue

        acct_key = snap.account.key
        seen_holding_ids: set[str] = set()
        seen_isins_in_account: set[str] = set()

        for row in snap.holdings:
            # Rule 1: exact duplicate holding_id within the same account
            if row.holding_id in seen_holding_ids:
                deduplicated_by_account[acct_key] += 1
                gaps.append(
                    DataGap(
                        gap_id=_next_gap_id(),
                        code=ErrorCode.DUPLICATE_HOLDING_ID,
                        severity=Severity.WARNING,
                        scope=acct_key,
                        description=(
                            f"Duplicate holding identifier '{row.holding_id}' "
                            f"({row.symbol}@{row.venue.value}) ignored in {acct_key}."
                        ),
                        impact="Duplicate record excluded to prevent double counting.",
                    )
                )
                continue

            resolved = directory.resolve_holding(row)
            candidate_isin = row.isin or (resolved.isin if resolved else None)
            canonical_isin = normalize_isin(candidate_isin)

            if not canonical_isin or not is_valid_isin(canonical_isin):
                rejected_count += 1
                gaps.append(
                    DataGap(
                        gap_id=_next_gap_id(),
                        code=ErrorCode.INVALID_ISIN,
                        severity=Severity.CRITICAL,
                        scope=f"{acct_key}/{row.holding_id}",
                        description=(
                            f"Holding '{row.symbol}' ({row.holding_id}) has missing or "
                            f"invalid ISIN {candidate_isin!r}; excluded from ISIN consolidation."
                        ),
                        impact="Security omitted from consolidated exposure until ISIN is valid.",
                    )
                )
                continue

            # Rule 2: Indian demat holdings are ISIN-fungible per account; duplicate rows
            # for the same ISIN in a single account snapshot (e.g. NSE+BSE mirror or alias)
            # must be deduplicated rather than double-counted.
            if canonical_isin in seen_isins_in_account:
                deduplicated_by_account[acct_key] += 1
                gaps.append(
                    DataGap(
                        gap_id=_next_gap_id(),
                        code=ErrorCode.DUPLICATE_HOLDING_ID,
                        severity=Severity.WARNING,
                        scope=f"{acct_key}/{canonical_isin}",
                        description=(
                            f"Duplicate holding row for ISIN {canonical_isin} "
                            f"('{row.holding_id}', {row.symbol}@{row.venue.value}) "
                            f"within {acct_key} ignored."
                        ),
                        impact=(
                            "Cross-venue or alias duplicate within the same demat account "
                            "excluded to prevent double counting."
                        ),
                    )
                )
                continue

            seen_holding_ids.add(row.holding_id)
            seen_isins_in_account.add(canonical_isin)

            lineage = LineageEntry(
                holding_id=row.holding_id,
                account_key=acct_key,
                broker=snap.account.broker,
                account_alias=snap.account.alias,
                venue=row.venue,
                symbol=row.symbol,
                raw_instrument_id=row.raw_instrument_id,
                free_quantity=row.free_quantity,
                pledged_quantity=row.pledged_quantity,
                total_quantity=row.total_quantity,
                average_cost_inr=row.average_cost_inr,
                source=row.source,
                observed_at=row.observed_at,
            )
            grouped_entries[canonical_isin].append((lineage, resolved))

    merged_groups: list[MergedHoldingGroup] = []
    for isin in sorted(grouped_entries.keys()):
        items = grouped_entries[isin]
        primary_rec = directory.primary_for_isin(isin) or next(
            (rec for _, rec in items if rec is not None), None
        )
        primary_symbol = primary_rec.symbol if primary_rec else items[0][0].symbol
        sector = primary_rec.sector if primary_rec else "Unclassified"
        asset_class = primary_rec.asset_class if primary_rec else "Cash Equity"

        free_qty = Decimal("0")
        pledged_qty = Decimal("0")
        known_cost_qty = Decimal("0")
        unknown_cost_qty = Decimal("0")
        known_cost_total = Decimal("0")
        venues_set: set[Venue] = set()
        accounts_list: list[str] = []
        lineage_entries: list[LineageEntry] = []

        for entry, _ in sorted(items, key=lambda x: (x[0].account_key, x[0].holding_id)):
            free_qty += entry.free_quantity
            pledged_qty += entry.pledged_quantity
            venues_set.add(entry.venue)
            if entry.account_key not in accounts_list:
                accounts_list.append(entry.account_key)
            lineage_entries.append(entry)

            if entry.average_cost_inr is not None:
                known_cost_qty += entry.total_quantity
                known_cost_total += entry.total_quantity * entry.average_cost_inr
            else:
                unknown_cost_qty += entry.total_quantity

        merged_groups.append(
            MergedHoldingGroup(
                isin=isin,
                primary_symbol=primary_symbol,
                sector=sector,
                asset_class=asset_class,
                free_quantity=free_qty,
                pledged_quantity=pledged_qty,
                total_quantity=free_qty + pledged_qty,
                known_cost_quantity=known_cost_qty,
                unknown_cost_quantity=unknown_cost_qty,
                known_cost_total_inr=known_cost_total,
                venues=tuple(sorted(venues_set, key=lambda v: v.value)),
                accounts=tuple(accounts_list),
                lineage=tuple(lineage_entries),
            )
        )

    return ConsolidationResult(
        holding_groups=tuple(merged_groups),
        deduplicated_by_account=dict(deduplicated_by_account),
        rejected_holdings_count=rejected_count,
        data_gaps=tuple(gaps),
    )

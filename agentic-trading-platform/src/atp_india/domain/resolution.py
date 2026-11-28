"""Instrument resolution and order sizing. Pure functions.

An instrument is chosen automatically only when exactly one record matches
the user's words exactly. Two exact matches (the same symbol on NSE and BSE),
or only approximate matches, produce a question with options instead.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from atp_india.domain.models import ClarificationOption, InstrumentRecord, SearchResult

EXACT = frozenset({"EXACT_KEY", "EXACT_SYMBOL"})
MAX_OPTIONS = 8
MAX_LABEL_NAME = 48


@dataclass(frozen=True)
class Resolution:
    record: InstrumentRecord | None
    code: str  # RESOLVED, INSTRUMENT_AMBIGUOUS, INSTRUMENT_NOT_EXACT or INSTRUMENT_NOT_FOUND
    options: tuple[ClarificationOption, ...] = ()


def display_text(value: str, limit: int = MAX_LABEL_NAME) -> str:
    """Make untrusted text safe to show on one line: printable, short, flat."""
    flat = "".join(" " if unicodedata.category(ch)[0] in {"C", "Z"} else ch for ch in value)
    flat = " ".join(flat.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def option_for(record: InstrumentRecord) -> ClarificationOption:
    """An option built from structured fields; the name is shown, never obeyed."""
    label = f"{record.instrument_key} - {display_text(record.name)} ({record.segment}, lot {record.lot_size})"
    return ClarificationOption(value=record.instrument_key, label=label)


def resolve(results: list[SearchResult]) -> Resolution:
    exact = [r for r in results if r.match_type in EXACT]
    if len(exact) == 1:
        return Resolution(exact[0].record(), "RESOLVED")
    if len(exact) > 1:
        return Resolution(
            None, "INSTRUMENT_AMBIGUOUS", tuple(option_for(r.record()) for r in exact[:MAX_OPTIONS])
        )
    if results:
        return Resolution(
            None, "INSTRUMENT_NOT_EXACT", tuple(option_for(r.record()) for r in results[:MAX_OPTIONS])
        )
    return Resolution(None, "INSTRUMENT_NOT_FOUND")


def resolve_selection(results: list[SearchResult], instrument_key: str) -> Resolution:
    """Resolve an instrument the user picked from a list, by its exact key."""
    for r in results:
        if r.match_type == "EXACT_KEY" and r.instrument_key == instrument_key:
            return Resolution(r.record(), "RESOLVED")
    return Resolution(None, "INSTRUMENT_NOT_FOUND")


def quantity_for_amount(amount_paise: int, price_paise: int, lot_size: int) -> int:
    """Largest whole number of lots affordable for ``amount_paise``; may be 0."""
    if amount_paise <= 0 or price_paise <= 0 or lot_size <= 0:
        return 0
    return (amount_paise // price_paise) // lot_size * lot_size

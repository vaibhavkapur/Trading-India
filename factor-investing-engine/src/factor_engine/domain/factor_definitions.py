"""Auditable factor definitions.

Each descriptor has a stable ID, a version, a plain-text formula, the inputs it reads, the
time those inputs count as public, and the conditions under which it is reported as missing.
Every descriptor is oriented so that a higher value means more of the intended tilt.
Changing a formula requires bumping its version; observation IDs include the version.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Tuple

# Reason codes for a missing observation.
REASON_NO_PRICE = "NO_PRICE_ON_AS_OF"
REASON_NO_FUNDAMENTALS = "NO_FUNDAMENTALS_AVAILABLE"
REASON_INCOMPLETE_TTM = "INCOMPLETE_TTM"
REASON_STALE_FUNDAMENTALS = "STALE_FUNDAMENTALS"
REASON_NULL_INPUT = "NULL_INPUT"
REASON_NON_POSITIVE_BOOK = "NON_POSITIVE_BOOK_EQUITY"
REASON_NON_POSITIVE_MARKET_CAP = "NON_POSITIVE_MARKET_CAP"
REASON_INSUFFICIENT_HISTORY = "INSUFFICIENT_PRICE_HISTORY"

GROUP_VALUE = "value"
GROUP_MOMENTUM = "momentum"
GROUP_QUALITY = "quality"
GROUP_SIZE = "size"
GROUP_VOLATILITY = "volatility"
FACTOR_GROUPS: Tuple[str, ...] = (
    GROUP_VALUE,
    GROUP_MOMENTUM,
    GROUP_QUALITY,
    GROUP_SIZE,
    GROUP_VOLATILITY,
)


@dataclass(frozen=True)
class FactorDefinition:
    factor_id: str
    version: str
    group: str
    unit: str
    formula: str
    inputs: Tuple[str, ...]
    availability: str
    missing_when: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["inputs"] = list(self.inputs)
        data["missing_when"] = list(self.missing_when)
        return data


_FUNDAMENTAL_AVAILABILITY = (
    "max(release time of every fundamental row used, close of the as-of session); a row's "
    "release time is published_at_utc, or 00:00 UTC on fiscal_period_end + fallback lag + 1 day "
    "when published_at_utc is null"
)
_TTM = (
    "TTM net profit = sum of net_profit over the four most recent fiscal quarters known at "
    "decision time, which must be consecutive quarters"
)

DEFINITIONS: Tuple[FactorDefinition, ...] = (
    FactorDefinition(
        factor_id="earnings_yield",
        version="1.0.0",
        group=GROUP_VALUE,
        unit="ratio",
        formula="TTM net profit / market cap, where market cap = close * shares_outstanding. "
        + _TTM
        + ". Negative earnings give a negative yield (kept, not dropped).",
        inputs=("fundamentals.net_profit_paise", "fundamentals.shares_outstanding", "close_paise"),
        availability=_FUNDAMENTAL_AVAILABILITY,
        missing_when=(
            REASON_NO_FUNDAMENTALS,
            REASON_INCOMPLETE_TTM,
            REASON_STALE_FUNDAMENTALS,
            REASON_NULL_INPUT,
            REASON_NO_PRICE,
            REASON_NON_POSITIVE_MARKET_CAP,
        ),
    ),
    FactorDefinition(
        factor_id="book_to_price",
        version="1.0.0",
        group=GROUP_VALUE,
        unit="ratio",
        formula="book equity of the latest known fiscal quarter / market cap",
        inputs=("fundamentals.book_equity_paise", "fundamentals.shares_outstanding", "close_paise"),
        availability=_FUNDAMENTAL_AVAILABILITY,
        missing_when=(
            REASON_NO_FUNDAMENTALS,
            REASON_STALE_FUNDAMENTALS,
            REASON_NULL_INPUT,
            REASON_NON_POSITIVE_BOOK,
            REASON_NO_PRICE,
            REASON_NON_POSITIVE_MARKET_CAP,
        ),
    ),
    FactorDefinition(
        factor_id="momentum_12_1",
        version="1.0.0",
        group=GROUP_MOMENTUM,
        unit="ratio",
        formula="close[t - skip] / close[t - lookback] - 1 in exchange sessions "
        "(default lookback 252, skip 21); both closes must exist on exactly those sessions",
        inputs=("close_paise",),
        availability="close of session t - skip",
        missing_when=(REASON_INSUFFICIENT_HISTORY,),
    ),
    FactorDefinition(
        factor_id="return_on_equity",
        version="1.0.0",
        group=GROUP_QUALITY,
        unit="ratio",
        formula="TTM net profit / mean book equity over the same four quarters. " + _TTM,
        inputs=("fundamentals.net_profit_paise", "fundamentals.book_equity_paise"),
        availability=_FUNDAMENTAL_AVAILABILITY,
        missing_when=(
            REASON_NO_FUNDAMENTALS,
            REASON_INCOMPLETE_TTM,
            REASON_STALE_FUNDAMENTALS,
            REASON_NULL_INPUT,
            REASON_NON_POSITIVE_BOOK,
        ),
    ),
    FactorDefinition(
        factor_id="low_leverage",
        version="1.0.0",
        group=GROUP_QUALITY,
        unit="ratio",
        formula="-(total debt / book equity) of the latest known fiscal quarter",
        inputs=("fundamentals.total_debt_paise", "fundamentals.book_equity_paise"),
        availability=_FUNDAMENTAL_AVAILABILITY,
        missing_when=(
            REASON_NO_FUNDAMENTALS,
            REASON_STALE_FUNDAMENTALS,
            REASON_NULL_INPUT,
            REASON_NON_POSITIVE_BOOK,
        ),
    ),
    FactorDefinition(
        factor_id="small_size",
        version="1.0.0",
        group=GROUP_SIZE,
        unit="neg_ln_inr",
        formula="-ln(market cap in INR), where market cap = close * shares_outstanding",
        inputs=("fundamentals.shares_outstanding", "close_paise"),
        availability=_FUNDAMENTAL_AVAILABILITY,
        missing_when=(
            REASON_NO_FUNDAMENTALS,
            REASON_STALE_FUNDAMENTALS,
            REASON_NULL_INPUT,
            REASON_NO_PRICE,
            REASON_NON_POSITIVE_MARKET_CAP,
        ),
    ),
    FactorDefinition(
        factor_id="low_volatility",
        version="1.0.0",
        group=GROUP_VOLATILITY,
        unit="neg_annualised_volatility",
        formula="-stdev(daily log returns, ddof=1) * sqrt(252) over the trailing window "
        "(default 252 sessions); a return counts only when both adjacent sessions have a close; "
        "needs at least the configured minimum number of returns (default 200)",
        inputs=("close_paise",),
        availability="close of the last session whose close is used",
        missing_when=(REASON_INSUFFICIENT_HISTORY,),
    ),
)

DEFINITIONS_BY_ID: Dict[str, FactorDefinition] = {d.factor_id: d for d in DEFINITIONS}
FACTOR_IDS: Tuple[str, ...] = tuple(d.factor_id for d in DEFINITIONS)


def descriptors_in_group(group: str) -> List[str]:
    return [d.factor_id for d in DEFINITIONS if d.group == group]

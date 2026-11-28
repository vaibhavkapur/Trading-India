"""Fixed-point units.

Money is integer paise (1 INR = 100 paise). Portfolio weights are integer parts-per-million
(``PPM`` = 100%). Rates are ``Decimal``. Floats are used only for dimensionless statistics.
"""

from __future__ import annotations

import hashlib
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Union

from factor_engine.errors import EngineError, ErrorCode

PPM = 1_000_000

Number = Union[str, int, Decimal]


def to_decimal(value: Number, what: str = "value") -> Decimal:
    if isinstance(value, float):
        raise EngineError(
            ErrorCode.INVALID_INPUT, f"{what}: binary floats are not accepted for exact quantities"
        )
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise EngineError(ErrorCode.INVALID_INPUT, f"{what}: not a decimal: {value!r}") from exc
    if not result.is_finite():
        raise EngineError(ErrorCode.INVALID_INPUT, f"{what}: not finite: {value!r}")
    return result


def inr_to_paise(amount: Number) -> int:
    """Exact INR -> paise conversion; rejects amounts with sub-paise precision."""
    paise = to_decimal(amount, "INR amount") * 100
    if paise != paise.to_integral_value():
        raise EngineError(
            ErrorCode.INVALID_INPUT, f"INR amount {amount!r} has more than two decimal places"
        )
    return int(paise)


def paise_to_inr(paise: int) -> str:
    """Render integer paise as an exact INR decimal string, e.g. ``-1234.05``."""
    sign = "-" if paise < 0 else ""
    whole, frac = divmod(abs(paise), 100)
    return f"{sign}{whole}.{frac:02d}"


def fraction_to_ppm(fraction: Number, what: str = "fraction") -> int:
    """Exact conversion of a fraction in [0, 1] to parts-per-million."""
    ppm = to_decimal(fraction, what) * PPM
    if ppm != ppm.to_integral_value():
        raise EngineError(
            ErrorCode.INVALID_INPUT, f"{what} {fraction!r} is finer than one part per million"
        )
    result = int(ppm)
    if not 0 <= result <= PPM:
        raise EngineError(ErrorCode.INVALID_INPUT, f"{what} {fraction!r} is outside [0, 1]")
    return result


def apply_rate_half_up(amount_paise: int, rate: Decimal) -> int:
    """``amount * rate`` rounded half-up to a whole paisa."""
    return int((Decimal(amount_paise) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def stable_id(prefix: str, *parts: object) -> str:
    """Deterministic identifier: the same logical inputs always yield the same ID."""
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:16]}"

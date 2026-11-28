"""Money as integer paise.

Amounts are never held as binary floats. Text is parsed with ``Decimal`` and
converted to a whole number of paise; anything that does not convert exactly
is rejected rather than rounded.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

PAISE_PER_RUPEE = 100
MAX_PAISE = 10**15  # ten lakh crore rupees: far above any order, far below int64

_MULTIPLIERS = {
    "": 1,
    "k": 1_000,
    "thousand": 1_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "l": 100_000,
    "crore": 10_000_000,
    "crores": 10_000_000,
    "cr": 10_000_000,
}


class MoneyError(ValueError):
    """Text that is not an exact, representable rupee amount."""


def rupees_to_paise(text: str, unit: str = "") -> int:
    """Convert a rupee figure such as ``"2,450.50"`` to paise.

    ``unit`` is an optional Indian magnitude word: ``lakh``, ``crore`` or ``k``.
    The result must be a whole, positive number of paise.
    """
    cleaned = text.replace(",", "").strip()
    multiplier = _MULTIPLIERS.get(unit.strip().lower())
    if multiplier is None:
        raise MoneyError(f"unknown unit {unit!r}")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise MoneyError(f"{text!r} is not a number") from exc
    if not value.is_finite():
        raise MoneyError(f"{text!r} is not a finite number")
    paise = value * multiplier * PAISE_PER_RUPEE
    if paise != paise.to_integral_value():
        raise MoneyError(f"{text!r} is not a whole number of paise")
    result = int(paise)
    if result <= 0 or result > MAX_PAISE:
        raise MoneyError(f"{text!r} is outside the supported range")
    return result


def format_inr(paise: int) -> str:
    """Render paise with Indian digit grouping: 1234567890 -> ``₹1,23,45,678.90``.

    Mirrors ``contract.FormatINR`` in the Go gate.
    """
    sign = "-" if paise < 0 else ""
    rupees, frac = divmod(abs(paise), PAISE_PER_RUPEE)
    digits = str(rupees)
    groups: list[str] = []
    if len(digits) > 3:
        groups.append(digits[-3:])
        digits = digits[:-3]
        while len(digits) > 2:
            groups.insert(0, digits[-2:])
            digits = digits[:-2]
    groups.insert(0, digits)
    return f"{sign}₹{','.join(groups)}.{frac:02d}"

"""Exact INR unit handling: Indian digit grouping, lakh/crore scales and missing values.

Everything here uses :class:`decimal.Decimal`. Floats are never accepted or produced, and a value
that is not present in the source is returned as ``None`` rather than coerced to zero.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from typing import Optional

SCALES: dict[str, Decimal] = {
    "unit": Decimal(1),
    "thousand": Decimal(1_000),
    "lakh": Decimal(100_000),
    "million": Decimal(1_000_000),
    "crore": Decimal(10_000_000),
    "billion": Decimal(1_000_000_000),
}

_SCALE_WORDS = {
    "thousand": "thousand",
    "thousands": "thousand",
    "lakh": "lakh",
    "lakhs": "lakh",
    "lac": "lakh",
    "lacs": "lakh",
    "million": "million",
    "millions": "million",
    "mn": "million",
    "crore": "crore",
    "crores": "crore",
    "cr": "crore",
    "billion": "billion",
    "billions": "billion",
    "bn": "billion",
}
_SCALE_ALT = "|".join(sorted(_SCALE_WORDS, key=len, reverse=True))
_INR = r"(?:₹|\brs\b\.?|\binr\b|\brupees?\b)"
_FOREIGN = re.compile(r"(?:US\$|\$|\busd\b|\beur\b|€|\bgbp\b|£|\bjpy\b|¥)", re.IGNORECASE)
_SCALED = re.compile(rf"{_INR}\s*(?:in\s+)?({_SCALE_ALT})\b\.?", re.IGNORECASE)
_SCALED_REVERSED = re.compile(rf"\b({_SCALE_ALT})\s+of\s+{_INR}", re.IGNORECASE)
_PLAIN_RUPEES = re.compile(rf"\bin\s+{_INR}(?!\s*(?:in\s+)?(?:{_SCALE_ALT})\b)", re.IGNORECASE)

_MISSING_TOKENS = {"", "-", "--", "–", "—", "na", "n.a.", "n.a", "n/a", "nm", "n.m.", "not available"}
# ASCII digits only: digits from other scripts are reported as unparseable rather than guessed at.
_INDIAN = re.compile(r"[0-9]{1,2}(?:,[0-9]{2})*,[0-9]{3}(?:\.[0-9]+)?")
_WESTERN = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
_PLAIN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class NumberFormatError(ValueError):
    """The cell holds text that is neither a recognised number nor a recognised blank."""


@dataclass(frozen=True)
class ParsedNumber:
    value: Decimal
    decimals: int  # digits after the decimal point as printed in the source


@dataclass(frozen=True)
class ScaleDetection:
    scale: Optional[str]
    problem: Optional[str] = None  # "unit_unknown" | "unit_ambiguous" | "unsupported_currency"


def detect_scale(text: str) -> ScaleDetection:
    """Find an explicit INR scale declaration such as ``(₹ in Lakhs)`` or ``Rs. Crore``.

    Returns no scale, with a reason, when the text has no declaration, declares two different
    scales, or names a non-INR currency. Callers must not assume a default.
    """
    if _FOREIGN.search(text):
        return ScaleDetection(None, "unsupported_currency")
    found = {_SCALE_WORDS[m.group(1).lower()] for m in _SCALED.finditer(text)}
    found |= {_SCALE_WORDS[m.group(1).lower()] for m in _SCALED_REVERSED.finditer(text)}
    if _PLAIN_RUPEES.search(text):
        found.add("unit")
    if len(found) == 1:
        return ScaleDetection(next(iter(found)))
    return ScaleDetection(None, "unit_ambiguous" if found else "unit_unknown")


def parse_number(text: str) -> Optional[ParsedNumber]:
    """Parse a printed number using Indian (``1,23,456.78``) or western digit grouping.

    ``None`` means the source left the value blank (``-``, ``NA``...). Parentheses and a leading
    minus sign both denote a negative value. Anything else raises :class:`NumberFormatError`.
    """
    cleaned = text.replace("\u00a0", " ").replace("\u2212", "-").strip()
    cleaned = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.rstrip("*#^†‡ ").strip()
    if cleaned.lower() in _MISSING_TOKENS:
        return None
    if cleaned.lower() == "nil":
        return ParsedNumber(Decimal(0), 0)
    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative, cleaned = True, cleaned[1:-1].strip()
    if cleaned.startswith("-"):
        if negative:
            raise NumberFormatError(f"conflicting negative markers in {text!r}")
        negative, cleaned = True, cleaned[1:].strip()
    if not (_INDIAN.fullmatch(cleaned) or _WESTERN.fullmatch(cleaned) or _PLAIN.fullmatch(cleaned)):
        raise NumberFormatError(f"unrecognised number {text!r}")
    digits = cleaned.replace(",", "")
    try:
        value = Decimal(digits)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the patterns above
        raise NumberFormatError(f"unrecognised number {text!r}") from exc
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    return ParsedNumber(-value if negative and value != 0 else value, decimals)


def to_base_units(value: Decimal, scale: str) -> Decimal:
    """Convert a reported amount to rupees exactly (for example lakh -> x 100,000).

    The multiplication runs with rounding trapped, so an inexact result raises instead of being
    silently rounded.
    """
    with localcontext() as context:
        context.prec = 60
        context.traps[Inexact] = True
        return normalize(value * SCALES[scale])


def precision_in_base_units(decimals: int, scale: str) -> Decimal:
    """Size, in rupees, of one unit in the last printed digit."""
    return normalize(SCALES[scale].scaleb(-decimals))


def normalize(value: Decimal) -> Decimal:
    """Canonical Decimal: no exponent, no trailing zeros, no negative zero."""
    if value == 0:
        return Decimal(0)
    return Decimal(format(value.normalize(), "f"))


def decimal_text(value: Decimal) -> str:
    return format(normalize(value), "f")


def consistent(a: Decimal, a_precision: Decimal, b: Decimal, b_precision: Decimal) -> bool:
    """True when two reported values agree once the coarser one's rounding is allowed for."""
    return abs(a - b) <= max(a_precision, b_precision) / 2


def format_inr(value: Decimal) -> str:
    """Render rupees with Indian digit grouping, e.g. ``12,34,56,78,000``."""
    text = decimal_text(abs(value))
    whole, _, fraction = text.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    rendered = whole + ("." + fraction if fraction else "")
    return ("-" if value < 0 else "") + rendered

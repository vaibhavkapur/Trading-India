"""ISO 6166 ISIN validation and synthetic ISIN generation with Luhn check digits."""

from __future__ import annotations

import re

ISIN_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def _expand_to_digits(body: str) -> str:
    """Convert letters A-Z to 10-35 per ISO 6166."""
    parts: list[str] = []
    for ch in body:
        if ch.isdigit():
            parts.append(ch)
        else:
            parts.append(str(ord(ch) - ord("A") + 10))
    return "".join(parts)


def compute_isin_check_digit(isin_body_11: str) -> str:
    """Compute the ISO 6166 Luhn check digit for an 11-character ISIN prefix."""
    normalized = isin_body_11.strip().upper()
    if len(normalized) != 11 or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}", normalized):
        raise ValueError(f"Invalid 11-char ISIN prefix: {isin_body_11!r}")

    digits = _expand_to_digits(normalized)
    # ISO 6166 Luhn: double every second digit starting from the rightmost digit of the 11-char body
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = int(ch)
        if idx % 2 == 0:
            val *= 2
            if val > 9:
                val = (val // 10) + (val % 10)
        total += val
    check = (10 - (total % 10)) % 10
    return str(check)


def is_valid_isin(isin: str | None) -> bool:
    """Return True iff the string is a structurally and checksum-valid ISO 6166 ISIN."""
    if not isin or not isinstance(isin, str):
        return False
    normalized = isin.strip().upper()
    if not ISIN_PATTERN.fullmatch(normalized):
        return False
    return compute_isin_check_digit(normalized[:11]) == normalized[11]


def normalize_isin(isin: str | None) -> str | None:
    """Return canonical uppercase ISIN if valid, else None."""
    if isin is None or not is_valid_isin(isin):
        return None
    return isin.strip().upper()


def make_synthetic_isin(prefix_11: str) -> str:
    """Create a valid synthetic ISIN (e.g., INE900SYN01 -> INE900SYN01<check>)."""
    return prefix_11.strip().upper() + compute_isin_check_digit(prefix_11)

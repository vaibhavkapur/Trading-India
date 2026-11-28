"""Reporting periods for Indian filings.

A period is identified by its duration and its end date (``quarter:2025-03-31``). Labels such as
``Q4 FY2024-25`` are a presentation convenience that assumes an April-March financial year; the
key never depends on that assumption because column headers state the end date explicitly.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from typing import Optional

KINDS = ("quarter", "half_year", "nine_months", "year")
_MONTHS_IN = {"quarter": 3, "half_year": 6, "nine_months": 9, "year": 12}
_MONTH_NAMES = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH_NAMES.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
_MONTH_ALT = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))

_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b")
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s-]+({_MONTH_ALT})\.?,?[\s-]+(\d{{4}})\b", re.I)
_MONTH_DAY = re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)

_KIND_PATTERNS = (
    ("half_year", re.compile(r"\b(?:half[\s-]*year|six\s+months|6\s+months)\b", re.I)),
    ("nine_months", re.compile(r"\b(?:nine\s+months|9\s+months)\b", re.I)),
    ("quarter", re.compile(r"\b(?:quarter|three\s+months|3\s+months)\b", re.I)),
    ("year", re.compile(r"\b(?:year|twelve\s+months|12\s+months)\b", re.I)),
)
_YEAR_TO_DATE = re.compile(r"\byear[\s-]+to[\s-]+date\b", re.I)

_KEY = re.compile(r"(quarter|half_year|nine_months|year):(\d{4})-(\d{2})-(\d{2})")
_LABEL = re.compile(r"(?:(Q[1-4]|H[12]|9M)\s*)?FY\s*(\d{4}|\d{2})(?:-(\d{2}))?", re.I)


class PeriodError(ValueError):
    pass


@dataclass(frozen=True)
class Period:
    kind: str
    end: date

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise PeriodError(f"unknown period kind {self.kind!r}")

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.end.isoformat()}"

    @property
    def start(self) -> date:
        months = _MONTHS_IN[self.kind]
        first_next = _add_months(date(self.end.year, self.end.month, 1), 1)
        return _add_months(first_next, -months)

    @property
    def label(self) -> str:
        """Human label assuming an April-March financial year; falls back to explicit dates."""
        end = self.end
        month_end = end.day == calendar.monthrange(end.year, end.month)[1]
        fy_end_year = end.year if end.month <= 3 else end.year + 1
        fy = f"FY{fy_end_year - 1}-{fy_end_year % 100:02d}"
        if month_end:
            if self.kind == "year" and end.month == 3:
                return fy
            if self.kind == "quarter" and end.month in (6, 9, 12, 3):
                quarter = {6: 1, 9: 2, 12: 3, 3: 4}[end.month]
                return f"Q{quarter} {fy}"
            if self.kind == "half_year" and end.month in (9, 3):
                return f"H{1 if end.month == 9 else 2} {fy}"
            if self.kind == "nine_months" and end.month == 12:
                return f"9M {fy}"
        return f"{self.kind.replace('_', ' ')} ended {end.isoformat()}"

    def prior_year(self) -> Period:
        """Same duration ending one year earlier (month-end aware, so 29 Feb maps to 28 Feb)."""
        year = self.end.year - 1
        last = calendar.monthrange(year, self.end.month)[1]
        was_month_end = self.end.day == calendar.monthrange(self.end.year, self.end.month)[1]
        return Period(
            self.kind, date(year, self.end.month, last if was_month_end else min(self.end.day, last))
        )


def _add_months(value: date, months: int) -> date:
    index = value.year * 12 + (value.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def parse_period(text: str) -> Period:
    """Accept a period key (``year:2025-03-31``) or an April-March label (``Q4 FY2024-25``)."""
    cleaned = " ".join(str(text).split())
    key = _KEY.fullmatch(cleaned)
    if key:
        try:
            return Period(key.group(1), date(int(key.group(2)), int(key.group(3)), int(key.group(4))))
        except ValueError as exc:
            raise PeriodError(f"invalid period date in {text!r}") from exc
    label = _LABEL.fullmatch(cleaned)
    if not label:
        raise PeriodError(f"unrecognised period {text!r}; use e.g. 'Q4 FY2024-25' or 'year:2025-03-31'")
    part, first, second = label.group(1), label.group(2), label.group(3)
    if second is not None:
        if len(first) != 4 or (int(first) + 1) % 100 != int(second):
            raise PeriodError(f"inconsistent financial year in {text!r}")
        end_year = int(first) + 1
    else:
        end_year = int(first) if len(first) == 4 else 2000 + int(first)
    start_year = end_year - 1
    part = (part or "FY").upper()
    table = {
        "FY": ("year", date(end_year, 3, 31)),
        "Q1": ("quarter", date(start_year, 6, 30)),
        "Q2": ("quarter", date(start_year, 9, 30)),
        "Q3": ("quarter", date(start_year, 12, 31)),
        "Q4": ("quarter", date(end_year, 3, 31)),
        "H1": ("half_year", date(start_year, 9, 30)),
        "H2": ("half_year", date(end_year, 3, 31)),
        "9M": ("nine_months", date(start_year, 12, 31)),
    }
    kind, end = table[part]
    return Period(kind, end)


def find_dates(text: str) -> list[date]:
    """All calendar dates printed in ``text``, in Indian day-first order for numeric forms."""
    found: list[tuple[int, date]] = []
    for match in _NUMERIC_DATE.finditer(text):
        found.append(
            (match.start(), _safe_date(int(match.group(3)), int(match.group(2)), int(match.group(1))))
        )
    for match in _DAY_MONTH.finditer(text):
        month = _MONTH_NAMES[match.group(2).lower()]
        found.append((match.start(), _safe_date(int(match.group(3)), month, int(match.group(1)))))
    for match in _MONTH_DAY.finditer(text):
        month = _MONTH_NAMES[match.group(1).lower()]
        found.append((match.start(), _safe_date(int(match.group(3)), month, int(match.group(2)))))
    unique: list[date] = []
    for _, value in sorted((pos, d) for pos, d in found if d is not None):
        if value not in unique:
            unique.append(value)
    return unique


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_column_header(text: str) -> tuple[Optional[Period], str]:
    """Read ``Quarter ended 31.03.2025 (Audited)`` into a period and an audit status.

    The period is ``None`` unless the header states exactly one duration and exactly one end date;
    cumulative "year to date" columns are deliberately not interpreted.
    """
    lowered = text.lower()
    if "unaudited" in lowered or "un-audited" in lowered:
        audit = "unaudited"
    elif "audited" in lowered:
        audit = "audited"
    elif "reviewed" in lowered:
        audit = "reviewed"
    else:
        audit = "unknown"
    if _YEAR_TO_DATE.search(text):
        return None, audit
    kinds = [kind for kind, pattern in _KIND_PATTERNS if pattern.search(text)]
    if "half_year" in kinds and "year" in kinds:
        kinds.remove("year")  # "half year" also matches the bare word "year"
    dates = find_dates(text)
    if len(kinds) != 1 or len(dates) != 1:
        return None, audit
    return Period(kinds[0], dates[0]), audit

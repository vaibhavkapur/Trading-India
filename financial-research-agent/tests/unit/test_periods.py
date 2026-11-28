from datetime import date

import pytest

from research_agent.domain.periods import Period, PeriodError, parse_column_header, parse_period


@pytest.mark.parametrize(
    ("text", "key", "label"),
    [
        ("Q4 FY2024-25", "quarter:2025-03-31", "Q4 FY2024-25"),
        ("Q1 FY26", "quarter:2025-06-30", "Q1 FY2025-26"),
        ("q2 fy2024-25", "quarter:2024-09-30", "Q2 FY2024-25"),
        ("Q3 FY2025", "quarter:2024-12-31", "Q3 FY2024-25"),
        ("H1 FY2025-26", "half_year:2025-09-30", "H1 FY2025-26"),
        ("9M FY2024-25", "nine_months:2024-12-31", "9M FY2024-25"),
        ("FY25", "year:2025-03-31", "FY2024-25"),
        ("FY2024-25", "year:2025-03-31", "FY2024-25"),
        ("year:2025-03-31", "year:2025-03-31", "FY2024-25"),
        ("quarter:2025-03-31", "quarter:2025-03-31", "Q4 FY2024-25"),
    ],
)
def test_parse_period(text: str, key: str, label: str) -> None:
    period = parse_period(text)
    assert period.key == key
    assert period.label == label
    assert parse_period(period.key) == period


@pytest.mark.parametrize(
    "text", ["", "garbage", "Q5 FY25", "FY2024-26", "quarter:2025-02-30", "2025-03-31", "Q4"]
)
def test_unrecognised_periods_are_rejected(text: str) -> None:
    with pytest.raises(PeriodError):
        parse_period(text)


def test_period_start_and_prior_year() -> None:
    quarter = Period("quarter", date(2025, 3, 31))
    assert quarter.start == date(2025, 1, 1)
    assert quarter.prior_year() == Period("quarter", date(2024, 3, 31))
    year = Period("year", date(2025, 3, 31))
    assert year.start == date(2024, 4, 1)
    # a leap-day period end maps to the last day of February in the prior year
    assert Period("quarter", date(2024, 2, 29)).prior_year() == Period("quarter", date(2023, 2, 28))


@pytest.mark.parametrize(
    ("header", "key", "audit"),
    [
        ("Quarter ended 31.03.2025 (Audited)", "quarter:2025-03-31", "audited"),
        ("Quarter ended 30.06.2025 (Unaudited)", "quarter:2025-06-30", "unaudited"),
        ("Year ended March 31, 2025", "year:2025-03-31", "unknown"),
        ("Half year ended 30 September 2024", "half_year:2024-09-30", "unknown"),
        ("Nine months ended 31-12-2024", "nine_months:2024-12-31", "unknown"),
    ],
)
def test_column_headers(header: str, key: str, audit: str) -> None:
    period, status = parse_column_header(header)
    assert period is not None
    assert period.key == key
    assert status == audit


@pytest.mark.parametrize(
    "header",
    [
        "Particulars",
        "31.03.2025",  # a date without a duration is not a period
        "Quarter ended",  # a duration without a date is not a period
        "Quarter ended 31.03.2025 and 31.12.2024",  # two dates: ambiguous
        "Year to date 31.12.2024",  # duration depends on the financial year start
        "Quarter ended 31.02.2025",  # impossible date
    ],
)
def test_ambiguous_column_headers_yield_no_period(header: str) -> None:
    period, _ = parse_column_header(header)
    assert period is None

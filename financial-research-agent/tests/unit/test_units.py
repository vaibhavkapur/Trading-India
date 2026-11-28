from decimal import Decimal

import pytest

from research_agent.domain.units import (
    NumberFormatError,
    consistent,
    decimal_text,
    detect_scale,
    format_inr,
    parse_number,
    precision_in_base_units,
    to_base_units,
)


@pytest.mark.parametrize(
    ("reported", "scale", "rupees"),
    [
        ("1", "lakh", "100000"),
        ("1", "crore", "10000000"),
        ("1,32,210.85", "lakh", "13221085000"),
        ("5,116.1", "crore", "51161000000"),
        ("0.01", "lakh", "1000"),
        ("0.01", "crore", "100000"),
        ("(412.60)", "lakh", "-41260000"),
        ("12.5", "thousand", "12500"),
        ("3.25", "million", "3250000"),
        ("1.5", "billion", "1500000000"),
        ("44.39", "unit", "44.39"),
        ("99,99,99,999.99", "crore", "9999999999900000"),
    ],
)
def test_conversion_to_rupees_is_exact(reported: str, scale: str, rupees: str) -> None:
    parsed = parse_number(reported)
    assert parsed is not None
    assert to_base_units(parsed.value, scale) == Decimal(rupees)
    assert decimal_text(to_base_units(parsed.value, scale)) == rupees


def test_one_crore_is_exactly_one_hundred_lakh() -> None:
    assert to_base_units(Decimal(1), "crore") == to_base_units(Decimal(100), "lakh")
    assert to_base_units(Decimal("0.1"), "crore") == to_base_units(Decimal(10), "lakh")


def test_conversion_never_goes_through_binary_floats() -> None:
    # 0.1 + 0.2 lakh is exactly 30,000 rupees; in binary floating point it is not.
    total = to_base_units(Decimal("0.1"), "lakh") + to_base_units(Decimal("0.2"), "lakh")
    assert total == Decimal(30000)
    assert (0.1 + 0.2) * 100000 != 30000


@pytest.mark.parametrize(
    ("text", "value", "decimals"),
    [
        ("1,23,456.78", "123456.78", 2),
        ("1,234,567", "1234567", 0),
        ("(1,234.50)", "-1234.50", 2),
        ("-1,234.50", "-1234.50", 2),
        ("\u22121,234.50", "-1234.50", 2),
        ("₹ 2.50", "2.50", 2),
        ("12.50*", "12.50", 2),
        ("Nil", "0", 0),
        ("0.00", "0.00", 2),
    ],
)
def test_parse_number(text: str, value: str, decimals: int) -> None:
    parsed = parse_number(text)
    assert parsed is not None
    assert parsed.value == Decimal(value)
    assert parsed.decimals == decimals


@pytest.mark.parametrize("text", ["", "-", "--", "—", "NA", "N.A.", "n/a", "  "])
def test_blank_cells_are_missing_not_zero(text: str) -> None:
    assert parse_number(text) is None


@pytest.mark.parametrize("text", ["12,34", "1.2.3", "abc", "1,2345", "12 34", "(-5.0)", "1e5", "0x10", "١٢٣"])
def test_malformed_numbers_are_rejected(text: str) -> None:
    with pytest.raises(NumberFormatError):
        parse_number(text)


def test_negative_zero_is_normalised() -> None:
    parsed = parse_number("(0.00)")
    assert parsed is not None
    assert not parsed.value.is_signed()


@pytest.mark.parametrize(
    ("text", "scale"),
    [
        ("(₹ in Lakhs)", "lakh"),
        ("Rs. in Crore", "crore"),
        ("Rs in Crores, except per share data", "crore"),
        ("INR million", "million"),
        ("Crores of Rupees", "crore"),
        ("(in ₹)", "unit"),
        ("Amounts in rupees lakhs", "lakh"),
    ],
)
def test_scale_declarations(text: str, scale: str) -> None:
    assert detect_scale(text).scale == scale


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("All amounts as reported", "unit_unknown"),
        ("lakhs", "unit_unknown"),  # a scale word without a currency is not a declaration
        ("₹ in lakhs for FY25 and ₹ in crore for FY24", "unit_ambiguous"),
        ("US$ million", "unsupported_currency"),
        ("EUR in lakhs", "unsupported_currency"),
    ],
)
def test_scale_is_never_assumed(text: str, problem: str) -> None:
    detection = detect_scale(text)
    assert detection.scale is None
    assert detection.problem == problem


def test_precision_and_consistency() -> None:
    lakh_2dp = precision_in_base_units(2, "lakh")
    crore_1dp = precision_in_base_units(1, "crore")
    assert lakh_2dp == Decimal(1000)
    assert crore_1dp == Decimal(1000000)
    filing = to_base_units(Decimal("511608.03"), "lakh")
    deck = to_base_units(Decimal("5116.1"), "crore")
    assert consistent(filing, lakh_2dp, deck, crore_1dp)
    # exactly half a unit of the coarser figure still agrees; anything beyond does not
    assert consistent(Decimal(500000), Decimal(1), Decimal(0), crore_1dp)
    assert not consistent(Decimal(500001), Decimal(1), Decimal(0), crore_1dp)
    assert not consistent(Decimal(100), Decimal(1), Decimal(101), Decimal(1))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("0", "0"),
        ("999", "999"),
        ("1000", "1,000"),
        ("100000", "1,00,000"),
        ("10000000", "1,00,00,000"),
        ("51160803000", "51,16,08,03,000"),
        ("-1234567.5", "-12,34,567.5"),
        ("44.39", "44.39"),
    ],
)
def test_format_inr_uses_indian_grouping(value: str, text: str) -> None:
    assert format_inr(Decimal(value)) == text

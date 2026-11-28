from __future__ import annotations

import pytest

from atp_india.domain.money import MoneyError, format_inr, rupees_to_paise
from atp_india.domain.parsing import MAX_CANDIDATES, parse


@pytest.mark.parametrize(
    ("text", "unit", "paise"),
    [
        ("2450.50", "", 245050),
        ("2,450.5", "", 245050),
        ("0.05", "", 5),
        ("1", "lakh", 10_000_000),
        ("1.5", "lakh", 15_000_000),
        ("2", "crore", 2_000_000_000),
        ("50", "k", 5_000_000),
        ("1,00,000", "", 10_000_000),
    ],
)
def test_rupees_to_paise_is_exact(text: str, unit: str, paise: int) -> None:
    assert rupees_to_paise(text, unit) == paise


@pytest.mark.parametrize(
    "text", ["2450.505", "0.001", "abc", "", "0", "-5", "NaN", "Infinity", "1e400", "99999999999999999"]
)
def test_rupees_to_paise_refuses_inexact_or_out_of_range(text: str) -> None:
    with pytest.raises(MoneyError):
        rupees_to_paise(text)


def test_rupees_to_paise_refuses_unknown_unit() -> None:
    with pytest.raises(MoneyError):
        rupees_to_paise("5", "million")


@pytest.mark.parametrize(
    ("paise", "text"),
    [
        (0, "₹0.00"),
        (5, "₹0.05"),
        (245050, "₹2,450.50"),
        (10_000_000, "₹1,00,000.00"),
        (1_234_567_890, "₹1,23,45,678.90"),
        (-245050, "-₹2,450.50"),
        (99_999, "₹999.99"),
        (100_000, "₹1,000.00"),
    ],
)
def test_format_inr_uses_indian_grouping(paise: int, text: str) -> None:
    assert format_inr(paise) == text


def test_reads_a_plain_order() -> None:
    r = parse("Buy 10 shares of MERUBANK on NSE for delivery at Rs 2,450.50")
    assert r.sides == {"BUY"}
    assert not r.negated
    assert r.quantities == (10,)
    assert r.limit_prices_paise == (245050,)
    assert r.amounts_paise == ()
    assert r.exchanges == {"NSE"}
    assert r.products == {"CNC"}
    assert r.candidates == ("MERUBANK",)
    assert r.unsupported == ()


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("buy ₹50,000 of MERUSTEEL", 5_000_000),
        ("invest Rs. 1.5 lakh in MERUSTEEL", 15_000_000),
        ("buy MERUSTEEL worth 50000 rupees", 5_000_000),
        ("buy 10k worth of MERUSTEEL", 1_000_000),
        ("buy INR 2 crore of MERUSTEEL", 2_000_000_000),
        ("buy 1,00,000 rupees of MERUSTEEL", 10_000_000),
    ],
)
def test_reads_rupee_amounts(text: str, amount: int) -> None:
    r = parse(text)
    assert r.amounts_paise == (amount,)
    assert r.quantities == ()
    assert r.limit_prices_paise == ()


@pytest.mark.parametrize(
    ("text", "limit"),
    [
        ("sell 5 MERUBANK at 2450", 245_000),
        ("sell 5 MERUBANK @ 2450.5", 245_050),
        ("sell 5 MERUBANK limit 2450", 245_000),
        ("sell 5 MERUBANK at a limit price of ₹2,450", 245_000),
        ("sell 5 MERUBANK, price is 2450", 245_000),
    ],
)
def test_reads_limit_prices(text: str, limit: int) -> None:
    r = parse(text)
    assert r.limit_prices_paise == (limit,)
    assert r.quantities == (5,)


def test_a_number_without_a_cue_is_not_assumed_to_be_a_price() -> None:
    r = parse("buy 10 MERUBANK for 2450")
    assert r.quantities == (10, 2450)  # two candidates: the caller must ask
    assert r.limit_prices_paise == ()


@pytest.mark.parametrize(
    ("text", "unsupported", "quantities"),
    [
        ("buy ten MERUBANK", (), ()),  # number words are not interpreted
        ("buy 10.5 shares of MERUBANK", ("the quantity '10.5'",), ()),
        ("buy 50% MERUBANK", ("percentages",), ()),
        ("buy -10 MERUBANK", ("the number '-10'",), ()),
        ("buy 2 lots of MERUBANK", ("lots",), ()),
        ("sell all my MERUBANK", ("all",), ()),
        ("buy 10shares MERUBANK", ("the token '10shares'",), ()),
        ("buy 1,0,0 MERUBANK", ("the number '1,0,0'",), ()),
        # The quantity is read; the unsupported order style is what stops the request.
        ("buy 10 MERUBANK at market", ("market orders",), (10,)),
        ("short 10 MERUBANK", ("short selling",), (10,)),
    ],
)
def test_reports_what_it_will_not_interpret(
    text: str, unsupported: tuple[str, ...], quantities: tuple[int, ...]
) -> None:
    r = parse(text)
    assert r.unsupported == unsupported
    assert r.quantities == quantities


@pytest.mark.parametrize(
    ("text", "sides", "negated"),
    [
        ("buy 10 MERUBANK", {"BUY"}, False),
        ("please purchase 10 MERUBANK", {"BUY"}, False),
        ("exit 10 MERUBANK", {"SELL"}, False),
        ("don't buy 10 MERUBANK", {"BUY"}, True),
        ("do not sell MERUBANK", {"SELL"}, True),
        ("never ever buy MERUBANK", {"BUY"}, True),
        ("sell 5 MERUBANK and buy 5 MERUSTEEL", {"BUY", "SELL"}, False),
        ("what is MERUBANK trading at", set(), False),
        ("buyback news for MERUBANK", set(), False),
    ],
)
def test_reads_sides_and_negation(text: str, sides: set[str], negated: bool) -> None:
    r = parse(text)
    assert r.sides == sides
    assert r.negated is negated


def test_reads_explicit_keys_and_keeps_them_out_of_candidates() -> None:
    r = parse("sell 5 nse:merubank and BSE:MERUSTEEL cnc")
    assert r.instrument_keys == ("NSE:MERUBANK", "BSE:MERUSTEEL")
    assert r.candidates == ()


def test_candidates_are_phrases_then_words_with_tickers_first() -> None:
    r = parse("kindly buy 5 Meru Steel or maybe NILAINFO")
    assert r.candidates[0] == "NILAINFO"
    assert "Meru Steel" in r.candidates
    assert {"Meru", "Steel"} <= set(r.candidates)


def test_candidates_are_bounded_and_prose_cannot_crowd_out_a_ticker() -> None:
    prose = " ".join(f"word{chr(97 + i)}" for i in range(20))
    r = parse(f"buy 10 {prose} MERUBANK")
    assert len(r.candidates) <= MAX_CANDIDATES
    assert r.candidates[0] == "MERUBANK"


def test_possessive_is_stripped_from_a_candidate() -> None:
    assert parse("sell 5 of Merubank's shares").candidates == ("Merubank",)


def test_contains_phrase_matches_whole_tokens_only() -> None:
    r = parse("buy 10 Meru Steel on NSE")
    assert r.contains_phrase("meru steel")
    assert r.contains_phrase("MERU")
    assert not r.contains_phrase("MER")
    assert not r.contains_phrase("Steel Meru")
    assert not r.contains_phrase("")


@pytest.mark.parametrize(
    "text", ["", "   ", "🙂🙂", "@@@@", "₹", "1" * 500, "a:b:c:d", "\x00\x01", "buy " * 250]
)
def test_never_raises_on_odd_input(text: str) -> None:
    parse(text)  # must not raise


def test_parsing_is_deterministic() -> None:
    text = "Buy 10 shares of MERUBANK on NSE for delivery at 2450.50"
    assert parse(text) == parse(text)

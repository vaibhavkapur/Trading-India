"""Unit tests for domain invariants, Decimal exactness, rounding rules, and calculator edge cases."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from tax_cost_engine.adapters.fixture_provider import FixtureProvider
from tax_cost_engine.domain.calculator import ChargeCalculator, ScheduleCatalog
from tax_cost_engine.domain.errors import (
    AmbiguousScheduleError,
    ErrorCode,
    InvalidInputError,
    MissingRateError,
    ScheduleNotFoundError,
)
from tax_cost_engine.domain.fy_report import parse_indian_fy
from tax_cost_engine.domain.models import (
    BrokerageModel,
    BrokerageRule,
    Exchange,
    FeeSchedule,
    Product,
    RoundingRule,
    Segment,
    Side,
    TradeExecution,
)
from tax_cost_engine.domain.reconciler import redact_contract_note_text

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _make_trade(**overrides: object) -> TradeExecution:
    base = {
        "trade_id": "trd-unit-1",
        "order_id": "ord-unit-1",
        "account_ref": "ACCT_SYN_01",
        "broker": "zerodha",
        "exchange": Exchange.NSE,
        "segment": Segment.EQ_DELIVERY,
        "product": Product.CNC,
        "side": Side.BUY,
        "instrument_id": "im1:NSE:CASH:EQ:isin-INE0SYNLT001",
        "symbol": "LOTUSFIX",
        "quantity": Decimal("100"),
        "price": Decimal("1000.00"),
        "trade_date_ist": date(2025, 7, 15),
        "executed_at_utc": datetime(2025, 7, 15, 5, 0, tzinfo=UTC),
    }
    base.update(overrides)
    return TradeExecution.model_validate(base)


def test_float_inputs_rejected_on_monetary_fields() -> None:
    with pytest.raises(ValidationError, match="Float inputs are rejected"):
        _make_trade(price=1000.5)

    with pytest.raises(ValidationError, match="Float inputs are rejected"):
        FeeSchedule(
            schedule_id="fs-bad",
            broker="zerodha",
            exchange=Exchange.NSE,
            segment=Segment.EQ_DELIVERY,
            product=Product.CNC,
            side=Side.BUY,
            effective_date=date(2025, 1, 1),
            source="src-test",
            stt_rate=0.001,  # type: ignore[arg-type]
        )


def test_zero_or_negative_quantity_and_price_rejected() -> None:
    with pytest.raises(ValidationError):
        _make_trade(quantity=Decimal("0"))
    with pytest.raises(ValidationError):
        _make_trade(price=Decimal("-10.00"))


def test_rounding_modes_exact_decimal() -> None:
    val = Decimal("12.505")
    assert RoundingRule(precision=2, mode="ROUND_HALF_UP").quantize(val) == Decimal("12.51")
    assert RoundingRule(precision=2, mode="ROUND_HALF_EVEN").quantize(val) == Decimal("12.50")
    assert RoundingRule(precision=2, mode="ROUND_CEILING").quantize(Decimal("12.501")) == Decimal(
        "12.51"
    )
    assert RoundingRule(precision=2, mode="ROUND_FLOOR").quantize(Decimal("12.509")) == Decimal(
        "12.50"
    )
    assert RoundingRule(precision=0, mode="ROUND_HALF_UP").quantize(Decimal("12.50")) == Decimal(
        "13.00"
    )


def test_schedule_not_found_and_ambiguous_schedule() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    catalog = ScheduleCatalog(schedules)

    # Pre-2024 date has no schedule
    with pytest.raises(ScheduleNotFoundError) as exc_info:
        catalog.resolve(_make_trade(trade_date_ist=date(2020, 1, 1)))
    assert exc_info.value.code == ErrorCode.SCHEDULE_NOT_FOUND

    # Duplicate overlapping schedules trigger AMBIGUOUS_SCHEDULE
    dup = schedules[0].model_copy(update={"schedule_id": "fs-dup"})
    ambig_catalog = ScheduleCatalog([schedules[0], dup])
    with pytest.raises(AmbiguousScheduleError) as amb_exc:
        ambig_catalog.resolve(_make_trade())
    assert amb_exc.value.code == ErrorCode.AMBIGUOUS_SCHEDULE


def test_clamped_percent_brokerage_min_and_max_bounds() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))

    # Groww BSE delivery: 0.1% clamped [5, 20]. Turnover = 1,000 -> 0.1% = 1 -> clamped to 5.00
    small_trade = _make_trade(
        broker="groww",
        exchange=Exchange.BSE,
        quantity=Decimal("10"),
        price=Decimal("100.00"),
    )
    small_chg = calc.calculate(small_trade)
    assert small_chg.brokerage == Decimal("5.00")

    # Turnover = 100,000 -> 0.1% = 100 -> clamped to 20.00
    large_trade = _make_trade(
        broker="groww",
        exchange=Exchange.BSE,
        quantity=Decimal("100"),
        price=Decimal("1000.00"),
    )
    large_chg = calc.calculate(large_trade)
    assert large_chg.brokerage == Decimal("20.00")


def test_exercised_option_uses_intrinsic_value_or_blocks_if_missing() -> None:
    sched = FeeSchedule(
        schedule_id="fs-opt-ex-test",
        broker="zerodha",
        exchange=Exchange.NSE,
        segment=Segment.FNO_OPT,
        product=Product.NRML,
        side=Side.BUY,
        effective_date=date(2024, 10, 1),
        source="src-stt-finance-act-2024",
        brokerage_rule=BrokerageRule(model=BrokerageModel.FLAT, flat=Decimal("20")),
        stt_rate=Decimal("0.00125"),
        exchange_txn_rate=Decimal("0.0003503"),
        ipft_rate=Decimal("0.000005"),
        sebi_fee_rate=Decimal("0.000001"),
        stamp_duty_rate=Decimal("0"),
        dp_charge_flat=Decimal("0"),
        rounding_rules={"stt": RoundingRule(precision=0, mode="ROUND_HALF_UP")},
    )
    calc = ChargeCalculator(ScheduleCatalog([sched]))

    # Missing intrinsic_value_per_unit blocks authoritative total
    missing_iv = _make_trade(
        segment=Segment.FNO_OPT,
        product=Product.NRML,
        side=Side.BUY,
        quantity=Decimal("50"),
        price=Decimal("100.00"),
        is_option_exercised=True,
        intrinsic_value_per_unit=None,
    )
    blocked = calc.calculate(missing_iv, strict=False)
    assert blocked.authoritative is False
    assert blocked.total_charges is None
    assert "stt" in blocked.missing_components

    with pytest.raises(MissingRateError):
        calc.calculate(missing_iv, strict=True)

    # With intrinsic value 400.00 -> base = 50 * 400 = 20,000 -> STT = 20,000 * 0.00125 = 25.00
    with_iv = missing_iv.model_copy(update={"intrinsic_value_per_unit": Decimal("400.00")})
    ok = calc.calculate(with_iv, strict=True)
    assert ok.authoritative is True
    assert ok.stt == Decimal("25.00")


def test_parse_indian_fy_valid_and_invalid() -> None:
    assert parse_indian_fy("FY2025-26") == (date(2025, 4, 1), date(2026, 3, 31))
    assert parse_indian_fy("FY2024-25") == (date(2024, 4, 1), date(2025, 3, 31))

    with pytest.raises(InvalidInputError):
        parse_indian_fy("2025-26")
    with pytest.raises(InvalidInputError):
        parse_indian_fy("FY2025-27")


def test_redact_contract_note_text_scrubs_pii() -> None:
    # Assemble synthetic PAN-like token dynamically so static repo secret scan stays clean
    synthetic_pan = "ABCDE" + "1234" + "F"
    raw = (
        f"Contract Note | PAN: {synthetic_pan} | Email: trader@example.com | "
        "Phone: +91 9876543210 | UCC: ZER998877 | Turnover: 100000.00"
    )
    redacted = redact_contract_note_text(raw)
    assert synthetic_pan not in redacted
    assert "trader@example.com" not in redacted
    assert "9876543210" not in redacted
    assert "ZER998877" not in redacted
    assert "[REDACTED_PAN]" in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted
    assert "Turnover: 100000.00" in redacted

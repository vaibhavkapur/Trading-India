from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

import pytest

from equity_backtest.domain.contracts import ChargeBreakdown, Fill, FillPolicy, Side
from equity_backtest.domain.ledger import LedgerKind, Portfolio
from equity_backtest.domain.metrics import (
    compare_to_benchmark,
    max_drawdown,
    performance,
    simple_returns,
)
from equity_backtest.errors import BacktestError, ErrorCode
from helpers import A, B, P, calendar, d

CAL = calendar()


def _portfolio(cash=100_000) -> Portfolio:
    return Portfolio(P(cash), CAL.open_utc(d(1)) - timedelta(minutes=15), d(1))


def _fill(number, side, shares, price, day=None, charges=0, instrument_id=A) -> Fill:
    day = day or d(2)
    return Fill(
        fill_id=f"F{number}",
        order_id=f"O{number}",
        instrument_id=instrument_id,
        side=side,
        qty=shares,
        price_e4=P(price),
        reference_price_e4=P(price),
        charges=ChargeBreakdown(schedule_id="TEST", stt_e4=P(charges)),
        session_date=day,
        filled_at=CAL.open_utc(day),
        fill_policy=FillPolicy.NEXT_OPEN,
        bar_id=f"{instrument_id}|{day.isoformat()}|r0",
    )


# -- ledger -------------------------------------------------------------------------


def test_balances_are_the_sum_of_ledger_entries():
    portfolio = _portfolio()
    fills = [
        _fill(1, Side.BUY, 100, 200, charges=20),
        _fill(2, Side.BUY, 50, 100, instrument_id=B),
        _fill(3, Side.SELL, 40, 250, d(3), charges=10),
    ]
    for fill in fills:
        portfolio.apply_fill(fill)

    assert portfolio.cash_e4 == P(100_000 - 20_000 - 20 - 5_000 + 10_000 - 10)
    assert portfolio.held() == {A: 60, B: 50}
    assert portfolio.charges_e4 == P(30)
    assert [entry.seq for entry in portfolio.entries] == list(range(1, 7))
    report = portfolio.reconcile(fills)
    assert report["reconciled"] is True
    assert report["ledger_entries"] == 6


def test_realized_pnl_uses_average_cost_and_leaves_the_rest_of_the_basis_in_place():
    portfolio = _portfolio()
    portfolio.apply_fill(_fill(1, Side.BUY, 100, 100))
    portfolio.apply_fill(_fill(2, Side.BUY, 100, 200, d(3)))  # average cost 150
    portfolio.apply_fill(_fill(3, Side.SELL, 50, 180, d(4)))

    assert portfolio.realized_pnl_e4 == P(50 * 30)
    assert portfolio.positions[A].cost_basis_e4 == P(150 * 150)
    portfolio.mark(A, P(170))
    assert portfolio.unrealized_pnl_e4() == P(150 * 20)
    assert portfolio.equity_e4() == P(100_000 + 1_500 + 3_000)


def test_a_fill_that_would_overdraw_cash_or_oversell_is_refused():
    portfolio = _portfolio(cash=1_000)
    with pytest.raises(BacktestError) as caught:
        portfolio.apply_fill(_fill(1, Side.BUY, 10, 100, charges=1))
    assert caught.value.code is ErrorCode.RECONCILIATION_FAILED

    portfolio.apply_fill(_fill(2, Side.BUY, 5, 100))
    with pytest.raises(BacktestError) as caught:
        portfolio.apply_fill(_fill(3, Side.SELL, 6, 100))
    assert caught.value.code is ErrorCode.RECONCILIATION_FAILED


def test_reconciliation_fails_when_a_balance_is_changed_behind_the_ledgers_back():
    portfolio = _portfolio()
    fill = _fill(1, Side.BUY, 10, 100)
    portfolio.apply_fill(fill)
    portfolio.cash_e4 += 1

    with pytest.raises(BacktestError) as caught:
        portfolio.reconcile([fill])
    assert caught.value.code is ErrorCode.RECONCILIATION_FAILED


def test_reconciliation_fails_when_a_fill_is_missing_from_the_ledger():
    portfolio = _portfolio()
    recorded = _fill(1, Side.BUY, 10, 100)
    portfolio.apply_fill(recorded)

    with pytest.raises(BacktestError) as caught:
        portfolio.reconcile([recorded, _fill(2, Side.BUY, 10, 100)])
    assert caught.value.code is ErrorCode.RECONCILIATION_FAILED


def test_a_dividend_is_a_receivable_from_the_ex_date_and_cash_from_the_pay_date():
    portfolio = _portfolio()
    portfolio.apply_fill(_fill(1, Side.BUY, 100, 100))
    portfolio.mark(A, P(100))
    ts = CAL.open_utc(d(3))

    assert portfolio.accrue_dividend(A, P("2.50"), d(5), ts, d(3), "DIV") == P(250)
    assert (portfolio.cash_e4, portfolio.receivable_e4) == (P(90_000), P(250))
    assert portfolio.equity_e4() == P(100_250)  # counted once, as a receivable

    assert portfolio.pay_due_dividends(CAL.open_utc(d(4)), d(4)) == 0
    assert portfolio.pay_due_dividends(CAL.open_utc(d(5)), d(5)) == P(250)
    assert (portfolio.cash_e4, portfolio.receivable_e4) == (P(90_250), 0)
    assert portfolio.equity_e4() == P(100_250)
    kinds = [entry.kind for entry in portfolio.entries]
    assert kinds[-2:] == [LedgerKind.DIVIDEND_ACCRUAL, LedgerKind.DIVIDEND_PAYMENT]
    assert portfolio.dividends_e4 == P(250)


def test_no_dividend_without_a_position():
    portfolio = _portfolio()
    assert portfolio.accrue_dividend(A, P(5), d(5), CAL.open_utc(d(3)), d(3), "DIV") == 0
    assert len(portfolio.entries) == 1


# -- metrics ------------------------------------------------------------------------


def test_total_return_and_drawdown_on_a_series_worked_by_hand():
    sessions = [d(1), d(2), d(3), d(4)]
    equity = [P(110), P(99), P(121), P(121)]
    stats = performance(equity, sessions, P(100), 252, Fraction(0))

    assert stats["sessions"] == 4
    assert stats["total_return"] == 0.21
    assert stats["max_drawdown"] == 0.1  # 110 -> 99
    assert stats["max_drawdown_peak"] == "2024-01-01"
    assert stats["max_drawdown_trough"] == "2024-01-02"
    assert stats["best_session_return"] == pytest.approx(121 / 99 - 1)
    assert stats["worst_session_return"] == -0.1
    assert stats["final_equity_e4"] == P(121)


def test_sharpe_matches_its_definition():
    sessions = [d(1), d(2), d(3), d(4)]
    equity = [P(101), P(100), P(102), P(103)]
    stats = performance(equity, sessions, P(100), 252, Fraction(0))

    returns = simple_returns([P(100), *equity])
    mean = sum(returns) / 4
    stdev = (sum((r - mean) ** 2 for r in returns) / 3) ** 0.5
    assert stats["sharpe"] == pytest.approx(mean / stdev * 252**0.5, abs=1e-9)
    assert stats["annualised_volatility"] == pytest.approx(stdev * 252**0.5, abs=1e-9)


def test_statistics_that_cannot_be_computed_are_none_not_zero():
    flat = performance([P(100), P(100)], [d(1), d(2)], P(100), 252, Fraction(0))
    assert flat["total_return"] == 0.0
    assert flat["sharpe"] is None  # no variation, so no ratio
    assert flat["sortino"] is None
    assert flat["annualised_volatility"] is None
    assert flat["max_drawdown_peak"] is None

    single = performance([P(101)], [d(1)], P(100), 252, Fraction(0))
    assert single["sharpe"] is None

    empty = performance([], [], P(100), 252, Fraction(0))
    assert empty["sessions"] == 0 and empty["total_return"] is None


def test_drawdown_of_a_series_that_only_rises_is_zero():
    assert max_drawdown([1, 2, 3], ["a", "b", "c"])["max_drawdown"] == 0.0


def test_a_strategy_that_is_the_benchmark_has_no_excess_and_a_beta_of_one():
    sessions = [d(1), d(2), d(3), d(4)]
    levels = {d(1): P(1010), d(2): P(1000), d(3): P(1020), d(4): P(1030)}
    equity = [P(101), P(100), P(102), P(103)]
    comparison = compare_to_benchmark(equity, sessions, P(100), levels, P(1000), 252)

    assert comparison["available"] is True
    assert comparison["strategy_return"] == comparison["benchmark_return"] == 0.03
    assert comparison["excess_return"] == 0.0
    assert comparison["beta"] == pytest.approx(1.0)
    assert comparison["correlation"] == pytest.approx(1.0)
    assert comparison["tracking_error"] is None  # no active return at all
    assert comparison["paired_returns"] == 4


def test_without_a_prior_benchmark_level_both_sides_are_measured_from_the_first_session():
    sessions = [d(1), d(2), d(3)]
    levels = {d(1): P(1000), d(2): P(1100), d(3): P(1100)}
    equity = [P(100), P(105), P(110)]
    comparison = compare_to_benchmark(equity, sessions, P(90), levels, None, 252)

    # From the close of the first session: strategy 100 -> 110, benchmark 1000 -> 1100.
    assert comparison["strategy_return"] == comparison["benchmark_return"] == 0.1
    assert "first session with a level" in comparison["basis"]


def test_a_benchmark_with_too_little_overlap_is_unavailable_with_a_reason():
    comparison = compare_to_benchmark(
        [P(100), P(101)], [d(1), d(2)], P(100), {d(1): P(1000)}, None, 252
    )
    assert comparison["available"] is False
    assert "fewer than two" in comparison["reason"]

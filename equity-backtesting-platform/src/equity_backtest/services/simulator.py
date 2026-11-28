"""The simulator: one deterministic pass over the sessions of a run.

Each session is processed in four steps, in this order:

    pre-open   dividends due are paid; splits, bonuses, dividends and delistings that take
               effect today are applied
    match      orders decided on an earlier session are matched against today's bar
    close      expired orders are cancelled, positions are marked, equity is recorded
    decision   bars published by now are released to the point-in-time view, the strategy
               is asked for targets, and the differences become orders for a later session

The strategy therefore never acts on a bar in the session that produced it. That is also
checked where it matters: an order refuses to exist if it could be filled by the session
it was decided in, and a fill refuses to happen against a bar that is not strictly later
than its order's decision.

    bars and events -> universe -> signal -> simulated orders -> fills/costs -> ledger
"""

from __future__ import annotations

import hashlib
import inspect
import time
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from .._version import FILL_MODEL_VERSION, SCHEMA_VERSION, __version__
from ..domain.contracts import (
    RATIO_ACTIONS,
    ActionType,
    BacktestRun,
    ChargeBreakdown,
    CorporateAction,
    Fill,
    OrderStatus,
    OrderType,
    Side,
    Signal,
    SimOrder,
)
from ..domain.costs import CostModel, ScheduleCostModel, ZeroCostModel
from ..domain.dataset import Dataset, sha256_of
from ..domain.execution import (
    BOOKED_AT_OPEN,
    affordable_qty,
    reference_price,
    slipped_price,
    volume_budget,
)
from ..domain.ledger import Portfolio, Snapshot
from ..domain.metrics import compare_to_benchmark, performance
from ..domain.pit import PointInTimeView
from ..domain.rng import derive_rng
from ..domain.timeutil import fmt_ts
from ..errors import BacktestError, ErrorCode, invalid
from ..strategy import DecisionContext, Strategy, Target
from .config import BacktestConfig
from .results import BacktestResult, OrderState, build_tables, hash_tables

PRE_OPEN_LEAD = timedelta(minutes=15)
EventSink = Callable[[str, Mapping[str, Any]], None]

# Reasons an order is cancelled or a signal produces no order.
CORPORATE_ACTION = "CORPORATE_ACTION"
DELISTED = "DELISTED"
SUPERSEDED = "SUPERSEDED"
EXPIRED = "EXPIRED"
INSUFFICIENT_CASH = "INSUFFICIENT_CASH"
RUN_ENDED = "RUN_ENDED"
NOT_TRADABLE = "NOT_TRADABLE"
NO_VISIBLE_PRICE = "NO_VISIBLE_PRICE"
STALE_DATA = "STALE_DATA"
NO_SESSION_LEFT = "NO_SESSION_LEFT"

_ACTION_ORDER = {
    ActionType.SPLIT: 0,
    ActionType.BONUS: 0,
    ActionType.DIVIDEND: 1,
    ActionType.DELISTING: 2,
}


def describe_strategy(strategy: Strategy) -> dict[str, Any]:
    """A strategy's identity: its name, parameters and source code."""
    cls = type(strategy)
    try:
        source: str | None = hashlib.sha256(inspect.getsource(cls).encode()).hexdigest()
    except (OSError, TypeError):
        source = None
    params = getattr(strategy, "params", {})
    return {
        "name": strategy.strategy_id,
        "class": cls.__qualname__,
        "params": {str(key): params[key] for key in sorted(params, key=str)},
        "source_sha256": source,
    }


class Simulator:
    """One run of one strategy over one dataset. Single use."""

    def __init__(
        self,
        dataset: Dataset,
        strategy: Strategy,
        config: BacktestConfig,
        *,
        cost_model: CostModel | None = None,
        events: EventSink | None = None,
    ) -> None:
        self.dataset = dataset
        self.strategy = strategy
        self.config = config
        self._emit: EventSink = events or (lambda name, fields: None)
        self._calendar = dataset.calendar
        if cost_model is not None:
            self._costs: CostModel = cost_model
        elif config.cost_model == "zero":
            self._costs = ZeroCostModel()
        else:
            if len(dataset.fee_schedules) == 0:
                raise BacktestError(
                    ErrorCode.STALE_INPUT,
                    "the dataset has no fee schedules; charges cannot be computed. Set "
                    "costs.model to 'zero' to run without charges on purpose",
                    dataset_id=dataset.dataset_id,
                )
            self._costs = ScheduleCostModel(dataset.fee_schedules, config.cost_product)

        self._sessions = self._calendar.sessions(config.start_date, config.end_date)
        if not self._sessions:
            raise BacktestError(
                ErrorCode.CONFIG_INVALID,
                "there is no trading session between start_date and end_date",
                start_date=config.start_date.isoformat(),
                end_date=config.end_date.isoformat(),
            )
        first, last = dataset.first_session, dataset.last_session
        if first is None or last is None or last < self._sessions[0] or first > self._sessions[-1]:
            raise BacktestError(
                ErrorCode.STALE_INPUT,
                "the dataset has no bars inside the run window",
                start_date=config.start_date.isoformat(),
                end_date=config.end_date.isoformat(),
                data_first_session=first.isoformat() if first else None,
                data_last_session=last.isoformat() if last else None,
            )

        self._view = PointInTimeView(dataset.bars)
        self._actions: dict[date, list[CorporateAction]] = {}
        # Splits and bonuses restate the history a strategy sees, including those from
        # before the window. Each waits here until it has both taken effect and been
        # published, so the view never knows about an action earlier than the market did.
        self._unseen_ratios = sorted(
            (a for a in dataset.corporate_actions if a.action_type in RATIO_ACTIONS),
            key=lambda a: (a.ex_date, a.action_id),
        )
        for action in dataset.corporate_actions:
            if action.ex_date < self._sessions[0]:
                continue
            self._actions.setdefault(action.ex_date, []).append(action)
        for group in self._actions.values():
            group.sort(key=lambda a: (_ACTION_ORDER[a.action_type], a.action_id))

        start_ts = self._calendar.open_utc(self._sessions[0]) - PRE_OPEN_LEAD
        self._portfolio = Portfolio(config.initial_cash_e4, start_ts, self._sessions[0])
        self._exec_rng = derive_rng(config.seed, "execution.slippage")
        self._strategy_rng = derive_rng(config.seed, "strategy")
        self._strategy_info = describe_strategy(strategy)

        self._signals: list[Signal] = []
        self._orders: list[OrderState] = []
        self._working: list[OrderState] = []
        self._fills: list[Fill] = []
        self._snapshots: list[Snapshot] = []
        self._rejections: list[dict[str, Any]] = []
        self._applied_actions: list[dict[str, Any]] = []
        self._delistings: list[dict[str, Any]] = []
        self._diag = {
            "order_sessions_without_bar": 0,
            "order_sessions_without_volume": 0,
            "order_sessions_limited_by_volume": 0,
            "orders_limited_by_cash": 0,
            "stale_marks": 0,
            "sessions_without_any_bar": 0,
            "actions_published_after_effect": 0,
            "decisions": 0,
            "decisions_with_targets": 0,
        }
        self._ran = False

    # -- the loop -------------------------------------------------------------------

    def run(self) -> BacktestResult:
        if self._ran:
            raise RuntimeError("a Simulator holds run state and can only be run once")
        self._ran = True
        started = time.perf_counter()
        self._emit(
            "run_started",
            {
                "sessions": len(self._sessions),
                "first_session": self._sessions[0].isoformat(),
                "last_session": self._sessions[-1].isoformat(),
                "dataset": self.dataset.dataset_id,
            },
        )
        for index, session in enumerate(self._sessions):
            self._pre_open(session)
            self._match(session)
            self._close(session)
            self._decide(session, index)
        for state in list(self._working):
            self._cancel(state, RUN_ENDED, self._sessions[-1])
        return self._finish(time.perf_counter() - started)

    # -- pre-open: corporate actions ------------------------------------------------

    def _pre_open(self, session: date) -> None:
        ts = self._calendar.open_utc(session) - PRE_OPEN_LEAD
        portfolio = self._portfolio
        portfolio.pay_due_dividends(ts, session)
        for action in self._actions.get(session, ()):
            iid = action.instrument_id
            if action.available_at > ts:
                self._diag["actions_published_after_effect"] += 1
            record: dict[str, Any] = {
                "action_id": action.action_id,
                "instrument_id": iid,
                "action_type": action.action_type.value,
                "session_date": session.isoformat(),
                "qty_before": portfolio.qty(iid),
                "ratio": None,
                "pay_date": None,
            }
            if action.action_type in RATIO_ACTIONS:
                # Working orders are sized in pre-action shares, so none may survive.
                self._cancel_instrument(iid, CORPORATE_ACTION, session)
                cash_before = portfolio.cash_e4
                portfolio.apply_ratio(
                    iid, action.ratio_num, action.ratio_den, ts, session, action.action_id
                )
                record.update(
                    ratio=f"{action.ratio_num}:{action.ratio_den}",
                    qty_after=portfolio.qty(iid),
                    cash_e4=portfolio.cash_e4 - cash_before,
                )
            elif action.action_type is ActionType.DIVIDEND:
                pay_date = action.pay_date or session
                amount = portfolio.accrue_dividend(
                    iid, action.cash_amount_e4, pay_date, ts, session, action.action_id
                )
                portfolio.pay_due_dividends(ts, session)
                record.update(
                    qty_after=portfolio.qty(iid), cash_e4=amount, pay_date=pay_date.isoformat()
                )
            else:
                self._cancel_instrument(iid, DELISTED, session)
                outcome = portfolio.apply_delisting(
                    iid,
                    action.terminal_value_e4,
                    self.config.delisting_unknown_value,
                    ts,
                    session,
                    action.action_id,
                )
                outcome["reason"] = action.reason
                self._delistings.append(outcome)
                record.update(qty_after=portfolio.qty(iid), cash_e4=outcome["proceeds_e4"])
                self._emit("delisting_applied", outcome)
            self._applied_actions.append(record)

    # -- match: orders against today's bar ------------------------------------------

    def _match(self, session: date) -> None:
        execution = self.config.execution
        eligible = [s for s in self._working if s.order.eligible_session <= session]
        if not eligible:
            return
        # Sells first, so that their proceeds can pay for the session's buys.
        eligible.sort(key=lambda s: (s.order.side is Side.BUY, s.seq))
        budgets: dict[str, int | None] = {}
        portfolio = self._portfolio
        for state in eligible:
            order = state.order
            iid = order.instrument_id
            bar = self.dataset.venue_bars.get((iid, session))
            if bar is None:
                self._diag["order_sessions_without_bar"] += 1
                continue
            if bar.volume == 0:
                self._diag["order_sessions_without_volume"] += 1
                continue
            booked_at_open = order.fill_policy in BOOKED_AT_OPEN
            filled_at = (
                self._calendar.open_utc(session)
                if booked_at_open
                else self._calendar.close_utc(session)
            )
            if bar.session_date <= order.decided_session or filled_at <= order.decided_at:
                raise BacktestError(
                    ErrorCode.LOOKAHEAD_VIOLATION,
                    "an order was about to be filled by a bar that is not later than its decision",
                    order_id=order.order_id,
                    bar_id=bar.bar_id,
                    decided_at=fmt_ts(order.decided_at),
                )
            instrument = self.dataset.instruments[iid]
            if iid not in budgets:
                budgets[iid] = volume_budget(bar.volume, execution.participation)
            budget = budgets[iid]
            qty = state.remaining
            if budget is not None and budget < qty:
                qty = budget
                self._diag["order_sessions_limited_by_volume"] += 1
            qty -= qty % instrument.lot_size

            reference = reference_price(bar, order.fill_policy)
            slippage = execution.slippage
            jitter = execution.jitter_hundredths_of_bps
            if jitter:
                slippage += Fraction(self._exec_rng.randrange(jitter + 1), 1_000_000)
            price = slipped_price(reference, order.side, slippage, instrument.tick_size_e4)

            cash_limited = False
            if order.side is Side.SELL:
                qty = min(qty, portfolio.qty(iid))
            else:
                # Bind the loop variables: the closure is called before the next iteration.
                def charges_for(notional: int, _inst=instrument, _day=session) -> int:
                    return self._costs.charges(_inst, Side.BUY, notional, _day).total_e4

                affordable = affordable_qty(
                    portfolio.cash_e4, price, qty, instrument.lot_size, charges_for
                )
                if affordable < qty:
                    cash_limited = True
                    qty = affordable
                    self._diag["orders_limited_by_cash"] += 1
            if qty > 0:
                fill = Fill(
                    fill_id=f"F{len(self._fills) + 1:07d}",
                    order_id=order.order_id,
                    instrument_id=iid,
                    side=order.side,
                    qty=qty,
                    price_e4=price,
                    reference_price_e4=reference,
                    charges=self._costs.charges(instrument, order.side, qty * price, session),
                    session_date=session,
                    filled_at=filled_at,
                    fill_policy=order.fill_policy,
                    bar_id=bar.bar_id,
                )
                portfolio.apply_fill(fill)
                self._fills.append(fill)
                state.filled_qty += qty
                if budget is not None:
                    budgets[iid] = budget - qty
                if state.remaining == 0:
                    state.status = OrderStatus.FILLED
                    state.closed_session = session
                    self._working.remove(state)
                else:
                    state.status = OrderStatus.PARTIALLY_FILLED
            if cash_limited and state.is_open:
                self._cancel(state, INSUFFICIENT_CASH, session)

    # -- close: expiry, marks, equity -----------------------------------------------

    def _close(self, session: date) -> None:
        for state in list(self._working):
            if state.order.eligible_session <= session and session >= state.order.expires_session:
                self._cancel(state, EXPIRED, session)
        portfolio = self._portfolio
        stale = 0
        any_bar = False
        for iid in portfolio.held():
            bar = self.dataset.venue_bars.get((iid, session))
            if bar is None:
                stale += 1
            else:
                portfolio.mark(iid, bar.close_e4)
        for instrument in self.dataset.listed_on(session):
            if (instrument.instrument_id, session) in self.dataset.venue_bars:
                any_bar = True
                break
        if not any_bar:
            self._diag["sessions_without_any_bar"] += 1
        self._diag["stale_marks"] += stale
        self._snapshots.append(
            portfolio.snapshot(session, self._calendar.close_utc(session), stale)
        )

    # -- decision: strategy targets become orders ------------------------------------

    def _decide(self, session: date, index: int) -> None:
        config = self.config
        now = self._calendar.close_utc(session) + timedelta(minutes=config.decision_delay_minutes)
        self._view.advance(now)
        waiting = []
        for action in self._unseen_ratios:
            if action.ex_date <= session and action.available_at <= now:
                self._view.apply_ratio(
                    action.instrument_id, action.ex_date, action.ratio_num, action.ratio_den
                )
            else:
                waiting.append(action)
        self._unseen_ratios = waiting
        portfolio = self._portfolio
        held = portfolio.held()
        tradable = tuple(item.instrument_id for item in self.dataset.listed_on(session))

        def visible_price(iid: str) -> int | None:
            return self._view.latest_close(iid)

        equity = portfolio.cash_e4 + portfolio.receivable_e4 + portfolio.frozen_value_e4()
        for iid, qty in held.items():
            equity += qty * (visible_price(iid) or portfolio.marks[iid])

        context = DecisionContext(
            now=now,
            session_date=session,
            decision_number=index,
            view=self._view,
            tradable=tradable,
            symbols={iid: item.symbol for iid, item in self.dataset.instruments.items()},
            positions=held,
            cash_e4=portfolio.cash_e4,
            equity_e4=equity,
            rng=self._strategy_rng,
            sessions_since=lambda latest: self._calendar.sessions_between(latest, session),
        )
        self._diag["decisions"] += 1
        raw = self.strategy.on_decision(context)
        if raw is None:
            return
        targets = _normalise_targets(raw, self.dataset)
        self._diag["decisions_with_targets"] += 1

        # A new target portfolio replaces whatever was still working towards the old one.
        for state in list(self._working):
            self._cancel(state, SUPERSEDED, session)

        eligible = self._calendar.offset(session, config.execution.execution_lag_sessions)
        for iid in sorted(set(targets) | set(held)):
            target = targets.get(iid, Target(weight=Decimal(0)))
            signal = Signal(
                signal_id=f"S{len(self._signals) + 1:07d}",
                strategy_id=self.strategy.strategy_id,
                instrument_id=iid,
                decided_at=now,
                decided_session=session,
                target_weight=target.weight,
                target_qty=target.qty,
            )
            self._signals.append(signal)
            instrument = self.dataset.instruments[iid]
            position = held.get(iid, 0)
            price = visible_price(iid)
            latest = self._view.latest_session(iid)
            if iid not in tradable:
                self._reject(signal, NOT_TRADABLE)
                continue
            if price is None or latest is None:
                self._reject(signal, NO_VISIBLE_PRICE)
                continue
            age = self._calendar.sessions_between(latest, session)
            if age > config.max_data_age_sessions:
                self._reject(signal, STALE_DATA, data_age_sessions=age)
                continue
            if target.qty is not None:
                wanted = target.qty
            else:
                exact = Fraction(target.weight) * equity / price
                wanted = exact.numerator // exact.denominator
            wanted -= wanted % instrument.lot_size
            delta = wanted - position
            if delta == 0:
                continue
            if eligible is None or eligible > self._sessions[-1]:
                self._reject(signal, NO_SESSION_LEFT)
                continue
            expires = (
                self._calendar.offset(eligible, config.execution.order_ttl_sessions - 1)
                or self._sessions[-1]
            )
            order = SimOrder(
                order_id=f"O{len(self._orders) + 1:07d}",
                signal_id=signal.signal_id,
                instrument_id=iid,
                side=Side.BUY if delta > 0 else Side.SELL,
                qty=abs(delta),
                order_type=OrderType.MARKET,
                fill_policy=config.execution.fill_policy,
                decided_at=now,
                decided_session=session,
                eligible_session=eligible,
                expires_session=expires,
                decision_price_e4=price,
            )
            state = OrderState(order=order, seq=len(self._orders))
            self._orders.append(state)
            self._working.append(state)

    # -- helpers --------------------------------------------------------------------

    def _reject(self, signal: Signal, reason: str, **detail: Any) -> None:
        self._rejections.append(
            {
                "signal_id": signal.signal_id,
                "instrument_id": signal.instrument_id,
                "session_date": signal.decided_session.isoformat(),
                "reason": reason,
                "data_age_sessions": detail.get("data_age_sessions"),
            }
        )

    def _cancel(self, state: OrderState, reason: str, session: date) -> None:
        state.status = OrderStatus.CANCELLED
        state.reason = reason
        state.closed_session = session
        if state in self._working:
            self._working.remove(state)

    def _cancel_instrument(self, instrument_id: str, reason: str, session: date) -> None:
        for state in list(self._working):
            if state.order.instrument_id == instrument_id:
                self._cancel(state, reason, session)

    # -- results --------------------------------------------------------------------

    def _finish(self, loop_seconds: float) -> BacktestResult:
        config, portfolio = self.config, self._portfolio
        fills = tuple(self._fills)
        orders = tuple(self._orders)
        reconciliation = dict(portfolio.reconcile(fills))
        _check_orders(orders, fills)

        final_equity = portfolio.equity_e4()
        net_pnl = final_equity - config.initial_cash_e4
        unrealized = portfolio.unrealized_pnl_e4()
        explained = (
            portfolio.realized_pnl_e4 + unrealized + portfolio.dividends_e4 - portfolio.charges_e4
        )
        if explained != net_pnl:
            raise BacktestError(
                ErrorCode.RECONCILIATION_FAILED,
                "net P&L is not explained by realized, unrealized, dividends and charges",
                net_pnl_e4=net_pnl,
                explained_e4=explained,
            )
        reconciliation["pnl_identity_holds"] = True

        snapshots = tuple(self._snapshots)
        equity = [snapshot.equity_e4 for snapshot in snapshots]
        metrics = performance(
            equity,
            self._sessions,
            config.initial_cash_e4,
            config.periods_per_year,
            config.risk_free,
        )
        traded = sum(fill.notional_e4 for fill in fills)
        mean_equity = Fraction(sum(equity), len(equity))
        charges = {
            name: sum(getattr(fill.charges, f"{name}_e4") for fill in fills)
            for name in ChargeBreakdown.COMPONENTS
        }
        statuses = {status.value: 0 for status in OrderStatus}
        for state in orders:
            statuses[state.status.value] += 1
        frozen_value = portfolio.frozen_value_e4()
        metrics.update(
            {
                "initial_cash_e4": config.initial_cash_e4,
                "net_pnl_e4": net_pnl,
                "realized_pnl_e4": portfolio.realized_pnl_e4,
                "unrealized_pnl_e4": unrealized,
                "dividends_e4": portfolio.dividends_e4,
                "charges_e4": portfolio.charges_e4,
                "charges_by_component_e4": charges,
                "slippage_e4": sum(fill.slippage_e4 for fill in fills),
                "traded_value_e4": traded,
                "turnover": round(float(traded / mean_equity), 10) if mean_equity else None,
                "signals": len(self._signals),
                "orders": len(orders),
                "orders_by_status": statuses,
                "fills": len(fills),
                "rejected_signals": len(self._rejections),
                "unresolved_delisted_value_e4": frozen_value,
                "final_equity_excluding_unresolved_e4": final_equity - frozen_value,
            }
        )

        benchmark = self._benchmark(equity)
        diagnostics = dict(self._diag)
        diagnostics.update(
            bars_released=self._view.released,
            bar_revisions_seen=self._view.revisions_seen,
            data_coverage=dict(self.dataset.diagnostics),
        )

        tables = build_tables(
            tuple(self._signals),
            orders,
            fills,
            tuple(portfolio.entries),
            snapshots,
            tuple(self._rejections),
            tuple(self._applied_actions),
            tuple(self._delistings),
        )
        result_hash = hash_tables(tables)
        cost_info = dict(self._costs.describe())
        used = getattr(self._costs, "used", None)
        if used is not None:
            cost_info["schedules_used"] = sorted(used)
            cost_info["schedules_verified"] = all(s.verified for s in used.values())
        identity = {
            "engine_version": __version__,
            "fill_model_version": FILL_MODEL_VERSION,
            "config": config.to_dict(),
            "strategy": self._strategy_info,
            "cost_model": self._costs.describe(),
        }
        config_hash = sha256_of(identity)
        content_hash = self.dataset.content_hash
        run_id = hashlib.sha256(f"{config_hash}|{content_hash}|{config.seed}".encode()).hexdigest()[
            :16
        ]
        summary = self.dataset.summary()
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "mode": config.mode,
            "seed": config.seed,
            "engine_version": __version__,
            "fill_model_version": FILL_MODEL_VERSION,
            "config": config.to_dict(),
            "config_hash": config_hash,
            "strategy": self._strategy_info,
            "cost_model": cost_info,
            "dataset": {
                key: summary[key]
                for key in (
                    "dataset_id",
                    "source",
                    "content_hash",
                    "calendar_id",
                    "calendar_version",
                    "first_session",
                    "last_session",
                )
            },
            "result_hash": result_hash,
            "table_rows": {name: len(rows) for name, rows in tables.items()},
        }
        runtime = {
            "loop_seconds": round(loop_seconds, 6),
            "sessions_per_second": round(len(self._sessions) / loop_seconds, 1)
            if loop_seconds > 0
            else None,
        }
        self._emit(
            "run_finished",
            {
                "run_id": run_id,
                "sessions": len(self._sessions),
                "orders": len(orders),
                "fills": len(fills),
                "rejected_signals": len(self._rejections),
                "result_hash": result_hash,
                "loop_seconds": runtime["loop_seconds"],
            },
        )
        return BacktestResult(
            run=BacktestRun(run_id=run_id, seed=config.seed, manifest=manifest),
            config=config,
            sessions=self._sessions,
            signals=tuple(self._signals),
            orders=orders,
            fills=fills,
            ledger=tuple(portfolio.entries),
            snapshots=snapshots,
            rejections=tuple(self._rejections),
            corporate_actions=tuple(self._applied_actions),
            delistings=tuple(self._delistings),
            final_positions=portfolio.held(),
            metrics=metrics,
            benchmark=benchmark,
            diagnostics=diagnostics,
            reconciliation=reconciliation,
            result_hash=result_hash,
            runtime=runtime,
        )

    def _benchmark(self, equity: list[int]) -> dict[str, Any]:
        benchmark = self.dataset.benchmark
        if benchmark is None:
            return {"available": False, "reason": "the dataset has no benchmark series"}
        levels = {point.session_date: point.level_e4 for point in benchmark.points}
        previous = self._calendar.previous_session(self._sessions[0])
        comparison = compare_to_benchmark(
            equity,
            self._sessions,
            self.config.initial_cash_e4,
            levels,
            levels.get(previous) if previous else None,
            self.config.periods_per_year,
        )
        comparison.update(benchmark.describe())
        return comparison


def run_backtest(
    dataset: Dataset,
    strategy: Strategy,
    config: BacktestConfig,
    *,
    cost_model: CostModel | None = None,
    events: EventSink | None = None,
) -> BacktestResult:
    return Simulator(dataset, strategy, config, cost_model=cost_model, events=events).run()


def _normalise_targets(raw: Any, dataset: Dataset) -> dict[str, Target]:
    """Check what a strategy returned. A malformed answer is a bug, so it stops the run."""
    if not isinstance(raw, Mapping):
        raise invalid(
            "a strategy must return a mapping of instrument_id to target, or None",
            returned=type(raw).__name__,
        )
    targets: dict[str, Target] = {}
    total = Decimal(0)
    for key, value in raw.items():
        iid = str(key)
        if iid not in dataset.instruments:
            raise invalid("a strategy targeted an unknown instrument", instrument_id=iid)
        if isinstance(value, Target):
            target = value
        elif isinstance(value, (bool, float)):
            raise invalid(
                "target weights must be Decimal, str or int; floats are refused",
                instrument_id=iid,
                value=repr(value),
            )
        elif isinstance(value, (Decimal, str, int)):
            try:
                target = Target(weight=Decimal(str(value)))
            except InvalidOperation as exc:
                raise invalid("target weight is not a number", instrument_id=iid) from exc
        else:
            raise invalid("unrecognised target", instrument_id=iid, value=repr(value))
        if (target.weight is None) == (target.qty is None):
            raise invalid("a target sets exactly one of weight and qty", instrument_id=iid)
        if target.weight is not None:
            if not isinstance(target.weight, Decimal) or not target.weight.is_finite():
                raise invalid("target weight must be a finite Decimal", instrument_id=iid)
            if not 0 <= target.weight <= 1:
                raise invalid(
                    "target weight must be between 0 and 1",
                    instrument_id=iid,
                    weight=str(target.weight),
                )
            total += target.weight
        elif isinstance(target.qty, bool) or not isinstance(target.qty, int) or target.qty < 0:
            raise invalid(
                "target qty must be a non-negative integer",
                instrument_id=iid,
                qty=repr(target.qty),
            )
        targets[iid] = target
    if total > 1:
        raise invalid(
            "target weights add up to more than 1; leverage is not supported", total=str(total)
        )
    return targets


def _check_orders(orders: tuple[OrderState, ...], fills: tuple[Fill, ...]) -> None:
    """Every order's filled quantity must equal the sum of its fills, and no more."""
    filled: dict[str, int] = {}
    for fill in fills:
        filled[fill.order_id] = filled.get(fill.order_id, 0) + fill.qty
    known = set()
    problems = []
    for state in orders:
        oid = state.order.order_id
        known.add(oid)
        if filled.get(oid, 0) != state.filled_qty:
            problems.append(f"order {oid} does not match its fills")
        if state.filled_qty > state.order.qty:
            problems.append(f"order {oid} is overfilled")
        if (state.status is OrderStatus.FILLED) != (state.filled_qty == state.order.qty):
            problems.append(
                f"order {oid} is {state.status.value} with "
                f"{state.filled_qty}/{state.order.qty} filled"
            )
        if state.is_open:
            problems.append(f"order {oid} is still open after the run ended")
    if not known.issuperset(filled):
        problems.append("a fill refers to an unknown order")
    if problems:
        raise BacktestError(
            ErrorCode.RECONCILIATION_FAILED,
            "orders do not reconcile with fills: " + "; ".join(problems[:5]),
            problems=problems,
        )

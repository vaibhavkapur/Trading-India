"""A validated, immutable set of inputs for one or more backtests.

``Dataset.build`` is the ingestion boundary for the domain. It checks every record
against the calendar and the instrument master and refuses the whole dataset if anything
is wrong: a bar on a holiday, a bar for an instrument that is not listed, a delisted
instrument with no record of what happened to it. Nothing is dropped or repaired.

Gaps are different from errors. A listed instrument with no bar on a session may have
been suspended, so missing bars are reported in ``diagnostics`` and the simulator treats
them as "no trading in this instrument today".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from ..errors import BacktestError, ErrorCode
from .calendar import TradingCalendar
from .contracts import (
    RATIO_ACTIONS,
    ActionType,
    Bar,
    Benchmark,
    CorporateAction,
    Instrument,
)
from .costs import FeeScheduleBook

MAX_REPORTED_ISSUES = 25


def canonical_json(value: Any) -> str:
    """One spelling per value, so equal content always hashes equally."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_of(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    source: str
    calendar: TradingCalendar
    instruments: Mapping[str, Instrument]
    bars: tuple[Bar, ...]
    corporate_actions: tuple[CorporateAction, ...]
    fee_schedules: FeeScheduleBook
    benchmark: Benchmark | None
    metadata: Mapping[str, Any]
    venue_bars: Mapping[tuple[str, date], Bar]
    content_hash: str
    diagnostics: Mapping[str, Any]

    # -- construction ---------------------------------------------------------------

    @classmethod
    def build(
        cls,
        *,
        dataset_id: str,
        source: str,
        calendar: TradingCalendar,
        instruments: Iterable[Instrument],
        bars: Iterable[Bar],
        corporate_actions: Iterable[CorporateAction] = (),
        fee_schedules: FeeScheduleBook | None = None,
        benchmark: Benchmark | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Dataset:
        instrument_list = list(instruments)
        bar_list = sorted(bars, key=lambda b: (b.instrument_id, b.session_date, b.revision))
        action_list = sorted(corporate_actions, key=lambda a: (a.ex_date, a.action_id))
        issues = _validate(calendar, instrument_list, bar_list, action_list, benchmark)
        if issues:
            raise BacktestError(
                ErrorCode.INVALID_INPUT,
                f"dataset {dataset_id!r} failed validation with {len(issues)} issue(s); "
                f"first: {issues[0]['message']}",
                issue_count=len(issues),
                issues=issues[:MAX_REPORTED_ISSUES],
            )
        return cls._assemble(
            dataset_id=dataset_id,
            source=source,
            calendar=calendar,
            instruments={item.instrument_id: item for item in instrument_list},
            bars=tuple(bar_list),
            corporate_actions=tuple(action_list),
            fee_schedules=fee_schedules or FeeScheduleBook(()),
            benchmark=benchmark,
            metadata=dict(metadata or {}),
        )

    @classmethod
    def _assemble(
        cls,
        *,
        dataset_id: str,
        source: str,
        calendar: TradingCalendar,
        instruments: Mapping[str, Instrument],
        bars: tuple[Bar, ...],
        corporate_actions: tuple[CorporateAction, ...],
        fee_schedules: FeeScheduleBook,
        benchmark: Benchmark | None,
        metadata: Mapping[str, Any],
    ) -> Dataset:
        venue: dict[tuple[str, date], Bar] = {}
        for bar in bars:  # sorted by revision, so the last one written is the latest
            venue[(bar.instrument_id, bar.session_date)] = bar
        content_hash = sha256_of(
            {
                "calendar": calendar.to_dict(),
                "instruments": [instruments[key].to_dict() for key in sorted(instruments)],
                "bars": [bar.to_row() for bar in bars],
                "corporate_actions": [action.to_dict() for action in corporate_actions],
                "fee_schedules": fee_schedules.to_list(),
                "benchmark": None
                if benchmark is None
                else {**benchmark.describe(), "points": [p.to_row() for p in benchmark.points]},
            }
        )
        return cls(
            dataset_id=dataset_id,
            source=source,
            calendar=calendar,
            instruments=instruments,
            bars=bars,
            corporate_actions=corporate_actions,
            fee_schedules=fee_schedules,
            benchmark=benchmark,
            metadata=metadata,
            venue_bars=venue,
            content_hash=content_hash,
            diagnostics=_coverage(calendar, instruments, bars, venue),
        )

    # -- queries --------------------------------------------------------------------

    @property
    def first_session(self) -> date | None:
        return min((bar.session_date for bar in self.bars), default=None)

    @property
    def last_session(self) -> date | None:
        return max((bar.session_date for bar in self.bars), default=None)

    def instrument(self, instrument_id: str) -> Instrument:
        try:
            return self.instruments[instrument_id]
        except KeyError:
            raise BacktestError(
                ErrorCode.INVALID_INPUT,
                f"unknown instrument {instrument_id!r}",
                instrument_id=instrument_id,
            ) from None

    def listed_on(self, day: date) -> tuple[Instrument, ...]:
        """Instruments trading on ``day``, including any that are delisted later."""
        return tuple(
            self.instruments[key]
            for key in sorted(self.instruments)
            if self.instruments[key].is_listed(day)
        )

    def delisted_instruments(self) -> tuple[Instrument, ...]:
        return tuple(
            self.instruments[key]
            for key in sorted(self.instruments)
            if self.instruments[key].delisted_on is not None
        )

    def truncate_sessions(self, last_session: date) -> Dataset:
        """The dataset as it stood at the end of ``last_session``.

        Later sessions, later corporate actions and later benchmark levels are removed,
        and so is any bar or correction that was not published before the next session
        opened. Instruments not yet listed are removed, and a delisting that had not
        happened yet is forgotten, so nothing in the result reveals the future.
        """
        following = self.calendar.sessions(last_session, self.calendar.valid_to)
        following = tuple(day for day in following if day > last_session)
        cutoff = self.calendar.open_utc(following[0]) if following else None
        instruments = {}
        for key, item in self.instruments.items():
            if item.listed_from > last_session:
                continue
            if item.delisted_on is not None and item.delisted_on > last_session:
                item = replace(item, delisted_on=None)
            instruments[key] = item
        benchmark = self.benchmark
        if benchmark is not None:
            benchmark = replace(
                benchmark,
                points=tuple(p for p in benchmark.points if p.session_date <= last_session),
            )
        return self._assemble(
            dataset_id=self.dataset_id,
            source=self.source,
            calendar=self.calendar,
            instruments=instruments,
            bars=tuple(
                bar
                for bar in self.bars
                if bar.session_date <= last_session
                and (cutoff is None or bar.available_at < cutoff)
            ),
            corporate_actions=tuple(
                action for action in self.corporate_actions if action.ex_date <= last_session
            ),
            fee_schedules=self.fee_schedules,
            benchmark=benchmark,
            metadata={**self.metadata, "truncated_to": last_session.isoformat()},
        )

    def summary(self) -> dict[str, Any]:
        first, last = self.first_session, self.last_session
        return {
            "dataset_id": self.dataset_id,
            "source": self.source,
            "content_hash": self.content_hash,
            "calendar_id": self.calendar.calendar_id,
            "calendar_version": self.calendar.version,
            "first_session": first.isoformat() if first else None,
            "last_session": last.isoformat() if last else None,
            "instruments": len(self.instruments),
            "delisted_instruments": [i.instrument_id for i in self.delisted_instruments()],
            "bars": len(self.bars),
            "bar_revisions": len(self.bars) - len(self.venue_bars),
            "corporate_actions": len(self.corporate_actions),
            "fee_schedules": [s.schedule_id for s in self.fee_schedules.schedules],
            "fee_schedules_verified": all(s.verified for s in self.fee_schedules.schedules)
            if len(self.fee_schedules)
            else None,
            "benchmark_id": self.benchmark.benchmark_id if self.benchmark else None,
        }


# -- validation -------------------------------------------------------------------


def _issue(code: str, message: str, **context: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **context}


def _validate(
    calendar: TradingCalendar,
    instruments: Sequence[Instrument],
    bars: Sequence[Bar],
    actions: Sequence[CorporateAction],
    benchmark: Benchmark | None,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    by_id: dict[str, Instrument] = {}
    for item in instruments:
        if item.instrument_id in by_id:
            issues.append(
                _issue(
                    "DUPLICATE_INSTRUMENT",
                    f"instrument {item.instrument_id} appears more than once",
                    instrument_id=item.instrument_id,
                )
            )
        by_id[item.instrument_id] = item

    def covered(day: date) -> bool:
        return calendar.valid_from <= day <= calendar.valid_to

    previous: Bar | None = None
    for bar in bars:
        where = {"instrument_id": bar.instrument_id, "session_date": bar.session_date.isoformat()}
        instrument = by_id.get(bar.instrument_id)
        if instrument is None:
            issues.append(
                _issue(
                    "UNKNOWN_INSTRUMENT",
                    f"bar refers to instrument {bar.instrument_id}, which is not in the master",
                    **where,
                )
            )
        elif not instrument.is_listed(bar.session_date):
            issues.append(
                _issue(
                    "BAR_OUTSIDE_LISTING",
                    f"{bar.instrument_id} has a bar on {bar.session_date} but is not listed then",
                    listed_from=instrument.listed_from.isoformat(),
                    delisted_on=instrument.delisted_on.isoformat()
                    if instrument.delisted_on
                    else None,
                    **where,
                )
            )
        if not covered(bar.session_date):
            issues.append(
                _issue(
                    "CALENDAR_DOES_NOT_COVER_DATE",
                    f"calendar version {calendar.version} does not cover {bar.session_date}",
                    **where,
                )
            )
        elif not calendar.is_session(bar.session_date):
            issues.append(
                _issue(
                    "BAR_ON_NON_TRADING_DAY",
                    f"{bar.instrument_id} has a bar on {bar.session_date}, which is not a "
                    f"trading session ({calendar.closure_reason(bar.session_date)})",
                    closure_reason=calendar.closure_reason(bar.session_date),
                    **where,
                )
            )
        elif bar.as_of != calendar.close_utc(bar.session_date):
            issues.append(
                _issue(
                    "BAR_AS_OF_MISMATCH",
                    f"bar as_of for {bar.instrument_id} on {bar.session_date} is not the "
                    "session close",
                    **where,
                )
            )
        if (
            previous is not None
            and previous.instrument_id == bar.instrument_id
            and previous.session_date == bar.session_date
        ):
            if previous.revision == bar.revision:
                issues.append(
                    _issue(
                        "DUPLICATE_BAR",
                        f"two bars share {bar.bar_id}",
                        **where,
                    )
                )
            elif bar.available_at <= previous.available_at:
                issues.append(
                    _issue(
                        "REVISION_NOT_LATER",
                        f"revision {bar.revision} of {bar.instrument_id} on {bar.session_date} "
                        "is not available later than the revision before it",
                        **where,
                    )
                )
        previous = bar

    seen_actions: set[str] = set()
    ratio_days: set[tuple[str, date]] = set()
    delisting_for: dict[str, CorporateAction] = {}
    for action in actions:
        where = {"action_id": action.action_id, "instrument_id": action.instrument_id}
        if action.action_id in seen_actions:
            issues.append(
                _issue("DUPLICATE_ACTION", f"action {action.action_id} appears twice", **where)
            )
        seen_actions.add(action.action_id)
        instrument = by_id.get(action.instrument_id)
        if instrument is None:
            issues.append(
                _issue(
                    "UNKNOWN_INSTRUMENT",
                    f"action {action.action_id} refers to unknown instrument "
                    f"{action.instrument_id}",
                    **where,
                )
            )
            continue
        if not covered(action.ex_date) or not calendar.is_session(action.ex_date):
            issues.append(
                _issue(
                    "ACTION_ON_NON_TRADING_DAY",
                    f"action {action.action_id} takes effect on {action.ex_date}, which is "
                    "not a trading session",
                    **where,
                )
            )
        if action.action_type is ActionType.DELISTING:
            if action.instrument_id in delisting_for:
                issues.append(
                    _issue(
                        "DUPLICATE_DELISTING",
                        f"{action.instrument_id} is delisted more than once",
                        **where,
                    )
                )
            delisting_for[action.instrument_id] = action
            if instrument.delisted_on != action.ex_date:
                issues.append(
                    _issue(
                        "DELISTING_DATE_MISMATCH",
                        f"delisting {action.action_id} is dated {action.ex_date} but the "
                        f"instrument master says {instrument.delisted_on}",
                        **where,
                    )
                )
        else:
            if not instrument.is_listed(action.ex_date):
                issues.append(
                    _issue(
                        "ACTION_OUTSIDE_LISTING",
                        f"action {action.action_id} takes effect on {action.ex_date}, when "
                        f"{action.instrument_id} is not listed",
                        **where,
                    )
                )
            if action.action_type in RATIO_ACTIONS:
                key = (action.instrument_id, action.ex_date)
                if key in ratio_days:
                    issues.append(
                        _issue(
                            "CONFLICTING_RATIO_ACTIONS",
                            f"{action.instrument_id} has two splits or bonuses on {action.ex_date}",
                            **where,
                        )
                    )
                ratio_days.add(key)

    for instrument in instruments:
        if instrument.delisted_on is not None and instrument.instrument_id not in delisting_for:
            issues.append(
                _issue(
                    "DELISTING_UNRESOLVED",
                    f"{instrument.instrument_id} is delisted on {instrument.delisted_on} but "
                    "there is no DELISTING action saying what holders received",
                    instrument_id=instrument.instrument_id,
                )
            )

    if benchmark is not None:
        for point in benchmark.points:
            where = {"session_date": point.session_date.isoformat()}
            if not covered(point.session_date) or not calendar.is_session(point.session_date):
                issues.append(
                    _issue(
                        "BENCHMARK_ON_NON_TRADING_DAY",
                        f"benchmark has a level on {point.session_date}, which is not a "
                        "trading session",
                        **where,
                    )
                )
            elif point.as_of != calendar.close_utc(point.session_date):
                issues.append(
                    _issue(
                        "BENCHMARK_AS_OF_MISMATCH",
                        f"benchmark as_of on {point.session_date} is not the session close",
                        **where,
                    )
                )
    return issues


def _coverage(
    calendar: TradingCalendar,
    instruments: Mapping[str, Instrument],
    bars: Sequence[Bar],
    venue: Mapping[tuple[str, date], Bar],
) -> dict[str, Any]:
    """Sessions on which a listed instrument has no bar."""
    if not bars:
        return {"expected_bars": 0, "present_bars": 0, "missing_bars": 0, "gaps": []}
    first = min(bar.session_date for bar in bars)
    last = max(bar.session_date for bar in bars)
    sessions = calendar.sessions(first, last)
    expected = 0
    gaps = []
    for key in sorted(instruments):
        instrument = instruments[key]
        missing = [day for day in sessions if instrument.is_listed(day) and (key, day) not in venue]
        expected += sum(1 for day in sessions if instrument.is_listed(day))
        if missing:
            gaps.append(
                {
                    "instrument_id": key,
                    "missing_sessions": len(missing),
                    "first": missing[0].isoformat(),
                    "last": missing[-1].isoformat(),
                }
            )
    missing_total = sum(gap["missing_sessions"] for gap in gaps)
    return {
        "expected_bars": expected,
        "present_bars": expected - missing_total,
        "missing_bars": missing_total,
        "gaps": gaps,
    }

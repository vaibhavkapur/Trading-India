"""Assumption register: the single source for ``docs/assumptions.md`` and the report export.

Statuses:

* ``design_choice``       - a decision made by this project; change it in configuration or code.
* ``fixture_property``    - true of the synthetic dataset, not of real markets.
* ``unverified_external`` - a statement about regulation, exchanges or brokers that this project
                            did not check against an official source.
* ``not_performed``       - a step the plan calls for that has not been done.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Tuple

DESIGN = "design_choice"
FIXTURE = "fixture_property"
UNVERIFIED = "unverified_external"
NOT_PERFORMED = "not_performed"


@dataclass(frozen=True)
class Assumption:
    id: str
    area: str
    status: str
    statement: str


ASSUMPTIONS: Tuple[Assumption, ...] = (
    Assumption(
        "A-01",
        "scope",
        DESIGN,
        "Only TRADING_MODE=fixture is implemented. The engine makes no network calls, reads no "
        "credentials and places no orders. The paper, sandbox and live_read_only modes named in "
        "the repository contract fail closed with MISSING_CAPABILITY.",
    ),
    Assumption(
        "A-02",
        "data",
        FIXTURE,
        "All inputs are generated from a seed: instruments, sectors, exchange holidays, prices, "
        "volumes, fundamentals, restatements and the benchmark are synthetic. Returns contain "
        "deliberately planted factor premia, so every performance figure describes the "
        "generator and is not evidence about real markets or of profitability.",
    ),
    Assumption(
        "A-03",
        "data rights",
        DESIGN,
        "No exchange, broker or vendor data is used. The fixture provider refuses any dataset "
        "whose manifest does not declare synthetic=true. Using real data requires the rights "
        "checks in the repository README first; that work has not been done.",
    ),
    Assumption(
        "A-04",
        "timing",
        UNVERIFIED,
        "A session's closing price is treated as public at 15:30 IST, taken as the NSE cash "
        "market close. Decisions are made at 15:30 IST on the signal date and filled at the next "
        "session's close. The close time was not checked against current exchange circulars; "
        "special sessions and changed hours are not modelled.",
    ),
    Assumption(
        "A-05",
        "publication lag",
        UNVERIFIED,
        "A fundamentals row is usable from its published_at_utc. When that is null, it is "
        "usable from 00:00 UTC on fiscal_period_end + 60 days + 1 day. Sixty days was chosen to "
        "be no shorter than the result-filing deadlines commonly cited for Indian listed "
        "companies (45 days for quarterly, 60 days for annual audited results under SEBI LODR "
        "Regulation 33). Those deadlines were not verified against the current regulation, and "
        "companies can file late, so the fallback is a heuristic, not a guarantee.",
    ),
    Assumption(
        "A-06",
        "restatements",
        DESIGN,
        "For each fiscal period the most recently released revision known at decision time is "
        "used. A restated row with no release timestamp is never used, because nothing "
        "establishes when it became public; the original figures stay in force.",
    ),
    Assumption(
        "A-07",
        "ingestion time",
        DESIGN,
        "ingested_at_utc is kept for lineage but does not gate availability, because backfilled "
        "history would otherwise be unusable in research. A live deployment should gate on the "
        "later of release and ingestion time.",
    ),
    Assumption(
        "A-08",
        "fundamentals",
        DESIGN,
        "Trailing-twelve-month figures need four consecutive fiscal quarters. Fundamentals whose "
        "latest known period ended more than 200 days before the signal date are treated as "
        "stale and every descriptor that reads them is reported missing.",
    ),
    Assumption(
        "A-09",
        "corporate actions",
        FIXTURE,
        "Fixture closes behave as total-return adjusted prices and shares outstanding never "
        "change. Splits, bonuses, dividends, buybacks and rights issues are not modelled; real "
        "data would need an adjustment layer first.",
    ),
    Assumption(
        "A-10",
        "delistings",
        DESIGN,
        "Delistings, mergers and symbol changes are not modelled and the fixture has none. A "
        "held instrument with no price is carried at its last close, counted as stale and "
        "frozen until it trades again. On real data this would understate losses.",
    ),
    Assumption(
        "A-11",
        "eligibility",
        DESIGN,
        "Eligibility defaults (EQ series only, 252 sessions of listing history, median daily "
        "traded value of at least INR 1 crore over 63 sessions, close of at least INR 20) are "
        "illustrative research thresholds, not exchange or index rules.",
    ),
    Assumption(
        "A-12",
        "sectors",
        FIXTURE,
        "Sector labels are the fixture's eight synthetic sectors, fixed through time. Real use "
        "needs a point-in-time classification the user is entitled to.",
    ),
    Assumption(
        "A-13",
        "ranking",
        DESIGN,
        "Descriptors are winsorised by replacing the lowest and highest 5% of cross-sectional "
        "values (rounded down to a whole count) with the nearest remaining value, z-scored "
        "within sector (ddof=1) with a universe-wide fallback for sectors with fewer than four "
        "values or no dispersion, averaged within factor group, and re-standardised. Groups "
        "are equally weighted. An instrument needs three of five group scores; a missing group "
        "is imputed at the neutral score 0 and flagged; otherwise the instrument is unranked.",
    ),
    Assumption(
        "A-14",
        "portfolio",
        DESIGN,
        "Defaults: 20 names, retention buffer to rank 30, rank-linear preference, 8% name cap, "
        "20% sector cap, 15% one-way turnover cap per monthly rebalance. The limits were chosen "
        "so that each binds on some rebalances of the fixture, not tuned for return. The "
        "initial funding is exempt from the turnover cap. Hard caps outrank the turnover cap. "
        "If the selected names cannot be fully invested under the caps the run stops with "
        "INFEASIBLE_CONSTRAINTS instead of holding the remainder in cash. Weights are integer "
        "parts-per-million.",
    ),
    Assumption(
        "A-15",
        "costs",
        UNVERIFIED,
        "Costs are itemised as brokerage, STT, exchange transaction charge, SEBI fee, stamp duty "
        "on buys, GST on fees, and a modelled slippage charge. The rates in the fixture schedule "
        "are illustrative and were not verified against current statutory, exchange or broker "
        "schedules. Each component is rounded half-up to a paisa per fill, which is simpler than "
        "contract-note rounding. Capital gains tax is out of scope.",
    ),
    Assumption(
        "A-16",
        "execution",
        DESIGN,
        "Simulated fills happen at the execution session's close in whole shares, in any size, "
        "with no partial fills, price bands, circuit limits or impact beyond the slippage rate. "
        "An instrument with no price on the execution date is not traded and the skip is "
        "recorded.",
    ),
    Assumption(
        "A-17",
        "cash",
        DESIGN,
        "Uninvested cash earns no interest. There are no subscriptions, redemptions or dividends.",
    ),
    Assumption(
        "A-18",
        "benchmarks",
        FIXTURE,
        "SYNCAP_TR is a synthetic cap-weighted total-return index over the fixture's EQ-series "
        "instruments. No licensed index is used or approximated. The equal-weight universe "
        "reference is gross of costs.",
    ),
    Assumption(
        "A-19",
        "statistics",
        DESIGN,
        "Annualisation uses 252 sessions. The risk-free rate is zero. Standard deviations use "
        "ddof=1. One-way turnover is half the traded notional over pre-trade NAV.",
    ),
    Assumption(
        "A-20",
        "walk-forward",
        DESIGN,
        "Walk-forward folds are rolling windows of whole calendar months. Variants are "
        "continuous simulations, so a test window inherits earlier positions, and stitched "
        "out-of-sample returns ignore the cost of switching variants.",
    ),
    Assumption(
        "A-21",
        "reuse",
        NOT_PERFORMED,
        "The plan asks for the existing Trading-Quantitative repositories "
        "(multi-factor-asset-pricing-engine, cross-asset-factor-investing-engine) to be inspected "
        "before reuse. They were not inspected while building this project and no code, "
        "interface or licence from them was used. Whether an adapter or shared package should "
        "replace parts of this implementation is still open.",
    ),
    Assumption(
        "A-22",
        "prerequisites",
        DESIGN,
        "The prerequisite projects (instrument master, equity backtesting platform, financial "
        "research agent) exist only as plans. This project defines its own versioned input "
        "tables (input schema 1.0.0) in their place; they are a proposal, not an agreed shared "
        "contract.",
    ),
    Assumption(
        "A-23",
        "provider checks",
        NOT_PERFORMED,
        "No broker, exchange or vendor endpoint, entitlement, rate limit or data-usage term was "
        "checked, because nothing in this project connects to one. There are therefore no "
        "source URLs or check dates to record yet.",
    ),
    Assumption(
        "A-24",
        "reproducibility",
        FIXTURE,
        "The committed fixture files are the reference dataset. Regenerating them reproduces "
        "the same content hashes in the pinned environment; a different platform or library "
        "version could differ in the last floating-point digit before rounding, which "
        "`make verify-fixtures` would report.",
    ),
    Assumption(
        "A-25",
        "use",
        DESIGN,
        "Outputs are research artefacts on synthetic data. Nothing here is investment advice or "
        "a recommendation to trade.",
    ),
)


def as_records() -> List[Dict[str, Any]]:
    return [asdict(a) for a in ASSUMPTIONS]


def render_markdown() -> str:
    """The contents of ``docs/assumptions.md`` (kept in sync by a test)."""
    lines = [
        "# Assumptions",
        "",
        "Generated from `src/factor_engine/assumptions.py` by `make assumptions`; edit the "
        "register, not this file. The same register is exported in every report "
        "(`report.json` -> `assumptions`).",
        "",
        "Status meanings:",
        "",
        f"- `{DESIGN}`: a decision made by this project; change it in configuration or code.",
        f"- `{FIXTURE}`: true of the synthetic dataset, not of real markets.",
        f"- `{UNVERIFIED}`: a statement about regulation, exchanges or brokers that was "
        "**not** checked against an official source here.",
        f"- `{NOT_PERFORMED}`: a step the plan calls for that has not been done.",
        "",
        "No external source was consulted or verified while building this project, so there "
        "are no check dates or source URLs to list. Record them here when a check is made.",
        "",
        "| ID | Area | Status | Assumption |",
        "|---|---|---|---|",
    ]
    lines += [f"| {a.id} | {a.area} | `{a.status}` | {a.statement} |" for a in ASSUMPTIONS]
    return "\n".join(lines) + "\n"

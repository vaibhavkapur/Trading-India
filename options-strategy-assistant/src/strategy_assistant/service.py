"""Pure analysis on one validated, effective-dated fixture snapshot."""

from .contracts import (
    Code,
    Greeks,
    MarginEstimate,
    PayoffGrid,
    Point,
    Problem,
    Provenance,
    ResolvedLeg,
    ScenarioRequest,
    ScenarioResult,
    Shock,
    Snapshot,
    expires_at,
    stable_id,
    utc,
)
from .early_exit import project_exit
from .fixtures import freshness
from .language import parse
from .pricing import european

SPOT_SHOCKS_BPS = (-1000, -500, 0, 500, 1000)


def resolve(strategy, snapshot, as_of):
    if len({leg.expiry for leg in strategy.legs}) != 1:
        raise Problem(Code.CAPABILITY, "Expiry analysis requires a common settlement date.")
    master = {(c.expiry, c.strike_paise, c.right): c for c in snapshot.contracts}
    legs = []
    for leg in strategy.legs:
        if expires_at(leg.expiry) <= as_of:
            raise Problem(Code.EXPIRED, "Contract has expired at the scenario time.")
        c = master.get((leg.expiry, leg.strike_paise, leg.right))
        if c is None:
            raise Problem(Code.CONTRACT, "No listed fixture contract matches this leg.")
        if c.premium_paise is None:
            raise Problem(Code.SOURCE, "A required entry premium is unavailable.")
        legs.append(
            ResolvedLeg(
                **leg.model_dump(),
                instrument_id=c.instrument_id,
                lot_units=c.lot_units,
                signed_units=c.lot_units * leg.signed_lots,
                premium_paise=c.premium_paise,
            )
        )
    return tuple(legs)


def expiry_pnl(legs, spot, debit, fees):
    value = 0
    for leg in legs:
        diff = spot - leg.strike_paise if leg.right == "CE" else leg.strike_paise - spot
        value += max(0, diff) * leg.signed_units
    return value - debit - fees


def gross_margin(legs, spot, short_margin_bps):
    """Long premium plus an effective-dated haircut on gross short notional."""
    debit = sum(max(0, leg.signed_units) * leg.premium_paise for leg in legs)
    shorts = sum(max(0, -leg.signed_units) for leg in legs)
    if shorts and short_margin_bps is None:
        return None
    if shorts:
        debit += (shorts * spot * short_margin_bps + 9999) // 10000
    return debit


def position_greeks(legs, snapshot, as_of):
    vols = {c.instrument_id: c.iv_bps for c in snapshot.contracts}
    totals = dict.fromkeys(Greeks.model_fields, 0.0)
    years = (expires_at(legs[0].expiry) - as_of).total_seconds() / (365 * 86400)
    for leg in legs:
        vol = vols[leg.instrument_id]
        if vol is None:
            return None
        unit = european(
            snapshot.spot_paise / 100,
            leg.strike_paise / 100,
            years,
            snapshot.annual_rate_bps / 10000,
            vol / 10000,
            leg.right,
        )
        for name, value in unit.greeks.model_dump().items():
            totals[name] += value * leg.signed_units
    return Greeks(**{name: round(value, 8) for name, value in totals.items()})


def rupees(paise):
    return f"₹{paise // 100:,}.{paise % 100:02d}" if paise >= 0 else "-" + rupees(-paise)


def analyze(request: ScenarioRequest, snapshot: Snapshot) -> ScenarioResult:
    strategy = request.strategy or parse(request.text)
    timestamp = request.as_of or snapshot.replay_at
    age = freshness(snapshot, timestamp)
    as_of = utc(timestamp)
    legs = resolve(strategy, snapshot, as_of)
    if snapshot.fee_paise_per_lot is None:
        raise Problem(Code.SOURCE, "Modeled costs are unavailable.")
    fees = snapshot.fee_paise_per_lot * sum(abs(leg.signed_lots) for leg in legs)
    debit = sum(leg.premium_paise * leg.signed_units for leg in legs)
    shocks = []
    for bps in SPOT_SHOCKS_BPS:
        spot = (snapshot.spot_paise * (10000 + bps) + 5000) // 10000
        shocks.append(
            Shock(
                spot_change_bps=bps,
                spot_paise=spot,
                expiry_pnl_paise=expiry_pnl(legs, spot, debit, fees),
                estimated_margin_paise=gross_margin(legs, spot, snapshot.short_margin_bps),
            )
        )
    spots = sorted({0, *(s.spot_paise for s in shocks), *(leg.strike_paise for leg in legs)})
    points = tuple(Point(spot_paise=s, pnl_paise=expiry_pnl(legs, s, debit, fees)) for s in spots)
    tail_slope = sum(leg.signed_units for leg in legs if leg.right == "CE")
    worst = None if tail_slope < 0 else max(0, -min(point.pnl_paise for point in points))
    payoff = PayoffGrid(
        schema_version="1.0",
        points=points,
        fees_paise=fees,
        net_premium_debit_paise=debit,
        loss_type="unbounded" if worst is None else "bounded",
        max_loss_paise=worst,
    )
    greeks = position_greeks(legs, snapshot, as_of)
    margin = MarginEstimate(
        schema_version="1.0",
        method="fixture-gross-v1",
        estimated_paise=gross_margin(legs, snapshot.spot_paise, snapshot.short_margin_bps),
    )
    warnings = [
        "Synthetic research scenario. Actual premiums, fees and margin can differ.",
        "Finite spot shocks illustrate outcomes within the sampled range.",
    ]
    if worst is None:
        warnings.append(
            "Uncovered short call exposure has unbounded expiry loss as the index rises."
        )
    if greeks is None:
        warnings.append("Portfolio Greeks unavailable because a leg has no volatility input.")
    if margin.estimated_paise is None:
        warnings.append("Margin unavailable because the short-notional rate is missing.")
    premium_kind = "debit" if debit >= 0 else "credit"
    description = (
        f"The position has a net premium {premium_kind} of {rupees(abs(debit))} "
        f"and {rupees(fees)} of modeled fees. "
    )
    description += (
        "Loss grows without a finite bound above the highest strike."
        if worst is None
        else f"The largest modeled expiry loss is {rupees(worst)} across nonnegative index levels."
    )
    if greeks is not None:
        description += (
            f" At replay time, a one-point index rise changes the modeled position value "
            f"by approximately ₹{greeks.delta_units:,.2f}, holding other inputs fixed."
        )
    if margin.estimated_paise is not None:
        description += f" The gross fixture margin estimate is {rupees(margin.estimated_paise)}."
    early_exit = None
    if request.early_exit is not None:
        early_exit = project_exit(request.early_exit, legs, snapshot, as_of, debit, fees)
        if early_exit.full_close_pnl_paise is None:
            warnings.append(
                "A full hypothetical close cannot be priced from the available fixture depth and marks."
            )
    strategy_id = stable_id("strategy", strategy.model_dump(mode="json"))
    scenario_id = stable_id(
        "scenario",
        [
            strategy_id,
            snapshot.model_dump(mode="json"),
            as_of.isoformat(),
            request.early_exit.model_dump() if request.early_exit else None,
        ],
    )
    return ScenarioResult(
        schema_version="1.0",
        strategy_id=strategy_id,
        early_exit=early_exit,
        scenario_id=scenario_id,
        underlying="NIFTY",
        currency="INR",
        legs=legs,
        payoff=payoff,
        greeks=greeks,
        margin=margin,
        shocks=tuple(shocks),
        warnings=tuple(warnings),
        explanation=description,
        provenance=Provenance(
            snapshot_id=snapshot.snapshot_id,
            source=snapshot.source,
            mode=snapshot.mode,
            effective_date=snapshot.effective_date,
            observed_at=utc(snapshot.observed_at),
            ingested_at=utc(snapshot.ingested_at),
            as_of=as_of,
            age_seconds=age,
        ),
    )

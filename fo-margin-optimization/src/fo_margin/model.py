"""Synthetic expiry-payoff stress grid, with independent loss buckets by expiry."""

from collections import defaultdict

from .domain import Leg, MarginScenario, stable_id

SHOCK_BPS = (-500, -250, 0, 250, 500)
SHORT_ADDON_PAISE = 5000


def requirement(legs, market, contracts):
    losses = defaultdict(lambda: [0] * len(SHOCK_BPS))
    debit = addon = 0
    for leg in legs:
        c = contracts[leg.instrument_id]
        long = leg.side == "BUY"
        debit += c.premium_paise * leg.quantity if long else 0
        addon += 0 if long else SHORT_ADDON_PAISE * leg.quantity
        for i, shock in enumerate(SHOCK_BPS):
            stressed = (market.spot_paise * (10000 + shock) + 5000) // 10000
            intrinsic = max(
                0, stressed - c.strike_paise if c.kind == "CE" else c.strike_paise - stressed
            )
            losses[c.expiry][i] += intrinsic * leg.quantity * (-1 if long else 1)
    stress = sum(max(0, max(row)) for row in losses.values())
    return debit + addon + stress, {
        "long_premium_paise": debit,
        "short_addon_paise": addon,
        "stress_loss_paise": stress,
        "spot_shocks_bps": SHOCK_BPS,
        "signed_loss_by_expiry_paise": {d.isoformat(): row for d, row in sorted(losses.items())},
    }


def peak_requirement(legs, market, contracts):
    return max(requirement(legs[:i], market, contracts)[0] for i in range(1, len(legs) + 1))


def modeled(legs, market, contracts):
    required, evidence = requirement(legs, market, contracts)
    gross = sum(requirement([leg], market, contracts)[0] for leg in legs)
    return dict(
        gross_paise=gross,
        required_paise=required,
        incremental_paise=required,
        offset_paise=gross - required,
        peak_paise=peak_requirement(legs, market, contracts),
        ordering="Maximum modeled requirement over submitted prefixes.",
        evidence=evidence,
    )


def rank(request, market, contracts, baseline):
    limits = request.constraint
    legs = request.legs
    units = sum(leg.quantity for leg in legs)
    used = {leg.instrument_id for leg in legs}
    shorts = [contracts[leg.instrument_id] for leg in legs if leg.side == "SELL"]
    net_short = defaultdict(int)
    for leg in legs:
        c = contracts[leg.instrument_id]
        net_short[c.expiry, c.kind] += leg.quantity * (1 if leg.side == "SELL" else -1)
    rows = []

    def append(added, debit):
        ordered = legs + ([added] if added else [])
        required = requirement(ordered, market, contracts)[0]
        rows.append(
            MarginScenario(
                schema_version="1.0",
                scenario_id=stable_id(
                    "scenario", [market.snapshot_id, [x.model_dump() for x in ordered]]
                ),
                added_leg=added,
                gross_units=sum(x.quantity for x in ordered),
                added_premium_paise=debit,
                required_paise=required,
                change_from_baseline_paise=required - baseline,
                peak_paise=peak_requirement(ordered, market, contracts),
            )
        )

    if units <= limits.max_gross_units:
        append(None, 0)
    for c in contracts.values():
        if (
            len(legs) == 8
            or c.instrument_id in used
            or not any(
                (s.kind, s.expiry) == (c.kind, c.expiry)
                and (
                    c.strike_paise > s.strike_paise
                    if c.kind == "CE"
                    else c.strike_paise < s.strike_paise
                )
                for s in shorts
            )
        ):
            continue
        for lots in range(1, limits.max_added_lots + 1):
            qty = lots * c.lot_units
            debit = qty * c.premium_paise
            if (
                qty > net_short[c.expiry, c.kind]
                or units + qty > limits.max_gross_units
                or debit > limits.max_added_premium_paise
            ):
                break
            append(Leg(instrument_id=c.instrument_id, side="BUY", quantity=qty), debit)
    return sorted(rows, key=lambda r: (r.required_paise, r.added_premium_paise, r.scenario_id))

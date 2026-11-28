"""Independent, fixed-capital multi-leg trials using fully funded premiums and gross short margin."""

from dataclasses import asdict

from .domain import ExpirySettlement, LegFill, leg_key, require, stamp


def effective_rule(rules, at):
    return next(r for r in reversed(rules) if r.effective_at <= at)


def match(store, contract, at, side, wanted, strategy, rules, max_age, fill_id, closing=False):
    quote = store.quote(contract.id, at)
    if quote is None:
        return None, "MISSING_QUOTE"
    age = int((stamp(at) - stamp(quote.observed_at)).total_seconds())
    if age > max_age:
        return None, "STALE_INPUT"
    if quote.bid is None or quote.ask is None:
        return None, "INCOMPLETE_SPREAD"
    buy = side == "buy"
    depth = quote.ask_lots if buy else quote.bid_lots
    if depth is None:
        return None, "UNKNOWN_DEPTH"
    lots = min(wanted, depth * strategy.depth_percent // 100)
    price = (
        quote.ask + contract.tick * strategy.adverse_ticks
        if buy
        else quote.bid - contract.tick * strategy.adverse_ticks
    )
    if not lots or price <= 0:
        return None, "NO_LIQUIDITY"
    units = lots * contract.lot
    rule = effective_rule(rules, at)
    fee = rule.per_fill + rule.per_unit * units
    cash = (-1 if buy else 1) * price * units - fee
    margin = 0 if buy or closing else units * rule.short_margin_per_unit
    fill = LegFill(
        fill_id, at, contract.id, quote.id, age, side, lots, units, price, fee, cash, margin
    )
    return fill, "INSUFFICIENT_DEPTH" if lots < wanted else None


def settle(contract, fill, fixing, method):
    sign = 1 if fill.side == "buy" else -1
    direction = 1 if contract.right == "CE" else -1
    intrinsic = max(0, direction * (fixing.spot - contract.strike))
    value = intrinsic * sign * fill.units
    shares = direction * sign * fill.units if method == "physical" and intrinsic else 0
    cash = value if method == "cash" else -shares * contract.strike
    return ExpirySettlement(
        fill.id + ".expiry", contract.id, fixing.id, fixing.ingested_at, method, shares, cash, value
    )


def trial(store, config, rules, intent, strategy, horizon):
    prefix = f"{intent.id}/{strategy.id}"
    capital = config["capital"]
    cash = capital
    margin = 0
    positions = []
    fills = []
    issues = []
    settlements = []
    wanted = sum(leg["lots"] for leg in intent.legs)
    quoted_legs = 0
    at = intent.decision_at
    max_age = config["max_quote_age_seconds"]
    selected_contracts = set()
    for n, leg in enumerate(intent.legs):
        c = store.select(leg, intent.expiry, at)
        fill = None
        if c is None:
            reason = "NO_ELIGIBLE_CONTRACT"
        else:
            require(
                c.contract_id not in selected_contracts, "selectors resolve to the same contract"
            )
            selected_contracts.add(c.contract_id)
            fill, reason = match(
                store,
                c,
                at,
                leg["side"],
                leg["lots"],
                strategy,
                rules,
                max_age,
                f"{prefix}/entry/{n}",
            )
            if reason not in ("MISSING_QUOTE", "STALE_INPUT", "INCOMPLETE_SPREAD"):
                quoted_legs += 1
            if fill and cash + fill.cash < margin + fill.margin:
                fill, reason = None, "INSUFFICIENT_MARGIN"
        if reason:
            issues.append({"stage": "entry", "selector": leg_key(leg), "code": reason})
        if fill:
            cash += fill.cash
            margin += fill.margin
            positions.append((c, fill))
    if issues and strategy.policy == "atomic":
        positions = []
        cash, margin = capital, 0
    fills.extend(fill for _, fill in positions)
    lots = sum(f.lots for f in fills)
    entry = "blocked" if not lots else "full" if lots == wanted else "partial"
    entry_margin = margin
    remaining = list(positions)
    if strategy.exit == "early" and intent.exit_at <= horizon:
        for n, (c, opening) in enumerate(positions):
            current = store.contract(c.contract_id, intent.exit_at)
            close = None
            if current is None or current.id != c.id:
                reason = "CONTRACT_VERSION_CHANGED"
            else:
                close, reason = match(
                    store,
                    c,
                    intent.exit_at,
                    "sell" if opening.side == "buy" else "buy",
                    opening.lots,
                    strategy,
                    rules,
                    max_age,
                    f"{prefix}/exit/{n}",
                    closing=True,
                )
            if close and cash + close.cash < margin - opening.margin:
                reason = "INSUFFICIENT_MARGIN"
            # The exit leg is fill-or-kill. Residual open legs proceed to expiry.
            if reason:
                issues.append({"stage": "exit", "contract_id": c.contract_id, "code": reason})
            else:
                margin -= opening.margin
                cash += close.cash
                fills.append(close)
                remaining.remove((c, opening))
    unsettled = []
    for c, fill in remaining:
        fix = store.fixing(c, horizon) if c.expiry <= horizon else None
        if fix is None:
            unsettled.append(c.id)
            issues.append(
                {
                    "stage": "expiry",
                    "contract_id": c.contract_id,
                    "code": "MISSING_FIXING" if c.expiry <= horizon else "OPEN_POSITION",
                }
            )
        else:
            settlements.append(settle(c, fill, fix, config["settlement"][c.segment]))
    value = sum(s.economic_value for s in settlements)
    return {
        "id": prefix,
        "decision_at": at,
        "expiry": intent.expiry,
        "entry": entry,
        "requested_lots": wanted,
        "filled_lots": lots,
        "requested_legs": len(intent.legs),
        "quoted_legs": quoted_legs,
        "entry_margin": entry_margin,
        "issues": issues,
        "fills": [asdict(f) for f in fills],
        "settlements": [asdict(s) for s in settlements],
        "open_versions": unsettled,
        "fees": sum(f.fee for f in fills),
        "known_cash_change": cash - capital + sum(s.cash for s in settlements),
        "net_pnl": None if unsettled else cash - capital + value,
    }

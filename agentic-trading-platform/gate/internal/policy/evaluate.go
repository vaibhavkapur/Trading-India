package policy

import (
	"fmt"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

// Check categories.
const (
	CatMode       = "MODE"
	CatInstrument = "INSTRUMENT"
	CatOrder      = "ORDER"
	CatFreshness  = "FRESHNESS"
	CatSession    = "SESSION"
	CatRisk       = "RISK"
	CatCost       = "COST"
	CatFunds      = "FUNDS"
	CatCompliance = "COMPLIANCE"
)

func contains(list []string, v string) bool {
	for _, item := range list {
		if item == v {
			return true
		}
	}
	return false
}

func abs64(v int64) int64 {
	if v < 0 {
		return -v
	}
	return v
}

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339Nano) }

func inr(paise int64) string { return contract.FormatINR(paise) }

func sameInstrument(a, b contract.Instrument) bool {
	isin := (a.ISIN == nil && b.ISIN == nil) || (a.ISIN != nil && b.ISIN != nil && *a.ISIN == *b.ISIN)
	return isin && a.InstrumentKey == b.InstrumentKey && a.Exchange == b.Exchange &&
		a.Segment == b.Segment && a.Symbol == b.Symbol && a.Series == b.Series &&
		a.LotSize == b.LotSize && a.TickSizePaise == b.TickSizePaise &&
		// The name is outside the terms hash, so this comparison is what
		// ties the name the owner reads to the gate's own record.
		a.Name == b.Name
}

// Evaluate is the deterministic gate. It is a pure function of the bundle,
// the fee schedule and in: no I/O, no clock reads, no randomness. It never
// looks at the planner's rationale or at evidence content. Every applicable
// check runs, so a decision reports all violations. A check whose input is
// missing is not evaluated; the check that reports the missing input fails
// instead, which keeps the gate closed.
func Evaluate(b *Bundle, fees *FeeSchedule, in contract.DecisionInputs) contract.PolicyDecision {
	p := &in.Proposal
	checks := []contract.Check{}
	add := func(code, category string, passed bool, detail, observed, limit string) {
		checks = append(checks, contract.Check{
			Code: code, Category: category, Passed: passed, Detail: detail, Observed: observed, Limit: limit,
		})
	}

	// --- mode -----------------------------------------------------------
	modeOK := contains(b.AllowedModes, p.Mode) && p.Mode == in.GateMode
	add("MODE_PERMITTED", CatMode, modeOK,
		fmt.Sprintf("proposal mode %q; gate runs in %q; policy permits %s", p.Mode, in.GateMode, strings.Join(b.AllowedModes, ", ")),
		p.Mode, strings.Join(b.AllowedModes, ","))
	add("KILL_SWITCH_OFF", CatMode, !in.KillSwitch,
		map[bool]string{true: "kill switch is active; no order may proceed", false: "kill switch is off"}[in.KillSwitch], "", "")

	// --- instrument and order conventions ---------------------------------
	lot, tick := p.Instrument.LotSize, p.Instrument.TickSizePaise
	if in.Master == nil {
		add("INSTRUMENT_KNOWN", CatInstrument, false,
			p.Instrument.InstrumentKey+" is not in the gate's instrument master", "", "")
	} else {
		add("INSTRUMENT_KNOWN", CatInstrument, true, p.Instrument.InstrumentKey+" found in the instrument master", "", "")
		add("INSTRUMENT_MATCHES_MASTER", CatInstrument, sameInstrument(in.Master.Instrument, p.Instrument),
			"name, ISIN, series, lot size and tick size on the proposal are compared with the gate's own master record", "", "")
		add("INSTRUMENT_TRADABLE", CatInstrument, in.Master.Tradable,
			map[bool]string{true: "instrument is tradable", false: "instrument is marked not tradable"}[in.Master.Tradable], "", "")
		// Conventions always come from the gate's master, not from the agent.
		lot, tick = in.Master.Instrument.LotSize, in.Master.Instrument.TickSizePaise
	}
	add("EXCHANGE_PERMITTED", CatInstrument, contains(b.AllowedExchanges, p.Instrument.Exchange),
		"exchange must be one the policy permits", p.Instrument.Exchange, strings.Join(b.AllowedExchanges, ","))
	add("SEGMENT_PERMITTED", CatInstrument, contains(b.AllowedSegments, p.Instrument.Segment),
		"segment must be one the policy permits", p.Instrument.Segment, strings.Join(b.AllowedSegments, ","))
	add("PRODUCT_PERMITTED", CatOrder, contains(b.AllowedProducts, p.Product),
		"product must be one the policy permits", p.Product, strings.Join(b.AllowedProducts, ","))
	add("ORDER_TYPE_PERMITTED", CatOrder, contains(b.AllowedOrderTypes, p.OrderType),
		"order type must be one the policy permits", p.OrderType, strings.Join(b.AllowedOrderTypes, ","))
	add("VALIDITY_PERMITTED", CatOrder, contains(b.AllowedValidities, p.Validity),
		"validity must be one the policy permits", p.Validity, strings.Join(b.AllowedValidities, ","))
	add("QUANTITY_LOT_MULTIPLE", CatOrder, p.Quantity%lot == 0,
		"quantity must be a whole multiple of the lot size", fmt.Sprint(p.Quantity), fmt.Sprint(lot))
	if p.LimitPricePaise != nil {
		add("PRICE_ON_TICK", CatOrder, *p.LimitPricePaise%tick == 0,
			"limit price must be a whole multiple of the tick size",
			inr(*p.LimitPricePaise), inr(tick))
	}

	// --- freshness: the proposal itself -----------------------------------
	add("PROPOSAL_NOT_EXPIRED", CatFreshness, in.Now.Before(p.ExpiresAt),
		"proposal must not have expired", stamp(in.Now), stamp(p.ExpiresAt))
	maxTTL := time.Duration(b.Freshness.MaxProposalTTLSeconds) * time.Second
	add("PROPOSAL_TTL_WITHIN_LIMIT", CatFreshness, p.ExpiresAt.Sub(p.CreatedAt) <= maxTTL,
		"a proposal may not be valid for longer than the policy allows",
		p.ExpiresAt.Sub(p.CreatedAt).String(), maxTTL.String())
	skew := time.Duration(b.Freshness.MaxClockSkewMs) * time.Millisecond
	add("PROPOSAL_CLOCK_SKEW", CatFreshness, !p.CreatedAt.After(in.Now.Add(skew)),
		"proposal creation time must not be ahead of the gate clock", stamp(p.CreatedAt), stamp(in.Now))

	// --- freshness: market data read by the gate itself -------------------
	var quoteAge *int64
	q := in.Quote
	if q == nil {
		detail := "no quote is available; the order cannot be priced"
		if in.QuoteError != "" {
			detail += " (" + in.QuoteError + ")"
		}
		add("QUOTE_AVAILABLE", CatFreshness, false, detail, "", "")
	} else {
		add("QUOTE_AVAILABLE", CatFreshness, true, "quote from "+q.Source, "", "")
		age := in.Now.Sub(q.ExchangeTS).Milliseconds()
		quoteAge = &age
		add("QUOTE_FRESH", CatFreshness, age <= b.Freshness.MaxQuoteAgeMs,
			"exchange timestamp must be recent", fmt.Sprintf("%dms", age), fmt.Sprintf("%dms", b.Freshness.MaxQuoteAgeMs))
		add("QUOTE_CLOCK_SKEW", CatFreshness, age >= -b.Freshness.MaxClockSkewMs,
			"exchange timestamp must not be ahead of the gate clock", fmt.Sprintf("%dms", age), fmt.Sprintf("-%dms", b.Freshness.MaxClockSkewMs))

		drift, ok := contract.MulDivHalfUp(abs64(q.LTPPaise-p.ReferenceQuote.LTPPaise), 10_000, p.ReferenceQuote.LTPPaise)
		add("REFERENCE_PRICE_DRIFT", CatFreshness, ok && drift <= b.Limits.MaxReferenceDriftBps,
			fmt.Sprintf("last price is %s now against %s when the proposal was priced", inr(q.LTPPaise), inr(p.ReferenceQuote.LTPPaise)),
			fmt.Sprintf("%dbps", drift), fmt.Sprintf("%dbps", b.Limits.MaxReferenceDriftBps))

		if p.LimitPricePaise != nil {
			limit := *p.LimitPricePaise
			add("PRICE_WITHIN_CIRCUIT", CatOrder, limit >= q.LowerCircuitPaise && limit <= q.UpperCircuitPaise,
				"limit price must sit inside the day's price band", inr(limit),
				inr(q.LowerCircuitPaise)+" to "+inr(q.UpperCircuitPaise))
			dev, ok := contract.MulDivHalfUp(abs64(limit-q.LTPPaise), 10_000, q.LTPPaise)
			add("LIMIT_NEAR_MARKET", CatRisk, ok && dev <= b.Limits.MaxLimitDeviationBps,
				fmt.Sprintf("limit %s against last price %s", inr(limit), inr(q.LTPPaise)),
				fmt.Sprintf("%dbps", dev), fmt.Sprintf("%dbps", b.Limits.MaxLimitDeviationBps))
		}
	}

	// --- session ------------------------------------------------------------
	open, why := b.SessionState(in.Now)
	add("MARKET_SESSION_OPEN", CatSession, open, why, "", "")

	// --- risk -----------------------------------------------------------------
	add("MAX_ORDER_QUANTITY", CatRisk, p.Quantity <= b.Limits.MaxOrderQuantity,
		"order quantity limit", fmt.Sprint(p.Quantity), fmt.Sprint(b.Limits.MaxOrderQuantity))
	add("MAX_ORDER_NOTIONAL", CatRisk, p.NotionalPaise <= b.Limits.MaxOrderNotionalPaise,
		"order value limit", inr(p.NotionalPaise), inr(b.Limits.MaxOrderNotionalPaise))
	daily, ok := contract.AddCheck(in.DayNotionalPaise, p.NotionalPaise)
	add("MAX_DAILY_NOTIONAL", CatRisk, ok && daily <= b.Limits.MaxDailyNotionalPaise,
		fmt.Sprintf("value already sent today %s plus this order", inr(in.DayNotionalPaise)),
		inr(daily), inr(b.Limits.MaxDailyNotionalPaise))
	if in.Stage == contract.StagePreApproval {
		detail := "no identical live proposal in the duplicate window"
		if len(in.DuplicateProposalIDs) > 0 {
			detail = "identical live proposal(s): " + strings.Join(in.DuplicateProposalIDs, ", ")
		}
		add("NO_DUPLICATE_PROPOSAL", CatRisk, len(in.DuplicateProposalIDs) == 0, detail,
			fmt.Sprint(len(in.DuplicateProposalIDs)), fmt.Sprintf("window %ds", b.DuplicateWindowSeconds))
	}

	// --- cost -----------------------------------------------------------------
	charges := fees.Estimate(b.TradingDate(in.Now), p.Instrument.Exchange, p.Product, p.Side, p.NotionalPaise)
	if charges == nil {
		add("CHARGES_ESTIMATED", CatCost, false,
			"no charge schedule is effective on "+b.TradingDate(in.Now)+"; charges are unknown, not zero", "", "")
	} else {
		add("CHARGES_ESTIMATED", CatCost, true,
			fmt.Sprintf("estimated with schedule %s %s", charges.ScheduleID, charges.ScheduleVersion), inr(charges.TotalPaise), "")
		chargeBps, ok := contract.MulDivHalfUp(charges.TotalPaise, 10_000, p.NotionalPaise)
		add("CHARGES_WITHIN_LIMIT", CatCost, ok && chargeBps <= b.Limits.MaxChargesBps,
			"estimated charges as a share of order value", fmt.Sprintf("%dbps", chargeBps), fmt.Sprintf("%dbps", b.Limits.MaxChargesBps))
	}

	// --- funds and holdings ---------------------------------------------------
	pf := in.Portfolio
	if pf == nil {
		detail := "portfolio is unavailable; funds and holdings cannot be verified"
		if in.PortfolioError != "" {
			detail += " (" + in.PortfolioError + ")"
		}
		add("PORTFOLIO_AVAILABLE", CatFunds, false, detail, "", "")
	} else {
		add("PORTFOLIO_AVAILABLE", CatFunds, true, "portfolio snapshot loaded", "", "")
		switch p.Side {
		case contract.SideBuy:
			if charges != nil {
				need, ok := contract.AddCheck(p.NotionalPaise, charges.TotalPaise)
				add("SUFFICIENT_FUNDS", CatFunds, ok && need <= pf.AvailableFundsPaise,
					"order value plus estimated charges against available funds", inr(need), inr(pf.AvailableFundsPaise))
			}
			if q != nil {
				held, ok1 := contract.AddCheck(pf.HeldQuantity, pf.OpenBuyQuantity)
				value, ok2 := contract.MulCheck(held, q.LTPPaise)
				exposure, ok3 := contract.AddCheck(value, p.NotionalPaise)
				add("MAX_POSITION_NOTIONAL", CatRisk, ok1 && ok2 && ok3 && exposure <= b.Limits.MaxPositionNotionalPaise,
					fmt.Sprintf("existing %d plus working buys %d at last price, plus this order", pf.HeldQuantity, pf.OpenBuyQuantity),
					inr(exposure), inr(b.Limits.MaxPositionNotionalPaise))
			}
		case contract.SideSell:
			if !b.AllowShortSell {
				sellable := pf.HeldQuantity - pf.OpenSellQuantity
				add("SUFFICIENT_HOLDINGS", CatFunds, p.Quantity <= sellable,
					fmt.Sprintf("holdings %d less working sells %d; short selling is not permitted", pf.HeldQuantity, pf.OpenSellQuantity),
					fmt.Sprint(p.Quantity), fmt.Sprint(sellable))
			}
		}
	}

	// --- compliance -------------------------------------------------------------
	if b.Compliance.RequireAgentIdentity {
		add("AGENT_IDENTIFIED", CatCompliance, p.AgentID != "", "the originating agent must be identified on the order", p.AgentID, "")
	}
	add("ORDER_RATE_PER_SECOND", CatCompliance, in.OrdersLastSecond < b.Compliance.MaxOrdersPerSecond,
		"orders sent in the last second", fmt.Sprint(in.OrdersLastSecond), fmt.Sprintf("fewer than %d", b.Compliance.MaxOrdersPerSecond))
	add("ORDER_RATE_PER_MINUTE", CatCompliance, in.OrdersLastMinute < b.Compliance.MaxOrdersPerMinute,
		"orders sent in the last minute", fmt.Sprint(in.OrdersLastMinute), fmt.Sprintf("fewer than %d", b.Compliance.MaxOrdersPerMinute))
	if in.Stage == contract.StagePreExecution && b.Compliance.RequireHumanApproval {
		detail := "no verified human approval accompanies this order"
		if in.Approval != nil {
			detail = "approval " + in.Approval.ApprovalID + " by " + in.Approval.ApproverID
		}
		add("HUMAN_APPROVAL_PRESENT", CatCompliance, in.Approval != nil, detail, "", "")
	}

	violations := []string{}
	for _, c := range checks {
		if !c.Passed {
			violations = append(violations, c.Code)
		}
	}
	result := contract.ResultAllow
	if len(violations) > 0 {
		result = contract.ResultDeny
	}
	feeHash := ""
	if fees != nil {
		feeHash = fees.Hash
	}
	return contract.PolicyDecision{
		SchemaVersion:   contract.SchemaVersion,
		ProposalID:      p.ProposalID,
		TermsHash:       p.TermsHash,
		Stage:           in.Stage,
		Result:          result,
		PolicyID:        b.PolicyID,
		PolicyVersion:   b.Version,
		PolicyHash:      b.Hash,
		FeeScheduleHash: feeHash,
		Checks:          checks,
		Violations:      violations,
		Charges:         charges,
		QuoteAgeMs:      quoteAge,
		Inputs:          in,
		EvaluatedAt:     in.Now,
	}
}

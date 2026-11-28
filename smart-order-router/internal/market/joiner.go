package market

import (
	"fmt"
	"time"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/eligibility"
	"trading-india/smart-order-router/internal/fees"
)

const maxFutureSkewMs = 250

// JoinedCandidate contains all validated, synchronized point-in-time inputs for scoring a route.
type JoinedCandidate struct {
	Account             domain.BrokerAccount
	Venue               domain.Venue
	Quote               domain.BrokerQuote
	QuoteAgeMs          int64
	ReferencePricePaise int64
	SpreadBps           int64
	Health              domain.BrokerHealth
	FeeSchedule         domain.FeeSchedule
	FeeBreakdown        domain.FeeBreakdown
	RequiredMarginPaise int64
	AvailableMargin     int64
}

// JoinInputs performs M1 eligibility + M2 synchronized quote, health, fee, and margin join.
// It fails closed on any stale, missing, unknown, or unhealthy input.
func JoinInputs(
	req domain.RouteRequest,
	evalTime time.Time,
	snap domain.RoutingSnapshot,
) ([]JoinedCandidate, []domain.EligibilityDecision) {
	healthByBroker := make(map[string]domain.BrokerHealth, len(snap.Health))
	for _, h := range snap.Health {
		healthByBroker[h.Broker] = h
	}

	type quoteKey struct {
		broker  string
		venue   domain.Venue
		symbol  string
		segment domain.Segment
	}
	quoteMap := make(map[quoteKey]domain.BrokerQuote, len(snap.Quotes))
	for _, q := range snap.Quotes {
		k := quoteKey{broker: q.Broker, venue: q.Venue, symbol: q.Symbol, segment: q.Segment}
		quoteMap[k] = q
	}

	var joined []JoinedCandidate
	var decisions []domain.EligibilityDecision

	for _, acct := range snap.Accounts {
		for _, venue := range req.Instrument.AllowedVenues {
			dec := eligibility.CheckAccountVenue(req, acct, venue, snap.EntityRateLimit)
			reject := func(code domain.ErrorCode, reason string) {
				dec.Eligible = false
				dec.RejectionCodes = append(dec.RejectionCodes, code)
				dec.Reasons = append(dec.Reasons, reason)
			}

			// Health join & validation
			health, hasHealth := healthByBroker[acct.Broker]
			if !hasHealth {
				reject(domain.ErrSourceUnavailable, fmt.Sprintf("broker %s health telemetry missing", acct.Broker))
			} else {
				if health.Status == domain.HealthUnavailable {
					reject(domain.ErrBrokerUnhealthy, fmt.Sprintf("broker %s health status is UNAVAILABLE", acct.Broker))
				}
				if health.SuccessRateBps == nil || health.P95LatencyMs == nil {
					reject(domain.ErrUnknownValue, fmt.Sprintf("broker %s health metrics contain unknown (null) fields", acct.Broker))
				} else {
					if *health.SuccessRateBps < req.MinHealthScoreBps {
						reject(domain.ErrBrokerUnhealthy, fmt.Sprintf("broker %s success_rate_bps %d is below minimum %d",
							acct.Broker, *health.SuccessRateBps, req.MinHealthScoreBps))
					}
					if *health.P95LatencyMs < 0 {
						reject(domain.ErrInvalidInput, fmt.Sprintf("broker %s p95_latency_ms cannot be negative", acct.Broker))
					}
				}
			}

			// Quote join & freshness/validity checks
			qKey := quoteKey{
				broker:  acct.Broker,
				venue:   venue,
				symbol:  req.Instrument.Symbol,
				segment: req.Instrument.Segment,
			}
			quote, hasQuote := quoteMap[qKey]
			var quoteAgeMs int64
			var refPrice int64
			var spreadBps int64
			quoteOK := false

			if !hasQuote {
				reject(domain.ErrMissingQuote, fmt.Sprintf("missing quote for broker=%s venue=%s symbol=%s", acct.Broker, venue, req.Instrument.Symbol))
			} else if quote.BidPricePaise == nil || quote.AskPricePaise == nil || quote.LastPricePaise == nil {
				reject(domain.ErrUnknownValue, fmt.Sprintf("quote %s has unknown (null) price field", quote.QuoteID))
			} else if *quote.BidPricePaise <= 0 || *quote.AskPricePaise <= 0 || *quote.LastPricePaise <= 0 {
				reject(domain.ErrInvalidInput, fmt.Sprintf("quote %s contains non-positive price", quote.QuoteID))
			} else if *quote.BidPricePaise > *quote.AskPricePaise {
				reject(domain.ErrInvalidInput, fmt.Sprintf("quote %s has crossed book (bid %d > ask %d)", quote.QuoteID, *quote.BidPricePaise, *quote.AskPricePaise))
			} else {
				exchTime, err := time.Parse(time.RFC3339Nano, quote.ExchangeTimeUTC)
				if err != nil {
					reject(domain.ErrInvalidInput, fmt.Sprintf("quote %s has invalid exchange_time_utc", quote.QuoteID))
				} else {
					quoteAgeMs = evalTime.Sub(exchTime.UTC()).Milliseconds()
					if quoteAgeMs > req.MaxQuoteAgeMs {
						reject(domain.ErrStaleQuote, fmt.Sprintf("quote %s age %dms exceeds max_quote_age_ms %dms",
							quote.QuoteID, quoteAgeMs, req.MaxQuoteAgeMs))
					} else if quoteAgeMs < -maxFutureSkewMs {
						reject(domain.ErrStaleQuote, fmt.Sprintf("quote %s timestamp is %dms in the future (exceeds %dms skew tolerance)",
							quote.QuoteID, -quoteAgeMs, maxFutureSkewMs))
					} else {
						if quoteAgeMs < 0 {
							quoteAgeMs = 0
						}
						if req.Side == domain.SideBuy {
							refPrice = *quote.AskPricePaise
						} else {
							refPrice = *quote.BidPricePaise
						}
						mid := (*quote.BidPricePaise + *quote.AskPricePaise) / 2
						if mid > 0 {
							spreadBps = domain.MulDivRound(*quote.AskPricePaise-*quote.BidPricePaise, 10000, mid)
						}
						quoteOK = true
					}
				}
			}

			// Fee schedule join (effective-dated)
			sched, feeErr := fees.FindEffectiveSchedule(
				snap.FeeSchedules,
				acct.Broker,
				venue,
				req.Instrument.Segment,
				req.Product,
				evalTime,
			)
			if feeErr != nil {
				reject(feeErr.Code, feeErr.Message)
			}

			// Margin sufficiency check once quote reference price is available
			var reqMargin int64
			var feeBreakdown domain.FeeBreakdown
			if quoteOK && sched != nil {
				execPrice := refPrice
				if req.OrderType == domain.OrderTypeLimit && req.LimitPricePaise != nil {
					// Use conservative worst-case bound for margin & fee estimation:
					// BUY uses min(ask, limit) for expected fill or limit for margin reservation
					if req.Side == domain.SideBuy && *req.LimitPricePaise < execPrice {
						execPrice = *req.LimitPricePaise
					}
					if req.Side == domain.SideSell && *req.LimitPricePaise > execPrice {
						execPrice = *req.LimitPricePaise
					}
				}
				feeBreakdown = fees.EstimateCharges(*sched, req.Side, execPrice, req.Quantity)

				marginPrice := refPrice
				if req.OrderType == domain.OrderTypeLimit && req.LimitPricePaise != nil && req.Side == domain.SideBuy {
					if *req.LimitPricePaise > marginPrice {
						marginPrice = *req.LimitPricePaise
					}
				}
				reqMargin = eligibility.EstimateRequiredMarginPaise(req, marginPrice) + feeBreakdown.TotalChargesPaise
				if acct.AvailableMarginPaise != nil && *acct.AvailableMarginPaise < reqMargin {
					reject(
						domain.ErrInsufficientMargin,
						fmt.Sprintf("available margin %s is less than required %s (incl. fees)",
							domain.FormatINR(*acct.AvailableMarginPaise), domain.FormatINR(reqMargin)),
					)
				}
			}

			decisions = append(decisions, dec)
			if dec.Eligible && quoteOK && sched != nil && acct.AvailableMarginPaise != nil {
				joined = append(joined, JoinedCandidate{
					Account:             acct,
					Venue:               venue,
					Quote:               quote,
					QuoteAgeMs:          quoteAgeMs,
					ReferencePricePaise: refPrice,
					SpreadBps:           spreadBps,
					Health:              health,
					FeeSchedule:         *sched,
					FeeBreakdown:        feeBreakdown,
					RequiredMarginPaise: reqMargin,
					AvailableMargin:     *acct.AvailableMarginPaise,
				})
			}
		}
	}

	return joined, decisions
}

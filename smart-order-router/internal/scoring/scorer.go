package scoring

import (
	"fmt"
	"math/big"
	"sort"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/market"
)

// AllInCostPaise computes the comparable net cost in paise for ranking.
// For BUY: notional + total charges (lower is better).
// For SELL: -(notional - total charges) (lower value = higher net proceeds = better).
func AllInCostPaise(side domain.Side, refPricePaise, qty, chargesPaise int64) int64 {
	notional := refPricePaise * qty
	if side == domain.SideBuy {
		return notional + chargesPaise
	}
	return -(notional - chargesPaise)
}

// ScoreAndRank deterministically scores all joined eligible candidates and sorts them with a total tie-break order.
func ScoreAndRank(
	req domain.RouteRequest,
	candidates []market.JoinedCandidate,
	weights domain.ScoreWeights,
) []domain.CandidateEvaluation {
	if len(candidates) == 0 {
		return nil
	}

	allInCosts := make([]int64, len(candidates))
	bestAllIn := int64(0)
	for i, c := range candidates {
		cost := AllInCostPaise(req.Side, c.ReferencePricePaise, req.Quantity, c.FeeBreakdown.TotalChargesPaise)
		allInCosts[i] = cost
		if i == 0 || cost < bestAllIn {
			bestAllIn = cost
		}
	}

	evals := make([]domain.CandidateEvaluation, len(candidates))
	for i, c := range candidates {
		notional := c.ReferencePricePaise * req.Quantity
		if notional <= 0 {
			notional = 1
		}
		deltaCost := allInCosts[i] - bestAllIn
		deltaPPM := domain.MulDivRound(deltaCost, 1000000, notional)
		costScore := clamp(100000-deltaPPM*25, 0, 100000)

		spreadScore := clamp(100000-c.SpreadBps*2000, 0, 100000)

		p95 := *c.Health.P95LatencyMs
		latencyScore := clamp(100000-p95*200, 0, 100000)

		var headroomBps int64
		if c.RequiredMarginPaise > 0 {
			excess := c.AvailableMargin - c.RequiredMarginPaise
			if excess > 0 {
				headroomBps = domain.MulDivRound(excess, 10000, c.RequiredMarginPaise)
				if headroomBps > 10000 {
					headroomBps = 10000
				}
			}
		}
		marginScore := clamp(50000+headroomBps*5, 0, 100000)

		successBps := *c.Health.SuccessRateBps
		healthScore := successBps * 10
		if c.Health.Status == domain.HealthDegraded {
			healthScore -= 15000
		}
		healthScore = clamp(healthScore, 0, 100000)

		totalScore := weightedScore(costScore, spreadScore, latencyScore, marginScore, healthScore, weights)

		tieBreakKey := fmt.Sprintf("score=%06d|cost=%d|age=%06d|lat=%06d|%s|%s|%s",
			totalScore, allInCosts[i], c.QuoteAgeMs, p95, c.Account.Broker, c.Venue, c.Account.AccountAlias)

		displayAllIn := allInCosts[i]
		if req.Side == domain.SideSell {
			displayAllIn = -allInCosts[i] // net proceeds in INR
		}

		evals[i] = domain.CandidateEvaluation{
			Broker:        c.Account.Broker,
			AccountAlias:  c.Account.AccountAlias,
			Venue:         c.Venue,
			QuoteID:       c.Quote.QuoteID,
			QuoteSource:   c.Quote.Source,
			QuoteAgeMs:    c.QuoteAgeMs,
			FeeScheduleID: c.FeeSchedule.ScheduleID,
			HealthStatus:  c.Health.Status,
			Score: domain.RouteScore{
				CostScore:            costScore,
				SpreadScore:          spreadScore,
				LatencyScore:         latencyScore,
				MarginScore:          marginScore,
				HealthScore:          healthScore,
				TotalScore:           totalScore,
				Weights:              weights,
				ReferencePricePaise:  c.ReferencePricePaise,
				EstimatedAllInPaise:  allInCosts[i],
				EstimatedAllInINR:    domain.FormatINR(displayAllIn),
				EstimatedFeesPaise:   c.FeeBreakdown.TotalChargesPaise,
				FeeBreakdown:         c.FeeBreakdown,
				SpreadBps:            c.SpreadBps,
				QuoteAgeMs:           c.QuoteAgeMs,
				P95LatencyMs:         p95,
				RequiredMarginPaise:  c.RequiredMarginPaise,
				AvailableMarginPaise: c.AvailableMargin,
				MarginHeadroomBps:    headroomBps,
				HealthSuccessBps:     successBps,
				TieBreakKey:          tieBreakKey,
			},
		}
	}

	// Stable, total deterministic ordering invariant to input permutation.
	sort.Slice(evals, func(i, j int) bool {
		a, b := evals[i], evals[j]
		if a.Score.TotalScore != b.Score.TotalScore {
			return a.Score.TotalScore > b.Score.TotalScore
		}
		if a.Score.EstimatedAllInPaise != b.Score.EstimatedAllInPaise {
			return a.Score.EstimatedAllInPaise < b.Score.EstimatedAllInPaise
		}
		if a.Score.QuoteAgeMs != b.Score.QuoteAgeMs {
			return a.Score.QuoteAgeMs < b.Score.QuoteAgeMs
		}
		if a.Score.P95LatencyMs != b.Score.P95LatencyMs {
			return a.Score.P95LatencyMs < b.Score.P95LatencyMs
		}
		if a.Broker != b.Broker {
			return a.Broker < b.Broker
		}
		if a.Venue != b.Venue {
			return a.Venue < b.Venue
		}
		return a.AccountAlias < b.AccountAlias
	})

	for i := range evals {
		evals[i].Rank = i + 1
	}
	return evals
}

func weightedScore(cost, spread, latency, margin, health int64, w domain.ScoreWeights) int64 {
	sum := big.NewInt(0)
	addTerm := func(score, weight int64) {
		term := new(big.Int).Mul(big.NewInt(score), big.NewInt(weight))
		sum.Add(sum, term)
	}
	addTerm(cost, w.CostBps)
	addTerm(spread, w.SpreadBps)
	addTerm(latency, w.LatencyBps)
	addTerm(margin, w.MarginBps)
	addTerm(health, w.HealthBps)

	denom := big.NewInt(10000)
	half := big.NewInt(5000)
	sum.Add(sum, half)
	return new(big.Int).Quo(sum, denom).Int64()
}

func clamp(v, lo, hi int64) int64 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}

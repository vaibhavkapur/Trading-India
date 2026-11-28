package router

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sort"
	"strings"
	"time"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/market"
	"trading-india/smart-order-router/internal/scoring"
)

// Engine evaluates RouteRequests against point-in-time RoutingSnapshots.
type Engine struct {
	DefaultPolicyID string
	DefaultWeights  domain.ScoreWeights
}

func NewEngine() *Engine {
	return &Engine{
		DefaultPolicyID: "balanced_v1",
		DefaultWeights:  domain.DefaultWeights(),
	}
}

// Route executes the full M1->M2->M3->M5 decision pipeline with bounded context cancellation.
func (e *Engine) Route(
	ctx context.Context,
	req domain.RouteRequest,
	snap domain.RoutingSnapshot,
) domain.RouteDecision {
	if ctx.Err() != nil {
		now := time.Now().UTC()
		return e.rejectedDecision(req, now, domain.ErrDeadlineExceeded, "routing context cancelled or deadline exceeded")
	}

	evalTime, valErr := domain.ValidateRouteRequest(req)
	if valErr != nil {
		now := time.Now().UTC()
		return e.rejectedDecision(req, now, valErr.Code, valErr.Message)
	}

	policyID := req.PolicyID
	if strings.TrimSpace(policyID) == "" {
		policyID = e.DefaultPolicyID
	}
	weights := e.DefaultWeights
	if req.Weights != nil {
		weights = *req.Weights
	}

	joined, eligDecisions := market.JoinInputs(req, evalTime, snap)
	// Sort eligibility decisions deterministically for stable output regardless of account slice order.
	sort.Slice(eligDecisions, func(i, j int) bool {
		if eligDecisions[i].Broker != eligDecisions[j].Broker {
			return eligDecisions[i].Broker < eligDecisions[j].Broker
		}
		if eligDecisions[i].AccountAlias != eligDecisions[j].AccountAlias {
			return eligDecisions[i].AccountAlias < eligDecisions[j].AccountAlias
		}
		return eligDecisions[i].Venue < eligDecisions[j].Venue
	})

	decID := stableDecisionID(req, evalTime)
	dec := domain.RouteDecision{
		SchemaVersion:        domain.SchemaVersionV1,
		DecisionID:           decID,
		RequestID:            req.RequestID,
		CorrelationID:        req.CorrelationID,
		ClientOrderID:        req.ClientOrderID,
		ExecutionMode:        req.ExecutionMode,
		PolicyID:             policyID,
		DecidedAtUTC:         evalTime.Format(time.RFC3339Nano),
		DecidedAtIST:         domain.FormatIST(evalTime),
		EligibilityDecisions: eligDecisions,
		FallbackPolicy:       buildFallbackPolicy(nil),
		Disclaimer:           domain.ExecutionDisclaimer,
	}

	if len(joined) == 0 {
		dec.Status = domain.StatusNoRoute
		dec.ErrorCode = primaryNoRouteCode(eligDecisions)
		dec.Rationale = buildNoRouteRationale(req, eligDecisions, dec.ErrorCode)
		return dec
	}

	ranked := scoring.ScoreAndRank(req, joined, weights)
	winner := ranked[0]

	dec.Status = domain.StatusRouted
	dec.SelectedRoute = &winner
	dec.RankedCandidates = ranked
	dec.FallbackPolicy = buildFallbackPolicy(ranked)
	dec.Rationale = buildRoutedRationale(req, ranked, eligDecisions)
	dec.SensitivityAnalysis = runSensitivityAnalysis(req, joined, winner, weights)

	return dec
}

func (e *Engine) rejectedDecision(req domain.RouteRequest, ts time.Time, code domain.ErrorCode, msg string) domain.RouteDecision {
	return domain.RouteDecision{
		SchemaVersion:  domain.SchemaVersionV1,
		DecisionID:     stableDecisionID(req, ts),
		RequestID:      req.RequestID,
		CorrelationID:  req.CorrelationID,
		ClientOrderID:  req.ClientOrderID,
		ExecutionMode:  req.ExecutionMode,
		PolicyID:       req.PolicyID,
		Status:         domain.StatusRejected,
		ErrorCode:      code,
		DecidedAtUTC:   ts.Format(time.RFC3339Nano),
		DecidedAtIST:   domain.FormatIST(ts),
		Rationale:      []string{fmt.Sprintf("Request rejected at validation boundary (%s): %s", code, msg)},
		FallbackPolicy: buildFallbackPolicy(nil),
		Disclaimer:     domain.ExecutionDisclaimer,
	}
}

func buildFallbackPolicy(ranked []domain.CandidateEvaluation) domain.FallbackPolicy {
	var order []string
	for i := 1; i < len(ranked); i++ {
		order = append(order, fmt.Sprintf("%s:%s:%s", ranked[i].Broker, ranked[i].Venue, ranked[i].AccountAlias))
	}
	maxAttempts := len(order)
	if maxAttempts > 2 {
		maxAttempts = 2
	}
	return domain.FallbackPolicy{
		AllowFallbackOnPreSubmitReject: len(order) > 0,
		AllowFallbackOnAmbiguousAck:    false,
		MaxFallbackAttempts:            maxAttempts,
		FallbackOrder:                  order,
		AmbiguousAckRule:               "NEVER retry or reroute through another broker on ambiguous acknowledgment; lock client_order_id in UNKNOWN_PENDING_RECONCILIATION until reconciled.",
	}
}

func buildRoutedRationale(
	req domain.RouteRequest,
	ranked []domain.CandidateEvaluation,
	elig []domain.EligibilityDecision,
) []string {
	top := ranked[0]
	var lines []string
	lines = append(lines, fmt.Sprintf(
		"Selected %s (%s) on %s for %s %d %s [%s/%s] with total score %d/100000 (cost=%d, spread=%d, latency=%d, margin=%d, health=%d).",
		top.Broker, top.AccountAlias, top.Venue, req.Side, req.Quantity, req.Instrument.Symbol,
		req.Instrument.Segment, req.Product, top.Score.TotalScore,
		top.Score.CostScore, top.Score.SpreadScore, top.Score.LatencyScore, top.Score.MarginScore, top.Score.HealthScore,
	))
	lines = append(lines, fmt.Sprintf(
		"Estimated charges %s (schedule %s v%s), reference price %s, spread %d bps, quote age %dms, broker p95 latency %dms, health %d bps (%s).",
		top.Score.FeeBreakdown.TotalChargesINR, top.Score.FeeBreakdown.ScheduleID, top.Score.FeeBreakdown.ScheduleVersion,
		domain.FormatINR(top.Score.ReferencePricePaise), top.Score.SpreadBps, top.Score.QuoteAgeMs,
		top.Score.P95LatencyMs, top.Score.HealthSuccessBps, top.HealthStatus,
	))
	if len(ranked) > 1 {
		runner := ranked[1]
		diff := top.Score.TotalScore - runner.Score.TotalScore
		if diff == 0 {
			lines = append(lines, fmt.Sprintf(
				"Tied on score (%d) with runner-up %s (%s) on %s; resolved deterministically via tie-break key (%s < %s).",
				top.Score.TotalScore, runner.Broker, runner.AccountAlias, runner.Venue,
				top.Score.TieBreakKey, runner.Score.TieBreakKey,
			))
		} else {
			lines = append(lines, fmt.Sprintf(
				"Outscored runner-up %s (%s) on %s by +%d points (runner-up total=%d, charges=%s, p95=%dms).",
				runner.Broker, runner.AccountAlias, runner.Venue, diff,
				runner.Score.TotalScore, runner.Score.FeeBreakdown.TotalChargesINR, runner.Score.P95LatencyMs,
			))
		}
	}
	rejectedCount := 0
	for _, d := range elig {
		if !d.Eligible {
			rejectedCount++
		}
	}
	if rejectedCount > 0 {
		lines = append(lines, fmt.Sprintf(
			"Excluded %d of %d candidate account-venue pairs due to eligibility, freshness, margin, capability, health, or rate-limit gates.",
			rejectedCount, len(elig),
		))
	}
	lines = append(lines, domain.ExecutionDisclaimer)
	return lines
}

func buildNoRouteRationale(req domain.RouteRequest, elig []domain.EligibilityDecision, primary domain.ErrorCode) []string {
	lines := []string{
		fmt.Sprintf("No eligible route available for %s %d %s (%s/%s); primary cause: %s.",
			req.Side, req.Quantity, req.Instrument.Symbol, req.Instrument.Segment, req.Product, primary),
	}
	for _, d := range elig {
		if !d.Eligible {
			lines = append(lines, fmt.Sprintf("Rejected %s (%s) on %s: %s",
				d.Broker, d.AccountAlias, d.Venue, strings.Join(d.Reasons, "; ")))
		}
	}
	lines = append(lines, domain.ExecutionDisclaimer)
	return lines
}

func primaryNoRouteCode(elig []domain.EligibilityDecision) domain.ErrorCode {
	if len(elig) == 0 {
		return domain.ErrNoEligibleRoute
	}
	priority := []domain.ErrorCode{
		domain.ErrRateLimitEvasionBlocked,
		domain.ErrRateLimitExceeded,
		domain.ErrInsufficientMargin,
		domain.ErrStaleQuote,
		domain.ErrMissingQuote,
		domain.ErrUnknownValue,
		domain.ErrBrokerUnhealthy,
		domain.ErrMissingFeeSchedule,
		domain.ErrMissingCapability,
		domain.ErrPermissionDenied,
		domain.ErrUnsupportedMode,
		domain.ErrSourceUnavailable,
	}
	present := map[domain.ErrorCode]bool{}
	for _, d := range elig {
		for _, c := range d.RejectionCodes {
			present[c] = true
		}
	}
	for _, p := range priority {
		if present[p] {
			return p
		}
	}
	return domain.ErrNoEligibleRoute
}

func runSensitivityAnalysis(
	req domain.RouteRequest,
	joined []market.JoinedCandidate,
	primary domain.CandidateEvaluation,
	baseWeights domain.ScoreWeights,
) []domain.SensitivityCase {
	if len(joined) == 0 {
		return nil
	}
	var cases []domain.SensitivityCase
	addWeightCase := func(name, desc string, w domain.ScoreWeights) {
		r := scoring.ScoreAndRank(req, joined, w)
		top := r[0]
		cases = append(cases, domain.SensitivityCase{
			ScenarioName:       name,
			Description:        desc,
			TopBroker:          top.Broker,
			TopVenue:           top.Venue,
			TopAccountAlias:    top.AccountAlias,
			TopScore:           top.Score.TotalScore,
			ChangedFromPrimary: top.Broker != primary.Broker || top.Venue != primary.Venue || top.AccountAlias != primary.AccountAlias,
		})
	}

	addWeightCase("cost_priority", "Weight shift: 70% cost, 10% spread, 5% latency, 5% margin, 10% health",
		domain.ScoreWeights{CostBps: 7000, SpreadBps: 1000, LatencyBps: 500, MarginBps: 500, HealthBps: 1000})
	addWeightCase("health_priority", "Weight shift: 15% cost, 10% spread, 15% latency, 10% margin, 50% health",
		domain.ScoreWeights{CostBps: 1500, SpreadBps: 1000, LatencyBps: 1500, MarginBps: 1000, HealthBps: 5000})
	addWeightCase("latency_priority", "Weight shift: 15% cost, 15% spread, 50% latency, 5% margin, 15% health",
		domain.ScoreWeights{CostBps: 1500, SpreadBps: 1500, LatencyBps: 5000, MarginBps: 500, HealthBps: 1500})

	// Perturbation 4: +50% + Rs 20 fee shock on primary winner's broker
	feeShocked := make([]market.JoinedCandidate, len(joined))
	copy(feeShocked, joined)
	for i := range feeShocked {
		if feeShocked[i].Account.Broker == primary.Broker {
			extra := domain.MulDivRound(feeShocked[i].FeeBreakdown.TotalChargesPaise, 5000, 10000) + 2000
			feeShocked[i].FeeBreakdown.TotalChargesPaise += extra
			feeShocked[i].FeeBreakdown.TotalChargesINR = domain.FormatINR(feeShocked[i].FeeBreakdown.TotalChargesPaise)
		}
	}
	rFee := scoring.ScoreAndRank(req, feeShocked, baseWeights)
	topFee := rFee[0]
	cases = append(cases, domain.SensitivityCase{
		ScenarioName:       "primary_fee_shock",
		Description:        fmt.Sprintf("Increase %s fees by +50%% plus ₹20.00 under baseline weights", primary.Broker),
		TopBroker:          topFee.Broker,
		TopVenue:           topFee.Venue,
		TopAccountAlias:    topFee.AccountAlias,
		TopScore:           topFee.Score.TotalScore,
		ChangedFromPrimary: topFee.Broker != primary.Broker || topFee.Venue != primary.Venue || topFee.AccountAlias != primary.AccountAlias,
	})

	// Perturbation 5: Health degradation on primary winner's broker
	healthShocked := make([]market.JoinedCandidate, len(joined))
	copy(healthShocked, joined)
	for i := range healthShocked {
		if healthShocked[i].Account.Broker == primary.Broker {
			healthShocked[i].Health.Status = domain.HealthDegraded
			degradedSuccess := *healthShocked[i].Health.SuccessRateBps - 400
			if degradedSuccess < 0 {
				degradedSuccess = 0
			}
			healthShocked[i].Health.SuccessRateBps = &degradedSuccess
		}
	}
	rHealth := scoring.ScoreAndRank(req, healthShocked, baseWeights)
	topHealth := rHealth[0]
	cases = append(cases, domain.SensitivityCase{
		ScenarioName:       "primary_health_degraded",
		Description:        fmt.Sprintf("Degrade %s status to DEGRADED and -400 bps success rate under baseline weights", primary.Broker),
		TopBroker:          topHealth.Broker,
		TopVenue:           topHealth.Venue,
		TopAccountAlias:    topHealth.AccountAlias,
		TopScore:           topHealth.Score.TotalScore,
		ChangedFromPrimary: topHealth.Broker != primary.Broker || topHealth.Venue != primary.Venue || topHealth.AccountAlias != primary.AccountAlias,
	})

	return cases
}

func stableDecisionID(req domain.RouteRequest, evalTime time.Time) string {
	h := sha256.Sum256([]byte(fmt.Sprintf("%s|%s|%s|%s",
		req.RequestID, req.ClientOrderID, req.PolicyID, evalTime.UTC().Format(time.RFC3339Nano))))
	return "dec-" + hex.EncodeToString(h[:8])
}

package gateway

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sync"
	"time"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/store"
)

// SimulatedOutcome controls deterministic paper gateway behavior for testing & demos.
type SimulatedOutcome string

const (
	OutcomeFilled          SimulatedOutcome = "FILLED"
	OutcomeOpen            SimulatedOutcome = "OPEN"
	OutcomePreSubmitReject SimulatedOutcome = "PRE_SUBMIT_REJECT"
	OutcomeAmbiguousAck    SimulatedOutcome = "AMBIGUOUS_ACK"
)

// PaperGateway executes RouteDecisions in fixture/paper/sandbox-simulated mode
// while enforcing idempotency, read-only guards, and the strict ambiguous-ack no-reroute invariant.
type PaperGateway struct {
	mu     sync.Mutex
	store  store.JournalStore
	faults map[string]SimulatedOutcome // keyed by broker or "broker:venue"
	clock  func() time.Time
}

func NewPaperGateway(journal store.JournalStore) *PaperGateway {
	return &PaperGateway{
		store:  journal,
		faults: make(map[string]SimulatedOutcome),
		clock:  func() time.Time { return time.Now().UTC() },
	}
}

func (g *PaperGateway) SetClock(fn func() time.Time) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.clock = fn
}

// SetBrokerOutcome configures deterministic simulated behavior for a broker (e.g. "zerodha" or "zerodha:NSE").
func (g *PaperGateway) SetBrokerOutcome(key string, outcome SimulatedOutcome) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.faults[key] = outcome
}

// Execute dispatches a RouteDecision to the paper gateway with fail-closed safety invariants:
// 1. Blocks live_read_only writes.
// 2. Blocks any reroute/retry if ClientOrderID is locked in UNKNOWN_PENDING_RECONCILIATION.
// 3. Returns idempotent report if ClientOrderID was already accepted.
// 4. Allows bounded fallback ONLY on clean PRE_SUBMIT_REJECT, NEVER on AMBIGUOUS_ACK.
func (g *PaperGateway) Execute(ctx context.Context, dec domain.RouteDecision) domain.ExecutionReport {
	g.mu.Lock()
	defer g.mu.Unlock()

	now := g.clock().UTC()
	report := domain.ExecutionReport{
		SchemaVersion:  domain.SchemaVersionV1,
		ReportID:       stableReportID(dec.DecisionID, dec.ClientOrderID, now),
		DecisionID:     dec.DecisionID,
		ClientOrderID:  dec.ClientOrderID,
		CorrelationID:  dec.CorrelationID,
		ExecutionMode:  dec.ExecutionMode,
		GeneratedAtUTC: now.Format(time.RFC3339Nano),
		GeneratedAtIST: domain.FormatIST(now),
		IsPaperOrder:   true,
	}

	if ctx.Err() != nil {
		report.FinalState = domain.DispatchRejectedPreSubmit
		report.ErrorCode = domain.ErrDeadlineExceeded
		report.Explanation = "execution context cancelled before dispatch"
		return report
	}

	if g.store != nil {
		_ = g.store.SaveDecision(dec)
	}

	// Fail closed for read-only or unsupported execution modes.
	if dec.ExecutionMode == domain.ModeLiveReadOnly {
		report.FinalState = domain.DispatchRejectedPreSubmit
		report.ErrorCode = domain.ErrPermissionDenied
		report.Explanation = "execution mode live_read_only forbids order dispatch"
		return report
	}
	if err := domain.ValidateExecutionMode(dec.ExecutionMode); err != nil {
		report.FinalState = domain.DispatchRejectedPreSubmit
		report.ErrorCode = err.Code
		report.Explanation = err.Message
		return report
	}

	// Check durable journal for prior ambiguous-ack lock or idempotent acceptance.
	if g.store != nil {
		if existing, ok := g.store.GetDispatch(dec.ClientOrderID); ok {
			if existing.AmbiguousLocked || existing.State == domain.DispatchUnknownPendingRecon {
				report.FinalState = domain.DispatchUnknownPendingRecon
				report.AmbiguousLocked = true
				report.SelectedBroker = existing.Broker
				report.SelectedVenue = existing.Venue
				report.ErrorCode = domain.ErrAmbiguousAckNoReroute
				report.Explanation = fmt.Sprintf(
					"client_order_id %s is locked in UNKNOWN_PENDING_RECONCILIATION after ambiguous ack on %s/%s; retry or reroute through another broker is strictly forbidden until reconciled.",
					dec.ClientOrderID, existing.Broker, existing.Venue,
				)
				return report
			}
			if existing.State == domain.DispatchAcceptedFilled || existing.State == domain.DispatchAcceptedOpen || existing.State == domain.DispatchReconciledConfirmed {
				report.FinalState = existing.State
				report.SelectedBroker = existing.Broker
				report.SelectedVenue = existing.Venue
				report.Explanation = fmt.Sprintf("idempotent replay: client_order_id %s already accepted on %s/%s (%s)",
					dec.ClientOrderID, existing.Broker, existing.Venue, existing.BrokerOrderID)
				return report
			}
		}
	}

	if dec.Status != domain.StatusRouted || len(dec.RankedCandidates) == 0 {
		report.FinalState = domain.DispatchRejectedPreSubmit
		report.ErrorCode = dec.ErrorCode
		if report.ErrorCode == "" {
			report.ErrorCode = domain.ErrNoEligibleRoute
		}
		report.Explanation = fmt.Sprintf("route decision status is %s (%s); no dispatch attempted", dec.Status, report.ErrorCode)
		return report
	}

	maxTotalAttempts := 1
	if dec.FallbackPolicy.AllowFallbackOnPreSubmitReject {
		maxTotalAttempts += dec.FallbackPolicy.MaxFallbackAttempts
	}
	if maxTotalAttempts > len(dec.RankedCandidates) {
		maxTotalAttempts = len(dec.RankedCandidates)
	}

	for idx := 0; idx < maxTotalAttempts; idx++ {
		cand := dec.RankedCandidates[idx]
		outcome := g.resolveOutcome(cand.Broker, cand.Venue)
		ts := g.clock().UTC()

		attempt := domain.ExecutionAttempt{
			AttemptNumber: idx + 1,
			Broker:        cand.Broker,
			Venue:         cand.Venue,
			AccountAlias:  cand.AccountAlias,
			TimestampUTC:  ts.Format(time.RFC3339Nano),
		}

		switch outcome {
		case OutcomeAmbiguousAck:
			attempt.Outcome = domain.DispatchUnknownPendingRecon
			attempt.ErrorCode = domain.ErrAmbiguousAckNoReroute
			attempt.Message = fmt.Sprintf("ambiguous acknowledgment/timeout after write dispatch to %s/%s; halting immediately with NO broker fallback", cand.Broker, cand.Venue)
			report.Attempts = append(report.Attempts, attempt)

			entry := domain.DispatchJournalEntry{
				ClientOrderID:   dec.ClientOrderID,
				DecisionID:      dec.DecisionID,
				CorrelationID:   dec.CorrelationID,
				ExecutionMode:   dec.ExecutionMode,
				Broker:          cand.Broker,
				Venue:           cand.Venue,
				AccountAlias:    cand.AccountAlias,
				State:           domain.DispatchUnknownPendingRecon,
				AttemptCount:    idx + 1,
				AmbiguousLocked: true,
				LastErrorCode:   domain.ErrAmbiguousAckNoReroute,
				Message:         attempt.Message,
				UpdatedAtUTC:    ts.Format(time.RFC3339Nano),
			}
			if g.store != nil {
				_ = g.store.SaveDispatch(entry)
			}

			report.FinalState = domain.DispatchUnknownPendingRecon
			report.AmbiguousLocked = true
			report.SelectedBroker = cand.Broker
			report.SelectedVenue = cand.Venue
			report.ErrorCode = domain.ErrAmbiguousAckNoReroute
			report.Explanation = attempt.Message
			return report

		case OutcomePreSubmitReject:
			attempt.Outcome = domain.DispatchRejectedPreSubmit
			attempt.ErrorCode = domain.ErrDispatchFailed
			attempt.Message = fmt.Sprintf("clean pre-submit rejection from %s/%s (order confirmed not sent to exchange)", cand.Broker, cand.Venue)
			report.Attempts = append(report.Attempts, attempt)
			if g.store != nil {
				_ = g.store.SaveDispatch(domain.DispatchJournalEntry{
					ClientOrderID:   dec.ClientOrderID,
					DecisionID:      dec.DecisionID,
					CorrelationID:   dec.CorrelationID,
					ExecutionMode:   dec.ExecutionMode,
					Broker:          cand.Broker,
					Venue:           cand.Venue,
					AccountAlias:    cand.AccountAlias,
					State:           domain.DispatchRejectedPreSubmit,
					AttemptCount:    idx + 1,
					AmbiguousLocked: false,
					LastErrorCode:   domain.ErrDispatchFailed,
					Message:         attempt.Message,
					UpdatedAtUTC:    ts.Format(time.RFC3339Nano),
				})
			}
			// Continue loop to next fallback candidate if allowed
			continue

		case OutcomeOpen, OutcomeFilled:
			state := domain.DispatchAcceptedFilled
			if outcome == OutcomeOpen {
				state = domain.DispatchAcceptedOpen
			}
			brokerOrderID := stableBrokerOrderID(dec.ClientOrderID, cand.Broker, cand.Venue, idx+1)
			attempt.Outcome = state
			attempt.BrokerOrderID = brokerOrderID
			attempt.Message = fmt.Sprintf("paper order %s accepted on %s/%s (%s) at reference %s",
				brokerOrderID, cand.Broker, cand.Venue, cand.AccountAlias, domain.FormatINR(cand.Score.ReferencePricePaise))
			report.Attempts = append(report.Attempts, attempt)

			if g.store != nil {
				_ = g.store.SaveDispatch(domain.DispatchJournalEntry{
					ClientOrderID:   dec.ClientOrderID,
					DecisionID:      dec.DecisionID,
					CorrelationID:   dec.CorrelationID,
					ExecutionMode:   dec.ExecutionMode,
					Broker:          cand.Broker,
					Venue:           cand.Venue,
					AccountAlias:    cand.AccountAlias,
					State:           state,
					BrokerOrderID:   brokerOrderID,
					AttemptCount:    idx + 1,
					AmbiguousLocked: false,
					Message:         attempt.Message,
					UpdatedAtUTC:    ts.Format(time.RFC3339Nano),
				})
			}

			price := cand.Score.ReferencePricePaise
			fee := cand.Score.EstimatedFeesPaise
			report.FinalState = state
			report.SelectedBroker = cand.Broker
			report.SelectedVenue = cand.Venue
			report.ExecutedPrice = &price
			report.EstimatedFees = &fee
			report.Explanation = attempt.Message
			return report
		}
	}

	report.FinalState = domain.DispatchRejectedPreSubmit
	report.ErrorCode = domain.ErrDispatchFailed
	report.Explanation = fmt.Sprintf("all %d permitted dispatch attempts were rejected pre-submit", len(report.Attempts))
	return report
}

// Reconcile resolves an UNKNOWN_PENDING_RECONCILIATION journal entry after broker status verification.
func (g *PaperGateway) Reconcile(clientOrderID string, confirmed bool, brokerOrderID string) (domain.DispatchJournalEntry, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.store == nil {
		return domain.DispatchJournalEntry{}, fmt.Errorf("no journal store configured")
	}
	entry, ok := g.store.GetDispatch(clientOrderID)
	if !ok {
		return domain.DispatchJournalEntry{}, fmt.Errorf("client_order_id %s not found in journal", clientOrderID)
	}
	entry.AmbiguousLocked = false
	entry.UpdatedAtUTC = g.clock().UTC().Format(time.RFC3339Nano)
	if confirmed {
		entry.State = domain.DispatchReconciledConfirmed
		entry.BrokerOrderID = brokerOrderID
		entry.LastErrorCode = ""
		entry.Message = fmt.Sprintf("reconciled as confirmed at broker (%s)", brokerOrderID)
	} else {
		entry.State = domain.DispatchReconciledAbsent
		entry.LastErrorCode = ""
		entry.Message = "reconciled as absent at broker; order confirmed not placed"
	}
	if err := g.store.SaveDispatch(entry); err != nil {
		return domain.DispatchJournalEntry{}, err
	}
	return entry, nil
}

func (g *PaperGateway) resolveOutcome(broker string, venue domain.Venue) SimulatedOutcome {
	if out, ok := g.faults[fmt.Sprintf("%s:%s", broker, venue)]; ok {
		return out
	}
	if out, ok := g.faults[broker]; ok {
		return out
	}
	return OutcomeFilled
}

func stableReportID(decisionID, clientOrderID string, ts time.Time) string {
	h := sha256.Sum256([]byte(decisionID + "|" + clientOrderID + "|" + ts.Format(time.RFC3339Nano)))
	return "rep-" + hex.EncodeToString(h[:8])
}

func stableBrokerOrderID(clientOrderID, broker string, venue domain.Venue, attempt int) string {
	h := sha256.Sum256([]byte(fmt.Sprintf("%s|%s|%s|%d", clientOrderID, broker, venue, attempt)))
	return fmt.Sprintf("PAPER-%s-%s", broker[:3], hex.EncodeToString(h[:5]))
}

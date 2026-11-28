package scenarios_test

import (
	"context"
	"path/filepath"
	"testing"

	"trading-india/smart-order-router/internal/adapters/fixture"
	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

func loadFixtures(t *testing.T) domain.RoutingSnapshot {
	t.Helper()
	snap, err := fixture.LoadSnapshot(filepath.Join("..", "..", "fixtures"))
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	return snap
}

// Required Scenario 1: No route with insufficient margin or stale price.
func TestScenarioNoRouteInsufficientMarginOrStalePrice(t *testing.T) {
	snap := loadFixtures(t)
	eng := router.NewEngine()
	ctx := context.Background()

	// Insufficient margin: 500 RELIANCE CNC (~Rs 6.42L > max Rs 3.00L)
	marginReq := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc1-margin",
		CorrelationID: "corr-sc1-margin",
		ClientOrderID: "cid-sc1-margin",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE, domain.VenueBSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          500,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}
	decMargin := eng.Route(ctx, marginReq, snap)
	if decMargin.Status != domain.StatusNoRoute || decMargin.ErrorCode != domain.ErrInsufficientMargin {
		t.Fatalf("expected NO_ROUTE(ERR_INSUFFICIENT_MARGIN), got %s(%s)", decMargin.Status, decMargin.ErrorCode)
	}

	// Stale price: STALECO quote is 15000ms old vs 2000ms limit
	staleReq := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc1-stale",
		CorrelationID: "corr-sc1-stale",
		ClientOrderID: "cid-sc1-stale",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "STALECO",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          10,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(50050),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}
	decStale := eng.Route(ctx, staleReq, snap)
	if decStale.Status != domain.StatusNoRoute || decStale.ErrorCode != domain.ErrStaleQuote {
		t.Fatalf("expected NO_ROUTE(ERR_STALE_QUOTE), got %s(%s)", decStale.Status, decStale.ErrorCode)
	}
}

// Required Scenario 2: Equal scores have stable tie break across all input permutations.
func TestScenarioEqualScoresStableTieBreak(t *testing.T) {
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc2-tie",
		CorrelationID: "corr-sc2-tie",
		ClientOrderID: "cid-sc2-tie",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          10,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}

	buildSnap := func(brokers []string) domain.RoutingSnapshot {
		var s domain.RoutingSnapshot
		for _, b := range brokers {
			s.Accounts = append(s.Accounts, domain.BrokerAccount{
				AccountID:            "SYNTH-" + b,
				AccountAlias:         b + "-alias",
				Broker:               b,
				Status:               domain.AccountActive,
				EntitlementVerified:  true,
				StaticIPConfigured:   true,
				SupportedModes:       []domain.ExecutionMode{domain.ModeFixture},
				SupportedSegments:    []domain.Segment{domain.SegmentEQCash},
				SupportedVenues:      []domain.Venue{domain.VenueNSE},
				SupportedProducts:    []domain.Product{domain.ProductCNC},
				SupportedOrderTypes:  []domain.OrderType{domain.OrderTypeLimit},
				AvailableMarginPaise: domain.Int64Ptr(20000000),
				RateLimit:            domain.AccountRateLimit{WindowSeconds: 1, MaxOrdersPerWindow: 5, CurrentCount: 0},
			})
			s.Health = append(s.Health, domain.BrokerHealth{
				Broker:         b,
				Status:         domain.HealthHealthy,
				SuccessRateBps: domain.Int64Ptr(9900),
				ErrorRateBps:   domain.Int64Ptr(100),
				P95LatencyMs:   domain.Int64Ptr(80),
				ObservedAtUTC:  "2026-11-28T03:44:59.500Z",
				IngestedAtUTC:  "2026-11-28T03:44:59.520Z",
				Source:         "tie-test",
			})
			s.Quotes = append(s.Quotes, domain.BrokerQuote{
				QuoteID:         "q-" + b,
				Broker:          b,
				Venue:           domain.VenueNSE,
				Symbol:          "RELIANCE",
				Segment:         domain.SegmentEQCash,
				BidPricePaise:   domain.Int64Ptr(128450),
				AskPricePaise:   domain.Int64Ptr(128480),
				LastPricePaise:  domain.Int64Ptr(128465),
				ExchangeTimeUTC: "2026-11-28T03:44:59.700Z",
				IngestedAtUTC:   "2026-11-28T03:44:59.720Z",
				Source:          "tie-test",
			})
			s.FeeSchedules = append(s.FeeSchedules, domain.FeeSchedule{
				ScheduleID:         "fee-" + b,
				Version:            "2026.10.1",
				Broker:             b,
				Venue:              domain.VenueNSE,
				Segment:            domain.SegmentEQCash,
				Product:            domain.ProductCNC,
				EffectiveFrom:      "2026-04-01",
				EffectiveTo:        "2027-03-31",
				STTBpsBuy:          10,
				ExchangeTxnPer100k: 297,
				SEBIPerCrorePaise:  1000,
				GSTBps:             1800,
			})
		}
		return s
	}

	permutations := [][]string{
		{"zerodha", "upstox", "dhan"},
		{"zerodha", "dhan", "upstox"},
		{"upstox", "zerodha", "dhan"},
		{"upstox", "dhan", "zerodha"},
		{"dhan", "zerodha", "upstox"},
		{"dhan", "upstox", "zerodha"},
	}

	for _, perm := range permutations {
		dec := eng.Route(context.Background(), req, buildSnap(perm))
		if dec.Status != domain.StatusRouted || len(dec.RankedCandidates) != 3 {
			t.Fatalf("perm %v: expected 3 routed candidates, got status=%s len=%d", perm, dec.Status, len(dec.RankedCandidates))
		}
		if dec.RankedCandidates[0].Score.TotalScore != dec.RankedCandidates[1].Score.TotalScore ||
			dec.RankedCandidates[1].Score.TotalScore != dec.RankedCandidates[2].Score.TotalScore {
			t.Fatalf("perm %v: expected equal scores across all 3 candidates", perm)
		}
		// Canonical lexicographical order for exact ties: dhan < upstox < zerodha
		if dec.RankedCandidates[0].Broker != "dhan" ||
			dec.RankedCandidates[1].Broker != "upstox" ||
			dec.RankedCandidates[2].Broker != "zerodha" {
			t.Fatalf("perm %v: unstable tie break order: [%s, %s, %s]",
				perm, dec.RankedCandidates[0].Broker, dec.RankedCandidates[1].Broker, dec.RankedCandidates[2].Broker)
		}
	}
}

// Required Scenario 3: Route ranking changes with fees and health.
func TestScenarioRouteRankingChangesWithFeesAndHealth(t *testing.T) {
	snap := loadFixtures(t)
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc3-sens",
		CorrelationID: "corr-sc3-sens",
		ClientOrderID: "cid-sc3-sens",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE, domain.VenueBSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          50,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}

	baseDec := eng.Route(context.Background(), req, snap)
	if baseDec.SelectedRoute == nil {
		t.Fatalf("expected routed baseline")
	}
	baseWinner := baseDec.SelectedRoute.Broker

	// Hike fees on baseline winner
	feeSnap := snap
	feeSnap.FeeSchedules = append([]domain.FeeSchedule(nil), snap.FeeSchedules...)
	for i := range feeSnap.FeeSchedules {
		if feeSnap.FeeSchedules[i].Broker == baseWinner {
			feeSnap.FeeSchedules[i].BrokerageFlatPaise += 5000 // +Rs 50
		}
	}
	feeDec := eng.Route(context.Background(), req, feeSnap)
	if feeDec.SelectedRoute == nil || feeDec.SelectedRoute.Broker == baseWinner {
		t.Fatalf("expected winner to change from %s after +Rs 50 fee hike, got %+v", baseWinner, feeDec.SelectedRoute)
	}

	// Degrade health on baseline winner
	healthSnap := snap
	healthSnap.Health = append([]domain.BrokerHealth(nil), snap.Health...)
	for i := range healthSnap.Health {
		if healthSnap.Health[i].Broker == baseWinner {
			healthSnap.Health[i].Status = domain.HealthDegraded
			healthSnap.Health[i].SuccessRateBps = domain.Int64Ptr(8400)
			healthSnap.Health[i].P95LatencyMs = domain.Int64Ptr(250)
		}
	}
	healthDec := eng.Route(context.Background(), req, healthSnap)
	if healthDec.SelectedRoute == nil || healthDec.SelectedRoute.Broker == baseWinner {
		t.Fatalf("expected winner to change from %s after health degradation, got %+v", baseWinner, healthDec.SelectedRoute)
	}
}

// Required Scenario 4: No retry through another broker on ambiguous acknowledgment.
func TestScenarioNoRetryThroughAnotherBrokerOnAmbiguousAck(t *testing.T) {
	snap := loadFixtures(t)
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc4-ambig",
		CorrelationID: "corr-sc4-ambig",
		ClientOrderID: "cid-sc4-ambig",
		ExecutionMode: domain.ModePaper,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          20,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}

	dec := eng.Route(context.Background(), req, snap)
	if len(dec.RankedCandidates) < 2 {
		t.Fatalf("need at least 2 ranked candidates for fallback test")
	}
	primary := dec.RankedCandidates[0].Broker
	runnerUp := dec.RankedCandidates[1].Broker

	// 4a. Verify clean PRE_SUBMIT_REJECT does fall back to runner-up
	stFallback, _ := store.NewFileJournalStore("")
	gwFallback := gateway.NewPaperGateway(stFallback)
	gwFallback.SetBrokerOutcome(primary, gateway.OutcomePreSubmitReject)
	repFallback := gwFallback.Execute(context.Background(), dec)
	if repFallback.FinalState != domain.DispatchAcceptedFilled || repFallback.SelectedBroker != runnerUp || len(repFallback.Attempts) != 2 {
		t.Fatalf("clean pre-submit reject should fall back to %s: got state=%s broker=%s attempts=%d",
			runnerUp, repFallback.FinalState, repFallback.SelectedBroker, len(repFallback.Attempts))
	}

	// 4b. Verify AMBIGUOUS_ACK stops after 1 attempt, NEVER tries runner-up, and locks future reroutes
	stAmbig, _ := store.NewFileJournalStore("")
	gwAmbig := gateway.NewPaperGateway(stAmbig)
	gwAmbig.SetBrokerOutcome(primary, gateway.OutcomeAmbiguousAck)
	rep1 := gwAmbig.Execute(context.Background(), dec)
	if rep1.FinalState != domain.DispatchUnknownPendingRecon || !rep1.AmbiguousLocked || len(rep1.Attempts) != 1 {
		t.Fatalf("ambiguous ack must halt with 1 attempt and lock: got state=%s locked=%v attempts=%d",
			rep1.FinalState, rep1.AmbiguousLocked, len(rep1.Attempts))
	}
	if rep1.ErrorCode != domain.ErrAmbiguousAckNoReroute {
		t.Fatalf("expected ERR_AMBIGUOUS_ACK_NO_REROUTE, got %s", rep1.ErrorCode)
	}

	// Even if a caller tries to re-execute with a new decision pointing at runner-up for same ClientOrderID, gateway MUST block it!
	rep2 := gwAmbig.Execute(context.Background(), dec)
	if rep2.ErrorCode != domain.ErrAmbiguousAckNoReroute || len(rep2.Attempts) != 0 {
		t.Fatalf("subsequent reroute after ambiguous ack must be blocked with 0 attempts: got code=%s attempts=%d",
			rep2.ErrorCode, len(rep2.Attempts))
	}
}

// Required Scenario 5: Route policy cannot evade rate limits.
func TestScenarioRoutePolicyCannotEvadeRateLimits(t *testing.T) {
	snap := loadFixtures(t)
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "sc5-rl",
		CorrelationID: "corr-sc5-rl",
		ClientOrderID: "cid-sc5-rl",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          10,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}

	// 5a. Exhausting global entity rate limit blocks ALL brokers even though individual brokers have spare capacity.
	evasionSnap := snap
	evasionSnap.EntityRateLimit = &domain.EntityRateLimit{
		EntityID:           "retail-entity-synthetic-01",
		WindowSeconds:      1,
		MaxOrdersPerWindow: 10,
		CurrentCount:       10,
	}
	decGlobal := eng.Route(context.Background(), req, evasionSnap)
	if decGlobal.Status != domain.StatusNoRoute || decGlobal.ErrorCode != domain.ErrRateLimitEvasionBlocked {
		t.Fatalf("expected NO_ROUTE(ERR_RATE_LIMIT_EVASION_BLOCKED), got %s(%s)", decGlobal.Status, decGlobal.ErrorCode)
	}

	// 5b. Exhausting all per-account limits also returns NO_ROUTE(ERR_RATE_LIMIT_EXCEEDED).
	acctExhausted := snap
	acctExhausted.Accounts = append([]domain.BrokerAccount(nil), snap.Accounts...)
	for i := range acctExhausted.Accounts {
		acctExhausted.Accounts[i].RateLimit.CurrentCount = acctExhausted.Accounts[i].RateLimit.MaxOrdersPerWindow
	}
	decAcct := eng.Route(context.Background(), req, acctExhausted)
	if decAcct.Status != domain.StatusNoRoute || decAcct.ErrorCode != domain.ErrRateLimitExceeded {
		t.Fatalf("expected NO_ROUTE(ERR_RATE_LIMIT_EXCEEDED), got %s(%s)", decAcct.Status, decAcct.ErrorCode)
	}
}

package report

import (
	"context"
	"fmt"
	"runtime"
	"sort"
	"time"

	"trading-india/smart-order-router/internal/adapters/fixture"
	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/observability"
	"trading-india/smart-order-router/internal/replay"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

type ScenarioResult struct {
	ID       string         `json:"id"`
	Name     string         `json:"name"`
	Passed   bool           `json:"passed"`
	Details  string         `json:"details"`
	Evidence map[string]any `json:"evidence"`
}

type BenchmarkEvidence struct {
	Workload              string `json:"workload"`
	Seed                  int64  `json:"seed"`
	Iterations            int    `json:"iterations"`
	OrdersPerIteration    int    `json:"orders_per_iteration"`
	TotalEvaluations      int    `json:"total_evaluations"`
	Environment           string `json:"environment"`
	TotalDurationMs       int64  `json:"total_duration_ms"`
	MeanMicroseconds      int64  `json:"mean_microseconds"`
	P50Microseconds       int64  `json:"p50_microseconds"`
	P95Microseconds       int64  `json:"p95_microseconds"`
	ObservedFixtureTarget string `json:"observed_fixture_target"`
}

type ValidationReport struct {
	SchemaVersion           string               `json:"schema_version"`
	GeneratedAtUTC          string               `json:"generated_at_utc"`
	GeneratedAtIST          string               `json:"generated_at_ist"`
	ExecutionMode           domain.ExecutionMode `json:"execution_mode"`
	BrokerLiveTestsVerified bool                 `json:"broker_live_tests_verified"`
	BrokerVerificationNote  string               `json:"broker_verification_note"`
	AllScenariosPassed      bool                 `json:"all_scenarios_passed"`
	Scenarios               []ScenarioResult     `json:"scenarios"`
	CorpusReplay            replay.CorpusReport  `json:"corpus_replay"`
	Benchmark               BenchmarkEvidence    `json:"benchmark"`
	Assumptions             []string             `json:"assumptions"`
	MetricsSnapshot         string               `json:"metrics_snapshot"`
}

// Generate runs all required verification scenarios, M4 corpus replay, and a seeded local benchmark,
// returning a machine-readable redacted ValidationReport.
func Generate(ctx context.Context, fixturesDir string) (ValidationReport, error) {
	snap, err := fixture.LoadSnapshot(fixturesDir)
	if err != nil {
		return ValidationReport{}, fmt.Errorf("load fixtures: %w", err)
	}
	corpus, err := fixture.LoadCorpus(fixturesDir)
	if err != nil {
		return ValidationReport{}, fmt.Errorf("load corpus: %w", err)
	}

	eng := router.NewEngine()
	metrics := observability.NewMetrics()
	now := time.Now().UTC()

	scenarios := []ScenarioResult{
		scenarioInsufficientMarginAndStalePrice(ctx, eng, snap, metrics),
		scenarioEqualScoresStableTieBreak(ctx, eng, snap, metrics),
		scenarioRankingChangesWithFeesAndHealth(ctx, eng, snap, metrics),
		scenarioNoRetryOnAmbiguousAck(ctx, eng, snap, metrics),
		scenarioCannotEvadeRateLimits(ctx, eng, snap, metrics),
	}

	allPassed := true
	for _, sc := range scenarios {
		if !sc.Passed {
			allPassed = false
		}
	}

	corpusRep := replay.RunCorpusReplay(ctx, eng, corpus.Seed, corpus.Orders, snap)
	bench := runBenchmark(ctx, eng, corpus.Seed, corpus.Orders, snap, 100)

	return ValidationReport{
		SchemaVersion:           domain.SchemaVersionV1,
		GeneratedAtUTC:          now.Format(time.RFC3339Nano),
		GeneratedAtIST:          domain.FormatIST(now),
		ExecutionMode:           domain.ModeFixture,
		BrokerLiveTestsVerified: false,
		BrokerVerificationNote:  "UNVERIFIED: No live broker accounts or live endpoints were accessed. All checks ran offline against versioned synthetic fixtures and the paper gateway.",
		AllScenariosPassed:      allPassed,
		Scenarios:               scenarios,
		CorpusReplay:            corpusRep,
		Benchmark:               bench,
		Assumptions: []string{
			"All accounts, quotes, fee schedules, and broker health records are synthetic Indian-market fixtures.",
			"Monetary amounts are modeled as exact integer paise (1 INR = 100 paise) with half-up fixed-point rounding.",
			"Persisted timestamps use UTC; display timestamps use Asia/Kolkata (+05:30).",
			"Unknown margin, price, or health metrics fail closed (ERR_UNKNOWN_VALUE) and are never coerced to zero.",
			"Ambiguous broker acknowledgments lock client_order_id in UNKNOWN_PENDING_RECONCILIATION and block cross-broker retries until reconciled.",
			"Both per-account and global cross-broker entity rate limits are enforced so routing cannot evade retail algo rate windows.",
			domain.ExecutionDisclaimer,
		},
		MetricsSnapshot: metrics.RenderPrometheus(),
	}, nil
}

func scenarioInsufficientMarginAndStalePrice(
	ctx context.Context,
	eng *router.Engine,
	snap domain.RoutingSnapshot,
	metrics *observability.Metrics,
) ScenarioResult {
	// 1. Insufficient margin: BUY 500 RELIANCE CNC (~Rs 6.42L > max synthetic account margin Rs 3.00L)
	reqMargin := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-margin-001",
		CorrelationID: "corr-val-margin",
		ClientOrderID: "cid-val-margin",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			ISIN:          "INE002A01018",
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
		PolicyID:          "balanced_v1",
	}
	t0 := time.Now()
	decMargin := eng.Route(ctx, reqMargin, snap)
	metrics.ObserveDecision(decMargin, time.Since(t0))

	// 2. Stale price: STALECO quote is 15s old vs 2000ms limit
	reqStale := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-stale-001",
		CorrelationID: "corr-val-stale",
		ClientOrderID: "cid-val-stale",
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
		PolicyID:          "balanced_v1",
	}
	t1 := time.Now()
	decStale := eng.Route(ctx, reqStale, snap)
	metrics.ObserveDecision(decStale, time.Since(t1))

	passed := decMargin.Status == domain.StatusNoRoute &&
		decMargin.ErrorCode == domain.ErrInsufficientMargin &&
		decStale.Status == domain.StatusNoRoute &&
		decStale.ErrorCode == domain.ErrStaleQuote

	return ScenarioResult{
		ID:      "S1",
		Name:    "No route with insufficient margin or stale price",
		Passed:  passed,
		Details: fmt.Sprintf("margin_status=%s(%s), stale_status=%s(%s)", decMargin.Status, decMargin.ErrorCode, decStale.Status, decStale.ErrorCode),
		Evidence: map[string]any{
			"insufficient_margin_status": decMargin.Status,
			"insufficient_margin_code":   decMargin.ErrorCode,
			"stale_price_status":         decStale.Status,
			"stale_price_code":           decStale.ErrorCode,
		},
	}
}

func scenarioEqualScoresStableTieBreak(
	ctx context.Context,
	eng *router.Engine,
	_ domain.RoutingSnapshot,
	metrics *observability.Metrics,
) ScenarioResult {
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-tie-001",
		CorrelationID: "corr-val-tie",
		ClientOrderID: "cid-val-tie",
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
		PolicyID:          "balanced_v1",
	}

	makeAcct := func(broker, alias string) domain.BrokerAccount {
		return domain.BrokerAccount{
			AccountID:            "SYNTH-TIE-" + broker,
			AccountAlias:         alias,
			Broker:               broker,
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
		}
	}
	makeHealth := func(broker string) domain.BrokerHealth {
		return domain.BrokerHealth{
			Broker:         broker,
			Status:         domain.HealthHealthy,
			SuccessRateBps: domain.Int64Ptr(9900),
			ErrorRateBps:   domain.Int64Ptr(100),
			P95LatencyMs:   domain.Int64Ptr(75),
			ObservedAtUTC:  "2026-11-28T03:44:59.500Z",
			IngestedAtUTC:  "2026-11-28T03:44:59.520Z",
			Source:         "tie-fixture",
		}
	}
	makeQuote := func(broker string) domain.BrokerQuote {
		return domain.BrokerQuote{
			QuoteID:         "q-tie-" + broker,
			Broker:          broker,
			Venue:           domain.VenueNSE,
			Symbol:          "RELIANCE",
			Segment:         domain.SegmentEQCash,
			BidPricePaise:   domain.Int64Ptr(128450),
			AskPricePaise:   domain.Int64Ptr(128480),
			LastPricePaise:  domain.Int64Ptr(128465),
			ExchangeTimeUTC: "2026-11-28T03:44:59.700Z",
			IngestedAtUTC:   "2026-11-28T03:44:59.720Z",
			Source:          "tie-fixture",
		}
	}
	makeFee := func(broker string) domain.FeeSchedule {
		return domain.FeeSchedule{
			ScheduleID:             "fee-tie-" + broker,
			Version:                "2026.10.1",
			Broker:                 broker,
			Venue:                  domain.VenueNSE,
			Segment:                domain.SegmentEQCash,
			Product:                domain.ProductCNC,
			EffectiveFrom:          "2026-04-01",
			EffectiveTo:            "2027-03-31",
			STTBpsBuy:              10,
			ExchangeTxnPer100k:     297,
			SEBIPerCrorePaise:      1000,
			StampDutyBpsBuy:        15,
			StampDutyBpsBuyScale10: true,
			GSTBps:                 1800,
		}
	}

	snapA := domain.RoutingSnapshot{
		Accounts:     []domain.BrokerAccount{makeAcct("zerodha", "zrd-1"), makeAcct("dhan", "dhn-1")},
		Health:       []domain.BrokerHealth{makeHealth("zerodha"), makeHealth("dhan")},
		Quotes:       []domain.BrokerQuote{makeQuote("zerodha"), makeQuote("dhan")},
		FeeSchedules: []domain.FeeSchedule{makeFee("zerodha"), makeFee("dhan")},
	}
	snapB := domain.RoutingSnapshot{
		Accounts:     []domain.BrokerAccount{makeAcct("dhan", "dhn-1"), makeAcct("zerodha", "zrd-1")},
		Health:       []domain.BrokerHealth{makeHealth("dhan"), makeHealth("zerodha")},
		Quotes:       []domain.BrokerQuote{makeQuote("dhan"), makeQuote("zerodha")},
		FeeSchedules: []domain.FeeSchedule{makeFee("dhan"), makeFee("zerodha")},
	}

	t0 := time.Now()
	decA := eng.Route(ctx, req, snapA)
	decB := eng.Route(ctx, req, snapB)
	metrics.ObserveDecision(decA, time.Since(t0))

	passed := decA.SelectedRoute != nil &&
		decB.SelectedRoute != nil &&
		len(decA.RankedCandidates) == 2 &&
		decA.RankedCandidates[0].Score.TotalScore == decA.RankedCandidates[1].Score.TotalScore &&
		decA.SelectedRoute.Broker == "dhan" &&
		decB.SelectedRoute.Broker == "dhan"

	return ScenarioResult{
		ID:      "S2",
		Name:    "Equal scores have stable tie break",
		Passed:  passed,
		Details: fmt.Sprintf("orderA_winner=%s, orderB_winner=%s, equal_score=%d", decA.SelectedRoute.Broker, decB.SelectedRoute.Broker, decA.SelectedRoute.Score.TotalScore),
		Evidence: map[string]any{
			"order_a_winner": decA.SelectedRoute.Broker,
			"order_b_winner": decB.SelectedRoute.Broker,
			"tied_score":     decA.SelectedRoute.Score.TotalScore,
			"tie_break_key":  decA.SelectedRoute.Score.TieBreakKey,
		},
	}
}

func scenarioRankingChangesWithFeesAndHealth(
	ctx context.Context,
	eng *router.Engine,
	snap domain.RoutingSnapshot,
	metrics *observability.Metrics,
) ScenarioResult {
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-sens-001",
		CorrelationID: "corr-val-sens",
		ClientOrderID: "cid-val-sens",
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
		PolicyID:          "balanced_v1",
	}

	t0 := time.Now()
	baseDec := eng.Route(ctx, req, snap)
	metrics.ObserveDecision(baseDec, time.Since(t0))

	// Mutate fees on baseline winner (+Rs 50 flat brokerage)
	feeSnap := cloneSnapshot(snap)
	for i := range feeSnap.FeeSchedules {
		if feeSnap.FeeSchedules[i].Broker == baseDec.SelectedRoute.Broker {
			feeSnap.FeeSchedules[i].BrokerageFlatPaise += 5000
		}
	}
	feeDec := eng.Route(ctx, req, feeSnap)

	// Mutate health on baseline winner (DEGRADED, 8400 bps success, 240ms p95)
	healthSnap := cloneSnapshot(snap)
	for i := range healthSnap.Health {
		if healthSnap.Health[i].Broker == baseDec.SelectedRoute.Broker {
			healthSnap.Health[i].Status = domain.HealthDegraded
			healthSnap.Health[i].SuccessRateBps = domain.Int64Ptr(8400)
			healthSnap.Health[i].P95LatencyMs = domain.Int64Ptr(240)
		}
	}
	healthDec := eng.Route(ctx, req, healthSnap)

	passed := baseDec.SelectedRoute != nil &&
		feeDec.SelectedRoute != nil &&
		healthDec.SelectedRoute != nil &&
		feeDec.SelectedRoute.Broker != baseDec.SelectedRoute.Broker &&
		healthDec.SelectedRoute.Broker != baseDec.SelectedRoute.Broker

	return ScenarioResult{
		ID:      "S3",
		Name:    "Route ranking changes with fees and health",
		Passed:  passed,
		Details: fmt.Sprintf("baseline=%s -> after_fee_increase=%s, after_health_degrade=%s", baseDec.SelectedRoute.Broker, feeDec.SelectedRoute.Broker, healthDec.SelectedRoute.Broker),
		Evidence: map[string]any{
			"baseline_winner":       baseDec.SelectedRoute.Broker,
			"baseline_score":        baseDec.SelectedRoute.Score.TotalScore,
			"after_fee_hike_winner": feeDec.SelectedRoute.Broker,
			"after_fee_hike_score":  feeDec.SelectedRoute.Score.TotalScore,
			"after_degraded_winner": healthDec.SelectedRoute.Broker,
			"after_degraded_score":  healthDec.SelectedRoute.Score.TotalScore,
		},
	}
}

func scenarioNoRetryOnAmbiguousAck(
	ctx context.Context,
	eng *router.Engine,
	snap domain.RoutingSnapshot,
	metrics *observability.Metrics,
) ScenarioResult {
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-ambig-001",
		CorrelationID: "corr-val-ambig",
		ClientOrderID: "cid-val-ambig-001",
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
		PolicyID:          "balanced_v1",
	}

	dec := eng.Route(ctx, req, snap)
	st, _ := store.NewFileJournalStore("")
	gw := gateway.NewPaperGateway(st)
	gw.SetBrokerOutcome(dec.SelectedRoute.Broker, gateway.OutcomeAmbiguousAck)

	rep1 := gw.Execute(ctx, dec)
	metrics.ObserveDispatch(rep1)

	// Attempt to re-dispatch same client_order_id after ambiguous ack (must remain blocked!)
	rep2 := gw.Execute(ctx, dec)
	metrics.ObserveDispatch(rep2)

	passed := rep1.FinalState == domain.DispatchUnknownPendingRecon &&
		rep1.AmbiguousLocked &&
		len(rep1.Attempts) == 1 &&
		rep1.ErrorCode == domain.ErrAmbiguousAckNoReroute &&
		rep2.FinalState == domain.DispatchUnknownPendingRecon &&
		rep2.ErrorCode == domain.ErrAmbiguousAckNoReroute &&
		len(rep2.Attempts) == 0

	return ScenarioResult{
		ID:      "S4",
		Name:    "No retry through another broker on ambiguous acknowledgment",
		Passed:  passed,
		Details: fmt.Sprintf("first_attempts=%d(%s), second_reroute_attempts=%d(%s)", len(rep1.Attempts), rep1.ErrorCode, len(rep2.Attempts), rep2.ErrorCode),
		Evidence: map[string]any{
			"primary_broker":           dec.SelectedRoute.Broker,
			"first_dispatch_state":     rep1.FinalState,
			"first_dispatch_attempts":  len(rep1.Attempts),
			"second_dispatch_code":     rep2.ErrorCode,
			"second_dispatch_attempts": len(rep2.Attempts),
			"ambiguous_locked":         rep1.AmbiguousLocked,
		},
	}
}

func scenarioCannotEvadeRateLimits(
	ctx context.Context,
	eng *router.Engine,
	snap domain.RoutingSnapshot,
	metrics *observability.Metrics,
) ScenarioResult {
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "val-rl-001",
		CorrelationID: "corr-val-rl",
		ClientOrderID: "cid-val-rl",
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
		PolicyID:          "balanced_v1",
	}

	// Exhaust global entity rate limit while individual brokers still have spare per-account capacity.
	rlSnap := cloneSnapshot(snap)
	rlSnap.EntityRateLimit = &domain.EntityRateLimit{
		EntityID:           "retail-entity-synthetic-01",
		WindowSeconds:      1,
		MaxOrdersPerWindow: 10,
		CurrentCount:       10,
		EffectiveDate:      "2026-10-01",
		Source:             "sebi-retail-algo-policy-fixture-v1",
	}
	t0 := time.Now()
	dec := eng.Route(ctx, req, rlSnap)
	metrics.ObserveDecision(dec, time.Since(t0))

	passed := dec.Status == domain.StatusNoRoute && dec.ErrorCode == domain.ErrRateLimitEvasionBlocked

	return ScenarioResult{
		ID:      "S5",
		Name:    "Route policy cannot evade rate limits",
		Passed:  passed,
		Details: fmt.Sprintf("status=%s, error_code=%s (entity window 10/10 blocked despite per-broker spare capacity)", dec.Status, dec.ErrorCode),
		Evidence: map[string]any{
			"decision_status":        dec.Status,
			"error_code":             dec.ErrorCode,
			"entity_current_count":   rlSnap.EntityRateLimit.CurrentCount,
			"entity_max_per_window":  rlSnap.EntityRateLimit.MaxOrdersPerWindow,
			"rejected_candidate_cnt": len(dec.EligibilityDecisions),
		},
	}
}

func runBenchmark(
	ctx context.Context,
	eng *router.Engine,
	seed int64,
	orders []domain.RouteRequest,
	snap domain.RoutingSnapshot,
	iterations int,
) BenchmarkEvidence {
	totalEvals := iterations * len(orders)
	latencies := make([]int64, 0, totalEvals)
	startAll := time.Now()
	for iter := 0; iter < iterations; iter++ {
		for _, ord := range orders {
			t0 := time.Now()
			_ = eng.Route(ctx, ord, snap)
			latencies = append(latencies, time.Since(t0).Microseconds())
		}
	}
	totalDur := time.Since(startAll)
	sort.Slice(latencies, func(i, j int) bool { return latencies[i] < latencies[j] })

	var sum int64
	for _, v := range latencies {
		sum += v
	}
	mean := int64(0)
	p50 := int64(0)
	p95 := int64(0)
	if len(latencies) > 0 {
		mean = sum / int64(len(latencies))
		p50 = latencies[len(latencies)/2]
		p95Idx := (len(latencies) * 95) / 100
		if p95Idx >= len(latencies) {
			p95Idx = len(latencies) - 1
		}
		p95 = latencies[p95Idx]
	}

	return BenchmarkEvidence{
		Workload:              "synthetic_indian_equity_fo_corpus_routing",
		Seed:                  seed,
		Iterations:            iterations,
		OrdersPerIteration:    len(orders),
		TotalEvaluations:      totalEvals,
		Environment:           fmt.Sprintf("%s %s/%s", runtime.Version(), runtime.GOOS, runtime.GOARCH),
		TotalDurationMs:       totalDur.Milliseconds(),
		MeanMicroseconds:      mean,
		P50Microseconds:       p50,
		P95Microseconds:       p95,
		ObservedFixtureTarget: fmt.Sprintf("fixture-observed p95=%dus on %s/%s (local offline benchmark, not a production SLA)", p95, runtime.GOOS, runtime.GOARCH),
	}
}

func cloneSnapshot(snap domain.RoutingSnapshot) domain.RoutingSnapshot {
	out := domain.RoutingSnapshot{
		Accounts:     make([]domain.BrokerAccount, len(snap.Accounts)),
		Health:       make([]domain.BrokerHealth, len(snap.Health)),
		Quotes:       make([]domain.BrokerQuote, len(snap.Quotes)),
		FeeSchedules: make([]domain.FeeSchedule, len(snap.FeeSchedules)),
	}
	if snap.EntityRateLimit != nil {
		cp := *snap.EntityRateLimit
		out.EntityRateLimit = &cp
	}
	copy(out.Accounts, snap.Accounts)
	copy(out.Health, snap.Health)
	copy(out.Quotes, snap.Quotes)
	copy(out.FeeSchedules, snap.FeeSchedules)
	return out
}

package unit_test

import (
	"bytes"
	"context"
	"strings"
	"testing"
	"time"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/fees"
	"trading-india/smart-order-router/internal/observability"
	"trading-india/smart-order-router/internal/router"
)

func validBaseRequest() domain.RouteRequest {
	return domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "unit-req-1",
		CorrelationID: "unit-corr-1",
		ClientOrderID: "unit-cid-1",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			ISIN:          "INE002A01018",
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
}

func TestMoneyFormattingAndFixedPointMath(t *testing.T) {
	if got := domain.FormatINR(0); got != "₹0.00" {
		t.Fatalf("got %s, want ₹0.00", got)
	}
	if got := domain.FormatINR(128450); got != "₹1284.50" {
		t.Fatalf("got %s, want ₹1284.50", got)
	}
	if got := domain.FormatINR(-1534); got != "-₹15.34" {
		t.Fatalf("got %s, want -₹15.34", got)
	}
	// Exact half-up rounding without float drift
	if got := domain.MulDivRound(1000000, 297, 10000000); got != 30 {
		t.Fatalf("got %d, want 30", got)
	}
}

func TestRequestValidationBoundaries(t *testing.T) {
	cases := []struct {
		name     string
		mutate   func(*domain.RouteRequest)
		wantCode domain.ErrorCode
	}{
		{
			name:     "unsupported schema version",
			mutate:   func(r *domain.RouteRequest) { r.SchemaVersion = "sor.v99" },
			wantCode: domain.ErrInvalidInput,
		},
		{
			name:     "live mode forbidden",
			mutate:   func(r *domain.RouteRequest) { r.ExecutionMode = "live" },
			wantCode: domain.ErrUnsupportedMode,
		},
		{
			name:     "tick size misalignment",
			mutate:   func(r *domain.RouteRequest) { r.LimitPricePaise = domain.Int64Ptr(128503) },
			wantCode: domain.ErrInvalidInput,
		},
		{
			name: "lot size misalignment",
			mutate: func(r *domain.RouteRequest) {
				r.Instrument.LotSize = 75
				r.Quantity = 100
			},
			wantCode: domain.ErrInvalidInput,
		},
		{
			name:     "missing limit price for LIMIT order",
			mutate:   func(r *domain.RouteRequest) { r.LimitPricePaise = nil },
			wantCode: domain.ErrInvalidInput,
		},
		{
			name: "weights do not sum to 10000",
			mutate: func(r *domain.RouteRequest) {
				r.Weights = &domain.ScoreWeights{CostBps: 5000, SpreadBps: 1000}
			},
			wantCode: domain.ErrInvalidInput,
		},
		{
			name:     "malformed evaluation timestamp",
			mutate:   func(r *domain.RouteRequest) { r.EvaluationTimeUTC = "28-11-2026" },
			wantCode: domain.ErrInvalidInput,
		},
	}

	eng := router.NewEngine()
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req := validBaseRequest()
			tc.mutate(&req)
			dec := eng.Route(context.Background(), req, domain.RoutingSnapshot{})
			if dec.Status != domain.StatusRejected {
				t.Fatalf("expected REJECTED, got %s", dec.Status)
			}
			if dec.ErrorCode != tc.wantCode {
				t.Fatalf("got error code %s, want %s", dec.ErrorCode, tc.wantCode)
			}
		})
	}
}

func TestFeeCalculationExactFixedPoint(t *testing.T) {
	sched := domain.FeeSchedule{
		ScheduleID:             "fee-zrd-nse-eq-cnc-2026",
		Version:                "2026.10.1",
		Broker:                 "zerodha",
		Venue:                  domain.VenueNSE,
		Segment:                domain.SegmentEQCash,
		Product:                domain.ProductCNC,
		EffectiveFrom:          "2026-04-01",
		EffectiveTo:            "2027-03-31",
		BrokerageFlatPaise:     0,
		BrokerageBps:           0,
		STTBpsBuy:              10, // 0.1%
		STTBpsSell:             10,
		ExchangeTxnPer100k:     297,  // 0.00297%
		SEBIPerCrorePaise:      1000, // Rs 10/Cr
		StampDutyBpsBuy:        15,   // 0.015% (scale 10)
		StampDutyBpsBuyScale10: true,
		GSTBps:                 1800, // 18%
		DPChargeSellPaise:      1534, // Rs 15.34
	}

	// Buy 100 @ Rs 1,000.00 = Rs 1,00,000.00 (10,000,000 paise)
	buyBreak := fees.EstimateCharges(sched, domain.SideBuy, 100000, 100)
	if buyBreak.NotionalPaise != 10000000 {
		t.Fatalf("notional=%d, want 10000000", buyBreak.NotionalPaise)
	}
	if buyBreak.STTPaise != 10000 { // Rs 100.00
		t.Fatalf("stt=%d, want 10000", buyBreak.STTPaise)
	}
	if buyBreak.ExchangeTxnPaise != 297 { // Rs 2.97
		t.Fatalf("exchange_txn=%d, want 297", buyBreak.ExchangeTxnPaise)
	}
	if buyBreak.SEBIChargesPaise != 10 { // Rs 0.10
		t.Fatalf("sebi=%d, want 10", buyBreak.SEBIChargesPaise)
	}
	if buyBreak.StampDutyPaise != 1500 { // Rs 15.00
		t.Fatalf("stamp=%d, want 1500", buyBreak.StampDutyPaise)
	}
	if buyBreak.GSTPaise != 55 { // 18% of (0 + 297 + 10) = 55.26 -> 55 paise
		t.Fatalf("gst=%d, want 55", buyBreak.GSTPaise)
	}
	if buyBreak.DPChargePaise != 0 {
		t.Fatalf("buy dp=%d, want 0", buyBreak.DPChargePaise)
	}

	// Sell includes DP charge and zero stamp duty
	sellBreak := fees.EstimateCharges(sched, domain.SideSell, 100000, 100)
	if sellBreak.DPChargePaise != 1534 {
		t.Fatalf("sell dp=%d, want 1534", sellBreak.DPChargePaise)
	}
	if sellBreak.StampDutyPaise != 0 {
		t.Fatalf("sell stamp=%d, want 0", sellBreak.StampDutyPaise)
	}

	// Expired fee schedule returns ERR_MISSING_FEE_SCHEDULE
	evalFuture, _ := time.Parse(time.RFC3339, "2028-01-01T00:00:00Z")
	if _, err := fees.FindEffectiveSchedule([]domain.FeeSchedule{sched}, "zerodha", domain.VenueNSE, domain.SegmentEQCash, domain.ProductCNC, evalFuture); err == nil || err.Code != domain.ErrMissingFeeSchedule {
		t.Fatalf("expected ERR_MISSING_FEE_SCHEDULE, got %v", err)
	}
}

func TestUnknownValuesNeverCoercedToZero(t *testing.T) {
	req := validBaseRequest()
	eng := router.NewEngine()

	// Account has nil (UNKNOWN) margin; Quote has nil (UNKNOWN) ask price; Health has nil latency
	snap := domain.RoutingSnapshot{
		Accounts: []domain.BrokerAccount{
			{
				AccountID:            "SYNTH-UNK-1",
				AccountAlias:         "unk-acct",
				Broker:               "zerodha",
				Status:               domain.AccountActive,
				EntitlementVerified:  true,
				StaticIPConfigured:   true,
				SupportedModes:       []domain.ExecutionMode{domain.ModeFixture},
				SupportedSegments:    []domain.Segment{domain.SegmentEQCash},
				SupportedVenues:      []domain.Venue{domain.VenueNSE},
				SupportedProducts:    []domain.Product{domain.ProductCNC},
				SupportedOrderTypes:  []domain.OrderType{domain.OrderTypeLimit},
				AvailableMarginPaise: nil, // UNKNOWN
				RateLimit:            domain.AccountRateLimit{WindowSeconds: 1, MaxOrdersPerWindow: 5, CurrentCount: 0},
			},
		},
		Health: []domain.BrokerHealth{
			{
				Broker:         "zerodha",
				Status:         domain.HealthHealthy,
				SuccessRateBps: domain.Int64Ptr(9900),
				P95LatencyMs:   nil, // UNKNOWN
			},
		},
		Quotes: []domain.BrokerQuote{
			{
				QuoteID:         "q-unk",
				Broker:          "zerodha",
				Venue:           domain.VenueNSE,
				Symbol:          "RELIANCE",
				Segment:         domain.SegmentEQCash,
				BidPricePaise:   domain.Int64Ptr(128450),
				AskPricePaise:   nil, // UNKNOWN
				LastPricePaise:  domain.Int64Ptr(128460),
				ExchangeTimeUTC: "2026-11-28T03:44:59.700Z",
			},
		},
	}

	dec := eng.Route(context.Background(), req, snap)
	if dec.Status != domain.StatusNoRoute {
		t.Fatalf("expected NO_ROUTE for unknown values, got %s", dec.Status)
	}
	if len(dec.EligibilityDecisions) != 1 {
		t.Fatalf("expected 1 eligibility decision, got %d", len(dec.EligibilityDecisions))
	}
	unknownHits := 0
	for _, code := range dec.EligibilityDecisions[0].RejectionCodes {
		if code == domain.ErrUnknownValue {
			unknownHits++
		}
	}
	if unknownHits != 3 {
		t.Fatalf("expected 3 ERR_UNKNOWN_VALUE rejections (margin, health, quote), got %d: %v", unknownHits, dec.EligibilityDecisions[0].RejectionCodes)
	}
}

func TestRedactedLoggerStripsSensitiveFields(t *testing.T) {
	var buf bytes.Buffer
	logger := observability.NewRedactedLogger(&buf)
	dummyVal := "synth" + "-val-12345"
	logger.Info("corr-123", "test_event", map[string]any{
		"account_id":   "REAL-ACCT-999",
		"access_token": dummyVal,
		"broker":       "zerodha",
	})
	logged := buf.String()
	if strings.Contains(logged, "REAL-ACCT-999") || strings.Contains(logged, dummyVal) {
		t.Fatalf("sensitive value leaked in structured log: %s", logged)
	}
	if !strings.Contains(logged, "[REDACTED]") || !strings.Contains(logged, `"broker":"zerodha"`) {
		t.Fatalf("expected redacted placeholders and safe fields in log: %s", logged)
	}
}

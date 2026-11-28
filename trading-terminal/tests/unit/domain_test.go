package unit_test

import (
	"context"
	"math"
	"testing"
	"time"

	"trading-india/trading-terminal/internal/adapters"
	"trading-india/trading-terminal/internal/config"
	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
	"trading-india/trading-terminal/internal/services"
	"trading-india/trading-terminal/internal/store"
)

func TestExactPaiseChargesAndMargin(t *testing.T) {
	sched := domain.FeeSchedule{
		SchemaVersion:            domain.SchemaVersionV1,
		FeeScheduleVersion:       "in-eq-2026-11-synthetic",
		CNCBrokeragePaise:        0,
		MISBrokerageBps:          3,
		MISBrokerageCapPaise:     2000,
		STTCNCBps:                10,
		STTMISSellBpsHundredths:  250,
		NSETxnBpsHundredths:      30,
		BSETxnBpsHundredths:      38,
		SEBIBpsHundredths:        1,
		StampCNCBuyBpsHundredths: 150,
		StampMISBuyBpsHundredths: 30,
		GSTPercent:               18,
		CNCMarginPercent:         100,
		MISMarginPercent:         20,
	}

	// 20 shares @ 12550 paise = 251000 paise (INR 2,510.00) CNC BUY on NSE.
	ch := domain.CalculateCharges(251000, "NSE", "BUY", "CNC", sched)
	if ch.BrokeragePaise != 0 {
		t.Fatalf("expected 0 CNC brokerage, got %d", ch.BrokeragePaise)
	}
	if ch.STTPaise != 251 {
		t.Fatalf("expected STT 251 paise, got %d", ch.STTPaise)
	}
	if ch.ExchangeTxnPaise != 8 {
		t.Fatalf("expected NSE txn 8 paise, got %d", ch.ExchangeTxnPaise)
	}
	if ch.StampDutyPaise != 38 {
		t.Fatalf("expected stamp duty 38 paise, got %d", ch.StampDutyPaise)
	}
	if ch.GSTPaise != 1 {
		t.Fatalf("expected GST 1 paise, got %d", ch.GSTPaise)
	}
	if ch.TotalChargesPaise != 298 {
		t.Fatalf("expected total charges 298 paise, got %d", ch.TotalChargesPaise)
	}

	// MIS SELL with capped brokerage: gross 10,000,000 paise (INR 1,00,000) -> 0.03% = 3000 capped to 2000.
	misCh := domain.CalculateCharges(10000000, "NSE", "SELL", "MIS", sched)
	if misCh.BrokeragePaise != 2000 {
		t.Fatalf("expected capped MIS brokerage 2000 paise, got %d", misCh.BrokeragePaise)
	}
	if misCh.StampDutyPaise != 0 {
		t.Fatalf("expected 0 stamp duty on SELL, got %d", misCh.StampDutyPaise)
	}
	if misCh.STTPaise != 2500 {
		t.Fatalf("expected MIS SELL STT 2500 paise, got %d", misCh.STTPaise)
	}

	if m := domain.CalculateMarginRequiredPaise(251000, "BUY", "CNC", sched); m != 251000 {
		t.Fatalf("expected 100%% CNC BUY margin 251000, got %d", m)
	}
	if m := domain.CalculateMarginRequiredPaise(251000, "SELL", "CNC", sched); m != 0 {
		t.Fatalf("expected 0 cash margin for CNC SELL, got %d", m)
	}
	if m := domain.CalculateMarginRequiredPaise(251000, "BUY", "MIS", sched); m != 50200 {
		t.Fatalf("expected 20%% MIS margin 50200, got %d", m)
	}

	if _, err := domain.SafeMul(math.MaxInt64, 2); err == nil {
		t.Fatal("expected overflow error from SafeMul")
	}
}

func TestSessionWindowsInAsiaKolkata(t *testing.T) {
	holidays := map[string]bool{"2026-11-24": true}
	cases := []struct {
		utc    string
		want   domain.SessionState
		orders bool
	}{
		{"2026-11-27T03:35:00Z", domain.SessionPreOpen, false},   // 09:05 IST
		{"2026-11-27T04:45:00Z", domain.SessionOpen, true},       // 10:15 IST
		{"2026-11-27T10:05:00Z", domain.SessionClosing, false},   // 15:35 IST
		{"2026-11-27T10:20:00Z", domain.SessionPostClose, false}, // 15:50 IST
		{"2026-11-27T12:00:00Z", domain.SessionClosed, false},    // 17:30 IST
		{"2026-11-24T05:00:00Z", domain.SessionHoliday, false},   // Configured holiday
		{"2026-11-28T05:00:00Z", domain.SessionHoliday, false},   // Saturday
	}
	for _, tc := range cases {
		ts, err := time.Parse(time.RFC3339, tc.utc)
		if err != nil {
			t.Fatal(err)
		}
		got := domain.EvaluateSession(ts, holidays)
		if got.State != tc.want || got.AcceptsOrders != tc.orders {
			t.Errorf("utc=%s: got state=%s accepts=%t, want state=%s accepts=%t",
				tc.utc, got.State, got.AcceptsOrders, tc.want, tc.orders)
		}
	}
}

func TestQuoteFreshnessClassification(t *testing.T) {
	now, _ := time.Parse(time.RFC3339, "2026-11-27T04:45:00Z")
	sess := domain.EvaluateSession(now, nil)

	fresh := domain.EvaluateQuoteFreshness(domain.QuoteView{
		AsOf:                 now.Add(-2 * time.Second).Format(time.RFC3339),
		LastTradedPricePaise: domain.Int64Ptr(12550),
		PrevClosePaise:       domain.Int64Ptr(12400),
	}, now, 5*time.Second, 30*time.Second, sess)
	if fresh.Freshness != domain.FreshnessFresh || !fresh.PriceDependentActionsEnabled {
		t.Fatalf("expected FRESH & enabled, got %+v", fresh)
	}

	delayed := domain.EvaluateQuoteFreshness(domain.QuoteView{
		AsOf:                 now.Add(-12 * time.Second).Format(time.RFC3339),
		LastTradedPricePaise: domain.Int64Ptr(12550),
	}, now, 5*time.Second, 30*time.Second, sess)
	if delayed.Freshness != domain.FreshnessDelayed || !delayed.PriceDependentActionsEnabled {
		t.Fatalf("expected DELAYED & enabled, got %+v", delayed)
	}

	stale := domain.EvaluateQuoteFreshness(domain.QuoteView{
		AsOf:                 now.Add(-45 * time.Second).Format(time.RFC3339),
		LastTradedPricePaise: domain.Int64Ptr(12550),
	}, now, 5*time.Second, 30*time.Second, sess)
	if stale.Freshness != domain.FreshnessStale || stale.PriceDependentActionsEnabled {
		t.Fatalf("expected STALE & disabled, got %+v", stale)
	}

	unknown := domain.EvaluateQuoteFreshness(domain.QuoteView{
		AsOf:                 "",
		LastTradedPricePaise: nil,
	}, now, 5*time.Second, 30*time.Second, sess)
	if unknown.Freshness != domain.FreshnessUnknown || unknown.PriceDependentActionsEnabled {
		t.Fatalf("expected UNKNOWN & disabled, got %+v", unknown)
	}
}

func TestTickLotProductAndCircuitBoundaries(t *testing.T) {
	cfg := config.DefaultConfig()
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	st := store.NewMemoryStore()
	metrics := observability.NewRegistry(nil)
	exec := adapters.NewPaperAndSandboxExecutor(false, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist)
	svc := services.NewTerminalService(cfg, fp, fp, exec, st, metrics)
	ctx := context.Background()

	// BSE:CASH:FIXCO has lot_size=5, tick_size=10, allowed_products=[CNC], circuits=[11250, 13750].
	badTicket := domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "BSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "MIS",                  // disallowed on BSE:CASH:FIXCO
		Quantity:        3,                      // not multiple of lot_size 5
		LimitPricePaise: domain.Int64Ptr(14005), // not multiple of tick 10 AND above upper circuit 13750
		ExecutionMode:   domain.ModePaper,
	}
	prev, err := svc.PreviewOrder(ctx, badTicket, "unit-boundary")
	if err != nil {
		t.Fatalf("preview returned unexpected error: %v", err)
	}
	if prev.ApprovalEligible {
		t.Fatal("expected boundary-violating preview to be ineligible for approval")
	}
	failed := map[string]bool{}
	for _, c := range prev.RiskChecks {
		if !c.Passed {
			failed[c.Name] = true
		}
	}
	for _, wantFail := range []string{"product_eligibility", "lot_size", "tick_size", "circuit_bounds"} {
		if !failed[wantFail] {
			t.Errorf("expected risk check %q to fail, failed checks=%v", wantFail, failed)
		}
	}
}

func TestApprovalSealAndConfigGuards(t *testing.T) {
	secret := []byte("unit-test-hmac-secret-key")
	tkt := domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		Broker:          "zerodha",
		InstrumentID:    "NSE:CASH:FIXCO",
		Exchange:        "NSE",
		Symbol:          "FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        10,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}
	h1 := domain.CanonicalTicketHash(tkt)
	digest := domain.ComputeApprovalDigest(secret, "prv-1", tkt.AccountID, h1, 12550, 125500, 150, domain.ModePaper, "2026-11-27T04:47:00Z")
	rcpt := domain.ApprovalReceipt{
		PreviewID:           "prv-1",
		AccountID:           tkt.AccountID,
		TicketHash:          h1,
		PreviewDigest:       digest,
		ReferencePricePaise: 12550,
		MarginRequiredPaise: 125500,
		TotalChargesPaise:   150,
		ExecutionMode:       domain.ModePaper,
		ExpiresAt:           "2026-11-27T04:47:00Z",
	}
	if !domain.VerifyApprovalDigest(secret, rcpt) {
		t.Fatal("expected valid HMAC digest verification")
	}
	rcpt.TotalChargesPaise = 149
	if domain.VerifyApprovalDigest(secret, rcpt) {
		t.Fatal("expected tampered receipt digest verification to fail")
	}

	// Config fail-closed guards.
	liveCfg := config.DefaultConfig()
	liveCfg.TradingMode = domain.ModeLive
	if err := liveCfg.Validate(); err == nil {
		t.Fatal("expected TRADING_MODE=live to fail validation")
	}
	prodHostCfg := config.DefaultConfig()
	prodHostCfg.UpstoxSandboxEnabled = true
	prodHostCfg.UpstoxSandboxBaseURL = "https://api.upstox.com/v2"
	prodHostCfg.UpstoxHostAllowlist = []string{"api.upstox.com"}
	if err := prodHostCfg.Validate(); err == nil {
		t.Fatal("expected production Upstox host to be permanently rejected")
	}

	if got := observability.RedactValue("Authorization", "Bearer abcdef123456"); got != "[REDACTED]" {
		t.Fatalf("expected bearer value redaction, got %q", got)
	}
}

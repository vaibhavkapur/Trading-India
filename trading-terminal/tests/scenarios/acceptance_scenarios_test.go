package scenarios_test

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"
	"time"

	"trading-india/trading-terminal/internal/adapters"
	"trading-india/trading-terminal/internal/bff"
	"trading-india/trading-terminal/internal/config"
	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
	"trading-india/trading-terminal/internal/services"
	"trading-india/trading-terminal/internal/store"
	"trading-india/trading-terminal/internal/ws"
	"trading-india/trading-terminal/web"
)

func setupScenarioEnv(t *testing.T) (*services.TerminalService, *adapters.FixtureProvider, *bff.Server, config.Config) {
	t.Helper()
	cfg := config.DefaultConfig()
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	metrics := observability.NewRegistry(nil)
	exec := adapters.NewPaperAndSandboxExecutor(cfg.UpstoxSandboxEnabled, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist)
	svc := services.NewTerminalService(cfg, fp, fp, exec, store.NewMemoryStore(), metrics)
	srv := bff.NewServer(cfg, svc, web.FS)
	return svc, fp, srv, cfg
}

// Required Scenario 1: Stale quote visibly flagged and disables price-dependent paper action.
func TestScenario_StaleQuoteFlaggedAndDisablesPaperAction(t *testing.T) {
	svc, _, _, _ := setupScenarioEnv(t)
	ctx := context.Background()

	// 1a. Fixture instrument NSE:CASH:STALECO is > 30s old and must be flagged STALE + disabled.
	quotes, _, err := svc.GetQuotesForAccount(ctx, "acc-zerodha-01")
	if err != nil {
		t.Fatal(err)
	}
	var stale domain.QuoteView
	for _, q := range quotes {
		if q.InstrumentID == "NSE:CASH:STALECO" {
			stale = q
		}
	}
	if stale.Freshness != domain.FreshnessStale || stale.PriceDependentActionsEnabled || stale.StaleReason == "" {
		t.Fatalf("expected STALE quote with disabled actions and reason, got %+v", stale)
	}

	prev, err := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:STALECO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        5,
		LimitPricePaise: domain.Int64Ptr(50250),
		ExecutionMode:   domain.ModePaper,
	}, "scen-stale-1")
	if err != nil {
		t.Fatal(err)
	}
	if prev.ApprovalEligible {
		t.Fatal("expected stale quote preview to be ineligible for approval")
	}
	if len(prev.BlockingErrors) == 0 || prev.BlockingErrors[0].Code != domain.ErrStaleInput {
		t.Fatalf("expected STALE_INPUT blocking error, got %+v", prev.BlockingErrors)
	}

	// 1b. Quote starts FRESH, user approves preview, then clock advances 45s so quote becomes STALE before submit.
	freshPrev, err := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        5,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}, "scen-stale-2")
	if err != nil || !freshPrev.ApprovalEligible {
		t.Fatalf("expected fresh preview eligible, err=%v prev=%+v", err, freshPrev)
	}
	rcpt, err := svc.ApprovePreview(ctx, freshPrev.PreviewID, "acc-zerodha-01", "tester", "scen-stale-2")
	if err != nil {
		t.Fatal(err)
	}
	later := svc.Now().Add(45 * time.Second)
	svc.SetFixedNow(&later)
	_, submitErr := svc.SubmitOrder(ctx, rcpt.ReceiptID, freshPrev.Ticket, "scen-stale-2")
	derr, ok := submitErr.(*domain.DomainError)
	if !ok || derr.Code != domain.ErrStaleInput {
		t.Fatalf("expected STALE_INPUT on submit after quote went stale, got %v", submitErr)
	}
}

// Required Scenario 2: Account switching never leaks positions.
func TestScenario_AccountSwitchingNeverLeaksPositions(t *testing.T) {
	_, _, srv, cfg := setupScenarioEnv(t)
	pl := ws.NewPipeListener()
	httpSrv := &http.Server{Handler: srv.Handler()}
	go func() { _ = httpSrv.Serve(pl) }()
	defer func() {
		_ = httpSrv.Close()
		_ = pl.Close()
	}()

	wsURL := "ws://terminal.local/api/v1/ws?account_id=acc-zerodha-01"
	headers := http.Header{"Authorization": []string{"Bearer " + cfg.AuthToken}}
	conn, err := ws.DialWithDialer(context.Background(), pl.DialContext, wsURL, headers)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	readSnap := func() domain.SnapshotPayload {
		raw, err := conn.ReadText(3 * time.Second)
		if err != nil {
			t.Fatal(err)
		}
		var env struct {
			Type    string                 `json:"type"`
			Payload domain.SnapshotPayload `json:"payload"`
		}
		if err := json.Unmarshal(raw, &env); err != nil {
			t.Fatal(err)
		}
		if env.Type != "snapshot" {
			t.Fatalf("expected snapshot message, got %s", env.Type)
		}
		return env.Payload
	}

	snapZ := readSnap()
	if snapZ.Account.AccountID != "acc-zerodha-01" || len(snapZ.Portfolio.Positions) != 1 || snapZ.Portfolio.Positions[0].Symbol != "FIXCO" {
		t.Fatalf("unexpected zerodha snapshot: %+v", snapZ.Portfolio)
	}

	// Switch to acc-upstox-01 over WebSocket and verify zero Zerodha positions leak.
	if err := conn.WriteJSON(map[string]string{"type": "switch_account", "account_id": "acc-upstox-01"}); err != nil {
		t.Fatal(err)
	}
	snapU := readSnap()
	if snapU.Account.AccountID != "acc-upstox-01" {
		t.Fatalf("expected acc-upstox-01 snapshot, got %s", snapU.Account.AccountID)
	}
	for _, p := range snapU.Portfolio.Positions {
		if p.AccountID != "acc-upstox-01" || p.Symbol == "FIXCO" {
			t.Fatalf("position leaked from zerodha into upstox: %+v", p)
		}
	}
	for _, h := range snapU.Portfolio.Holdings {
		if h.AccountID != "acc-upstox-01" {
			t.Fatalf("holding leaked into upstox: %+v", h)
		}
	}

	// Switch to acc-groww-01 (which has 0 positions) and verify empty positions slice.
	if err := conn.WriteJSON(map[string]string{"type": "switch_account", "account_id": "acc-groww-01"}); err != nil {
		t.Fatal(err)
	}
	snapG := readSnap()
	if snapG.Account.AccountID != "acc-groww-01" || len(snapG.Portfolio.Positions) != 0 {
		t.Fatalf("expected 0 positions on acc-groww-01, got %+v", snapG.Portfolio.Positions)
	}
}

// Required Scenario 3: Order preview terms cannot mutate after approval.
func TestScenario_OrderPreviewTermsCannotMutateAfterApproval(t *testing.T) {
	svc, _, _, _ := setupScenarioEnv(t)
	ctx := context.Background()

	ticket := domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        20,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}
	prev, err := svc.PreviewOrder(ctx, ticket, "scen-mut")
	if err != nil || !prev.ApprovalEligible {
		t.Fatalf("preview failed: err=%v eligible=%t", err, prev.ApprovalEligible)
	}
	rcpt, err := svc.ApprovePreview(ctx, prev.PreviewID, "acc-zerodha-01", "operator", "scen-mut")
	if err != nil {
		t.Fatal(err)
	}

	mutations := []struct {
		name   string
		mutate func(domain.OrderTicket) domain.OrderTicket
	}{
		{"quantity", func(x domain.OrderTicket) domain.OrderTicket { x.Quantity = 21; return x }},
		{"limit_price", func(x domain.OrderTicket) domain.OrderTicket { x.LimitPricePaise = domain.Int64Ptr(12555); return x }},
		{"side", func(x domain.OrderTicket) domain.OrderTicket { x.Side = "SELL"; return x }},
		{"product", func(x domain.OrderTicket) domain.OrderTicket { x.Product = "MIS"; return x }},
		{"instrument", func(x domain.OrderTicket) domain.OrderTicket { x.InstrumentID = "NSE:CASH:SYNTHBANK"; return x }},
		{"execution_mode", func(x domain.OrderTicket) domain.OrderTicket { x.ExecutionMode = domain.ModeFixture; return x }},
	}

	for _, tc := range mutations {
		mutTicket := tc.mutate(prev.Ticket)
		_, err := svc.SubmitOrder(ctx, rcpt.ReceiptID, mutTicket, "scen-mut-"+tc.name)
		derr, ok := err.(*domain.DomainError)
		if !ok || derr.Code != domain.ErrPreviewTermsMutated {
			t.Errorf("mutation %q: expected PREVIEW_TERMS_MUTATED, got %v", tc.name, err)
		}
	}

	// Original untouched terms still succeed once.
	entry, err := svc.SubmitOrder(ctx, rcpt.ReceiptID, prev.Ticket, "scen-mut-ok")
	if err != nil {
		t.Fatalf("expected untouched approved ticket to submit cleanly, got %v", err)
	}
	if entry.Quantity != 20 || *entry.LimitPricePaise != 12550 {
		t.Fatalf("unexpected submitted order terms: %+v", entry)
	}
}

// Required Scenario 4: WebSocket reconnect restores full snapshot.
func TestScenario_WebsocketReconnectRestoresSnapshot(t *testing.T) {
	svc, fp, srv, cfg := setupScenarioEnv(t)
	pl := ws.NewPipeListener()
	httpSrv := &http.Server{Handler: srv.Handler()}
	go func() { _ = httpSrv.Serve(pl) }()
	defer func() {
		_ = httpSrv.Close()
		_ = pl.Close()
	}()
	ctx := context.Background()

	wsBase := "ws://terminal.local"
	headers := http.Header{"Authorization": []string{"Bearer " + cfg.AuthToken}}

	// Initial connection receives initial snapshot.
	c1, err := ws.DialWithDialer(ctx, pl.DialContext, wsBase+"/api/v1/ws?account_id=acc-zerodha-01", headers)
	if err != nil {
		t.Fatal(err)
	}
	raw1, err := c1.ReadText(3 * time.Second)
	if err != nil {
		t.Fatal(err)
	}
	var m1 struct {
		Type    string                 `json:"type"`
		Payload domain.SnapshotPayload `json:"payload"`
	}
	if err := json.Unmarshal(raw1, &m1); err != nil {
		t.Fatal(err)
	}
	if m1.Type != "snapshot" || len(m1.Payload.Blotter) != 0 {
		t.Fatalf("unexpected initial snapshot: type=%s blotter=%d", m1.Type, len(m1.Payload.Blotter))
	}
	// Simulate sudden disconnect.
	_ = c1.Close()

	// While disconnected: quote ticks to 12610 AND a paper order is submitted.
	q, _ := fp.GetQuote(ctx, "NSE:CASH:FIXCO")
	q.LastTradedPricePaise = domain.Int64Ptr(12610)
	q.AsOf = svc.Now().Add(-1 * time.Second).Format(time.RFC3339)
	fp.UpdateQuote(q)

	prev, _ := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        5,
		LimitPricePaise: domain.Int64Ptr(12610),
		ExecutionMode:   domain.ModePaper,
	}, "scen-ws-offline")
	rcpt, _ := svc.ApprovePreview(ctx, prev.PreviewID, "acc-zerodha-01", "tester", "scen-ws-offline")
	if _, err := svc.SubmitOrder(ctx, rcpt.ReceiptID, prev.Ticket, "scen-ws-offline"); err != nil {
		t.Fatal(err)
	}

	// Reconnect must deliver a full restored snapshot containing the updated LTP and new blotter order.
	c2, err := ws.DialWithDialer(ctx, pl.DialContext, wsBase+"/api/v1/ws?account_id=acc-zerodha-01&reconnect=1", headers)
	if err != nil {
		t.Fatal(err)
	}
	defer c2.Close()
	raw2, err := c2.ReadText(3 * time.Second)
	if err != nil {
		t.Fatal(err)
	}
	var m2 struct {
		Type    string                 `json:"type"`
		Payload domain.SnapshotPayload `json:"payload"`
	}
	if err := json.Unmarshal(raw2, &m2); err != nil {
		t.Fatal(err)
	}
	if m2.Type != "snapshot" {
		t.Fatalf("expected snapshot on reconnect, got %s", m2.Type)
	}
	if len(m2.Payload.Blotter) != 1 {
		t.Fatalf("expected restored blotter len=1, got %d", len(m2.Payload.Blotter))
	}
	var gotLTP int64
	for _, rq := range m2.Payload.Quotes {
		if rq.InstrumentID == "NSE:CASH:FIXCO" && rq.LastTradedPricePaise != nil {
			gotLTP = *rq.LastTradedPricePaise
		}
	}
	if gotLTP != 12610 {
		t.Fatalf("expected restored LTP 12610 paise after reconnect, got %d", gotLTP)
	}
	metricsSnap := svc.Metrics().Snapshot(svc.Now())
	if metricsSnap.WSReconnectCount < 1 || metricsSnap.WSSnapshotsSent < 2 {
		t.Fatalf("expected reconnect metric >=1 and snapshots >=2, got %+v", metricsSnap)
	}
}

// Required Scenario 5: Live write unavailable.
func TestScenario_LiveWriteUnavailable(t *testing.T) {
	svc, _, _, _ := setupScenarioEnv(t)
	ctx := context.Background()

	for _, mode := range []domain.ExecutionMode{domain.ModeLive, domain.ModeLiveReadOnly} {
		_, prevErr := svc.PreviewOrder(ctx, domain.OrderTicket{
			AccountID:       "acc-zerodha-01",
			InstrumentID:    "NSE:CASH:FIXCO",
			Side:            "BUY",
			OrderType:       "LIMIT",
			Product:         "CNC",
			Quantity:        1,
			LimitPricePaise: domain.Int64Ptr(12550),
			ExecutionMode:   mode,
		}, "scen-live-prev")
		derr, ok := prevErr.(*domain.DomainError)
		if !ok || derr.Code != domain.ErrLiveWriteUnavailable {
			t.Fatalf("mode %s preview: expected LIVE_WRITE_UNAVAILABLE, got %v", mode, prevErr)
		}

		_, subErr := svc.SubmitOrder(ctx, "rcpt-fake", domain.OrderTicket{
			AccountID:     "acc-zerodha-01",
			ExecutionMode: mode,
		}, "scen-live-sub")
		derr2, ok2 := subErr.(*domain.DomainError)
		if !ok2 || derr2.Code != domain.ErrLiveWriteUnavailable {
			t.Fatalf("mode %s submit: expected LIVE_WRITE_UNAVAILABLE, got %v", mode, subErr)
		}
	}
}

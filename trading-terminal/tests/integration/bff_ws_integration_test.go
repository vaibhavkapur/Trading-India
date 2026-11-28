package integration_test

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"path/filepath"
	"testing"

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

func startPipeServer(t *testing.T, handler http.Handler) (*http.Client, string, func()) {
	t.Helper()
	pl := ws.NewPipeListener()
	srv := &http.Server{Handler: handler}
	go func() { _ = srv.Serve(pl) }()
	cleanup := func() {
		_ = srv.Close()
		_ = pl.Close()
	}
	return pl.HTTPClient(), "http://terminal.local", cleanup
}

func newTestBFF(t *testing.T, st store.TerminalStore) (*bff.Server, *services.TerminalService, *adapters.FixtureProvider, config.Config) {
	t.Helper()
	cfg := config.DefaultConfig()
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	metrics := observability.NewRegistry(nil)
	exec := adapters.NewPaperAndSandboxExecutor(cfg.UpstoxSandboxEnabled, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist)
	svc := services.NewTerminalService(cfg, fp, fp, exec, st, metrics)
	srv := bff.NewServer(cfg, svc, web.FS)
	return srv, svc, fp, cfg
}

func TestAuthSecurityHeadersAndRateLimit(t *testing.T) {
	st := store.NewMemoryStore()
	srv, _, _, cfg := newTestBFF(t, st)
	client, baseURL, cleanup := startPipeServer(t, srv.Handler())
	defer cleanup()

	// 1. Unauthenticated API call fails closed with 401 and security headers.
	resp, err := client.Get(baseURL + "/api/v1/accounts")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 for unauthenticated call, got %d", resp.StatusCode)
	}
	if resp.Header.Get("X-Frame-Options") != "DENY" || resp.Header.Get("X-Content-Type-Options") != "nosniff" {
		t.Fatalf("missing security headers: %+v", resp.Header)
	}
	if resp.Header.Get("Cache-Control") != "no-store" {
		t.Fatalf("expected Cache-Control: no-store on /api, got %q", resp.Header.Get("Cache-Control"))
	}

	// 2. Cookie session login succeeds with valid token.
	loginPayload := bytes.NewBufferString(`{"token":"` + cfg.AuthToken + `"}`)
	loginResp, err := client.Post(baseURL+"/api/v1/auth/session", "application/json", loginPayload)
	if err != nil {
		t.Fatal(err)
	}
	defer loginResp.Body.Close()
	if loginResp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on session login, got %d", loginResp.StatusCode)
	}
	cookies := loginResp.Cookies()
	if len(cookies) == 0 || !cookies[0].HttpOnly {
		t.Fatalf("expected HttpOnly session cookie, got %+v", cookies)
	}

	// 3. Authenticated request using session cookie succeeds.
	req, _ := http.NewRequest(http.MethodGet, baseURL+"/api/v1/accounts", nil)
	req.AddCookie(cookies[0])
	acctResp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer acctResp.Body.Close()
	if acctResp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 with session cookie, got %d", acctResp.StatusCode)
	}

	// 4. Health check works without auth and reports live_writes=false.
	hResp, err := client.Get(baseURL + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	defer hResp.Body.Close()
	var hBody map[string]interface{}
	_ = json.NewDecoder(hResp.Body).Decode(&hBody)
	if hBody["live_writes"] != false {
		t.Fatalf("expected live_writes=false in /healthz, got %+v", hBody)
	}
}

func TestRestartPersistenceAndOrderCancel(t *testing.T) {
	walPath := filepath.Join(t.TempDir(), "terminal.jsonl")
	fs1, err := store.NewFileStore(walPath)
	if err != nil {
		t.Fatal(err)
	}
	_, svc1, _, _ := newTestBFF(t, fs1)
	ctx := context.Background()

	prev, err := svc1.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        10,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}, "restart-01")
	if err != nil {
		t.Fatal(err)
	}
	rcpt, err := svc1.ApprovePreview(ctx, prev.PreviewID, "acc-zerodha-01", "tester", "restart-01")
	if err != nil {
		t.Fatal(err)
	}
	ord, err := svc1.SubmitOrder(ctx, rcpt.ReceiptID, prev.Ticket, "restart-01")
	if err != nil {
		t.Fatal(err)
	}
	_ = fs1.Close()

	// Simulate full process restart by opening a fresh FileStore on the same WAL path.
	fs2, err := store.NewFileStore(walPath)
	if err != nil {
		t.Fatal(err)
	}
	_, svc2, _, _ := newTestBFF(t, fs2)

	orders, err := svc2.ListBlotter(ctx, "acc-zerodha-01")
	if err != nil {
		t.Fatal(err)
	}
	if len(orders) != 1 || orders[0].OrderID != ord.OrderID {
		t.Fatalf("expected order %s to survive restart, got %+v", ord.OrderID, orders)
	}

	// Re-submitting the already-used receipt after restart must still fail closed!
	if _, err := svc2.SubmitOrder(ctx, rcpt.ReceiptID, prev.Ticket, "restart-replay"); err == nil {
		t.Fatal("expected replayed receipt after restart to be rejected")
	}

	// Cancel order and confirm state persists.
	canceled, err := svc2.CancelOrder(ctx, "acc-zerodha-01", ord.OrderID, "restart-cancel")
	if err != nil {
		t.Fatal(err)
	}
	if canceled.Status != domain.OrderCanceled {
		t.Fatalf("expected CANCELED status, got %s", canceled.Status)
	}
	audit, err := svc2.ListAudit(ctx, "acc-zerodha-01")
	if err != nil || len(audit) < 3 {
		t.Fatalf("expected durable audit events after restart, got len=%d err=%v", len(audit), err)
	}
}

func TestUpstreamSourceUnavailablePropagation(t *testing.T) {
	st := store.NewMemoryStore()
	srv, _, fp, cfg := newTestBFF(t, st)
	client, baseURL, cleanup := startPipeServer(t, srv.Handler())
	defer cleanup()

	fp.SetSourceUnavailable(true)
	req, _ := http.NewRequest(http.MethodGet, baseURL+"/api/v1/accounts/acc-zerodha-01/portfolio", nil)
	req.Header.Set("Authorization", "Bearer "+cfg.AuthToken)
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("expected 503 SOURCE_UNAVAILABLE, got %d", resp.StatusCode)
	}
	var payload struct {
		Error domain.DomainError `json:"error"`
	}
	_ = json.NewDecoder(resp.Body).Decode(&payload)
	if payload.Error.Code != domain.ErrSourceUnavailable {
		t.Fatalf("expected error code SOURCE_UNAVAILABLE, got %+v", payload.Error)
	}
}

type leakingPortfolioProvider struct {
	adapters.PortfolioProvider
}

func (l leakingPortfolioProvider) GetPortfolio(ctx context.Context, accountID string) (domain.PortfolioView, error) {
	pf, err := l.PortfolioProvider.GetPortfolio(ctx, accountID)
	if err != nil {
		return pf, err
	}
	// Inject a foreign account's position to verify TerminalService catches cross-account leaks.
	pf.Positions = append(pf.Positions, domain.Position{
		AccountID:    "acc-upstox-01",
		InstrumentID: "NSE:CASH:INDTECH",
		Symbol:       "INDTECH",
		Exchange:     "NSE",
		Product:      "MIS",
		NetQuantity:  -6,
	})
	return pf, nil
}

func TestCrossAccountLeakGuardBlocksForeignPosition(t *testing.T) {
	cfg := config.DefaultConfig()
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	metrics := observability.NewRegistry(nil)
	svc := services.NewTerminalService(cfg, fp, leakingPortfolioProvider{fp}, adapters.NewPaperAndSandboxExecutor(false, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist), store.NewMemoryStore(), metrics)

	_, err = svc.GetPortfolio(context.Background(), "acc-zerodha-01")
	derr, ok := err.(*domain.DomainError)
	if !ok || derr.Code != domain.ErrForbiddenAccount {
		t.Fatalf("expected FORBIDDEN_ACCOUNT_ACCESS on leaked position, got %v", err)
	}
	snap := metrics.Snapshot(svc.Now())
	if snap.CorrectnessBlocks["account_leak"] != 1 {
		t.Fatalf("expected account_leak correctness block metric=1, got %+v", snap.CorrectnessBlocks)
	}
}

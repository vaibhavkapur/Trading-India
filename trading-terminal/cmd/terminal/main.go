package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"runtime"
	"sort"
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

func main() {
	cmd := "demo"
	if len(os.Args) > 1 {
		cmd = os.Args[1]
	}

	switch cmd {
	case "serve":
		if err := runServe(); err != nil {
			fmt.Fprintf(os.Stderr, "serve error: %v\n", err)
			os.Exit(1)
		}
	case "demo":
		if err := runDemo(); err != nil {
			fmt.Fprintf(os.Stderr, "demo error: %v\n", err)
			os.Exit(1)
		}
	case "report":
		outPath := ""
		if len(os.Args) > 2 {
			outPath = os.Args[2]
		}
		if err := runReport(outPath); err != nil {
			fmt.Fprintf(os.Stderr, "report error: %v\n", err)
			os.Exit(1)
		}
	case "reset":
		if err := runReset(); err != nil {
			fmt.Fprintf(os.Stderr, "reset error: %v\n", err)
			os.Exit(1)
		}
	default:
		fmt.Fprintf(os.Stderr, "usage: terminal [serve|demo|report [path]|reset]\n")
		os.Exit(2)
	}
}

func buildRuntime(cfg config.Config, logToStderr bool) (*services.TerminalService, *adapters.FixtureProvider, store.TerminalStore, error) {
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		return nil, nil, nil, err
	}
	var st store.TerminalStore
	switch cfg.StoreDriver {
	case "file":
		st, err = store.NewFileStore(cfg.StorePath)
		if err != nil {
			return nil, nil, nil, err
		}
	default:
		st = store.NewMemoryStore()
	}
	var lw *os.File
	if logToStderr {
		lw = os.Stderr
	}
	metrics := observability.NewRegistry(lw)
	exec := adapters.NewPaperAndSandboxExecutor(cfg.UpstoxSandboxEnabled, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist)
	svc := services.NewTerminalService(cfg, fp, fp, exec, st, metrics)
	return svc, fp, st, nil
}

func runServe() error {
	cfg, err := config.LoadFromEnv()
	if err != nil {
		return err
	}
	svc, _, st, err := buildRuntime(cfg, true)
	if err != nil {
		return err
	}
	defer st.Close()

	srv := bff.NewServer(cfg, svc, web.FS)
	httpServer := &http.Server{
		Addr:              cfg.Addr,
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	fmt.Fprintf(os.Stderr, "Indian Trading Terminal listening on http://%s (mode=%s, live_writes=false)\n", cfg.Addr, cfg.TradingMode)
	return httpServer.ListenAndServe()
}

func runReset() error {
	cfg, err := config.LoadFromEnv()
	if err != nil {
		return err
	}
	if cfg.StoreDriver == "file" {
		if err := os.Remove(cfg.StorePath); err != nil && !os.IsNotExist(err) {
			return err
		}
		fmt.Printf("Reset local file store at %s\n", cfg.StorePath)
		return nil
	}
	fmt.Println("Memory store resets automatically on restart.")
	return nil
}

type scenarioOutcome struct {
	Name   string                 `json:"name"`
	Passed bool                   `json:"passed"`
	Detail string                 `json:"detail"`
	Proof  map[string]interface{} `json:"proof"`
}

func runDemo() error {
	rep, err := executeValidationSuite()
	if err != nil {
		return err
	}
	fmt.Println("=== Indian Trading Terminal (Project 06/30) — Offline Synthetic Demo ===")
	fmt.Printf("Mode: %s | Fixed Clock (UTC): %s | IST Session: %s\n",
		rep.Environment.TradingMode, rep.Environment.FixedNowUTC, rep.SessionState)
	fmt.Println("Live broker execution: DISABLED (unverified; synthetic offline fixtures only)")
	fmt.Println()
	for _, sc := range rep.Scenarios {
		mark := "PASS"
		if !sc.Passed {
			mark = "FAIL"
		}
		fmt.Printf("[%s] %s\n       %s\n", mark, sc.Name, sc.Detail)
	}
	fmt.Printf("\nBenchmark (%d preview+seal iterations): avg=%.3fms p95=%.3fms max=%.3fms\n",
		rep.Benchmark.Iterations, rep.Benchmark.AvgMs, rep.Benchmark.P95Ms, rep.Benchmark.MaxMs)
	if !rep.AllPassed {
		return fmt.Errorf("one or more demo verification scenarios failed")
	}
	return nil
}

type validationReport struct {
	SchemaVersion string                        `json:"schema_version"`
	Project       string                        `json:"project"`
	GeneratedAt   string                        `json:"generated_at"`
	AllPassed     bool                          `json:"all_passed"`
	SessionState  string                        `json:"session_state"`
	Environment   reportEnv                     `json:"environment"`
	Scenarios     []scenarioOutcome             `json:"scenarios"`
	Benchmark     reportBenchmark               `json:"benchmark"`
	Accuracy      reportAccuracy                `json:"accuracy"`
	Metrics       observability.MetricsSnapshot `json:"metrics"`
	Assumptions   []string                      `json:"assumptions"`
	Verification  map[string]string             `json:"verification_status"`
}

type reportEnv struct {
	GoVersion   string `json:"go_version"`
	GOOS        string `json:"goos"`
	GOARCH      string `json:"goarch"`
	TradingMode string `json:"trading_mode"`
	FixedNowUTC string `json:"fixed_now_utc"`
	Seed        string `json:"seed"`
}

type reportBenchmark struct {
	Workload   string  `json:"workload"`
	Iterations int     `json:"iterations"`
	Units      string  `json:"units"`
	AvgMs      float64 `json:"avg_ms"`
	P95Ms      float64 `json:"p95_ms"`
	MaxMs      float64 `json:"max_ms"`
}

type reportAccuracy struct {
	MonetaryRepresentation string `json:"monetary_representation"`
	SampleInstrument       string `json:"sample_instrument"`
	Quantity               int64  `json:"quantity"`
	LimitPricePaise        int64  `json:"limit_price_paise"`
	GrossValuePaise        int64  `json:"gross_value_paise"`
	TotalChargesPaise      int64  `json:"total_charges_paise"`
	MarginRequiredPaise    int64  `json:"margin_required_paise"`
	ExactMatch             bool   `json:"exact_match"`
}

func runReport(outPath string) error {
	rep, err := executeValidationSuite()
	if err != nil {
		return err
	}
	raw, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	raw = append(raw, '\n')
	if outPath != "" {
		if err := os.WriteFile(outPath, raw, 0o600); err != nil {
			return err
		}
	} else {
		_, _ = os.Stdout.Write(raw)
	}
	if !rep.AllPassed {
		return fmt.Errorf("validation report contains failing scenarios")
	}
	return nil
}

func executeValidationSuite() (validationReport, error) {
	cfg := config.DefaultConfig()
	cfg.UpstoxSandboxEnabled = true
	svc, fp, st, err := buildRuntime(cfg, false)
	if err != nil {
		return validationReport{}, err
	}
	defer st.Close()

	ctx := context.Background()
	sess, err := svc.GetSessionState(ctx)
	if err != nil {
		return validationReport{}, err
	}

	var scenarios []scenarioOutcome

	// Scenario 1: Stale quote visibly flagged and disables price-dependent paper action.
	quotes, _, err := svc.GetQuotesForAccount(ctx, "acc-zerodha-01")
	if err != nil {
		return validationReport{}, err
	}
	var staleQuote domain.QuoteView
	for _, q := range quotes {
		if q.InstrumentID == "NSE:CASH:STALECO" {
			staleQuote = q
		}
	}
	stalePrev, err := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:STALECO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        10,
		LimitPricePaise: domain.Int64Ptr(50250),
		ExecutionMode:   domain.ModePaper,
	}, "demo-stale-01")
	if err != nil {
		return validationReport{}, err
	}
	staleBlocked := staleQuote.Freshness == domain.FreshnessStale &&
		!staleQuote.PriceDependentActionsEnabled &&
		!stalePrev.ApprovalEligible &&
		len(stalePrev.BlockingErrors) > 0 &&
		stalePrev.BlockingErrors[0].Code == domain.ErrStaleInput
	scenarios = append(scenarios, scenarioOutcome{
		Name:   "Stale quote visibly flagged and disables price-dependent paper action",
		Passed: staleBlocked,
		Detail: fmt.Sprintf("NSE:CASH:STALECO freshness=%s actions_enabled=%t preview_eligible=%t error=%s",
			staleQuote.Freshness, staleQuote.PriceDependentActionsEnabled, stalePrev.ApprovalEligible, firstCode(stalePrev.BlockingErrors)),
		Proof: map[string]interface{}{
			"instrument_id":                   staleQuote.InstrumentID,
			"freshness":                       staleQuote.Freshness,
			"age_ms":                          staleQuote.AgeMs,
			"price_dependent_actions_enabled": staleQuote.PriceDependentActionsEnabled,
			"blocking_code":                   firstCode(stalePrev.BlockingErrors),
		},
	})

	// Scenario 2: Account switching never leaks positions.
	pfZ, err := svc.GetPortfolio(ctx, "acc-zerodha-01")
	if err != nil {
		return validationReport{}, err
	}
	pfU, err := svc.GetPortfolio(ctx, "acc-upstox-01")
	if err != nil {
		return validationReport{}, err
	}
	noLeak := pfZ.AccountID == "acc-zerodha-01" && pfU.AccountID == "acc-upstox-01"
	for _, h := range pfZ.Holdings {
		if h.AccountID != "acc-zerodha-01" {
			noLeak = false
		}
	}
	for _, p := range pfZ.Positions {
		if p.AccountID != "acc-zerodha-01" || p.InstrumentID == "NSE:CASH:INDTECH" {
			noLeak = false
		}
	}
	for _, p := range pfU.Positions {
		if p.AccountID != "acc-upstox-01" || p.InstrumentID == "NSE:CASH:FIXCO" {
			noLeak = false
		}
	}
	scenarios = append(scenarios, scenarioOutcome{
		Name:   "Account switching never leaks positions",
		Passed: noLeak,
		Detail: fmt.Sprintf("acc-zerodha-01 positions=%d (FIXCO) strictly isolated from acc-upstox-01 positions=%d (INDTECH)",
			len(pfZ.Positions), len(pfU.Positions)),
		Proof: map[string]interface{}{
			"zerodha_positions": len(pfZ.Positions),
			"upstox_positions":  len(pfU.Positions),
			"isolated":          noLeak,
		},
	})

	// Scenario 3: Order preview terms cannot mutate after approval (plus valid paper + Upstox sandbox submit).
	validTicket := domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        20,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}
	prev, err := svc.PreviewOrder(ctx, validTicket, "demo-valid-01")
	if err != nil {
		return validationReport{}, err
	}
	receipt, err := svc.ApprovePreview(ctx, prev.PreviewID, "acc-zerodha-01", "demo-user", "demo-valid-01")
	if err != nil {
		return validationReport{}, err
	}
	mutated := prev.Ticket
	mutated.Quantity = 25 // attempt post-approval mutation!
	_, mutErr := svc.SubmitOrder(ctx, receipt.ReceiptID, mutated, "demo-mutate-01")
	var mutCode domain.ErrorCode
	if derr, ok := mutErr.(*domain.DomainError); ok {
		mutCode = derr.Code
	}
	// Now submit exact unmutated terms — succeeds cleanly.
	submittedOrder, err := svc.SubmitOrder(ctx, receipt.ReceiptID, prev.Ticket, "demo-submit-01")
	if err != nil {
		return validationReport{}, err
	}
	mutationBlocked := mutCode == domain.ErrPreviewTermsMutated && submittedOrder.Status == domain.OrderAcknowledged
	scenarios = append(scenarios, scenarioOutcome{
		Name:   "Order preview terms cannot mutate after approval",
		Passed: mutationBlocked,
		Detail: fmt.Sprintf("mutated quantity 20->25 blocked with %s; exact approved terms submitted as %s (%s)",
			mutCode, submittedOrder.OrderID, submittedOrder.Status),
		Proof: map[string]interface{}{
			"receipt_id":          receipt.ReceiptID,
			"mutation_error_code": mutCode,
			"accepted_order_id":   submittedOrder.OrderID,
			"paper_only":          submittedOrder.PaperOnly,
		},
	})

	// Scenario 4: WebSocket reconnect restores full snapshot (full HTTP/1.1 + RFC 6455 over in-memory pipe).
	srv := bff.NewServer(cfg, svc, web.FS)
	pl := ws.NewPipeListener()
	httpSrv := &http.Server{Handler: srv.Handler()}
	go func() { _ = httpSrv.Serve(pl) }()
	defer func() {
		_ = httpSrv.Close()
		_ = pl.Close()
	}()
	wsBase := "ws://terminal.local"
	headers := http.Header{"Authorization": []string{"Bearer " + cfg.AuthToken}}

	c1, err := ws.DialWithDialer(ctx, pl.DialContext, wsBase+"/api/v1/ws?account_id=acc-zerodha-01", headers)
	if err != nil {
		return validationReport{}, err
	}
	raw1, err := c1.ReadText(3 * time.Second)
	if err != nil {
		return validationReport{}, err
	}
	var msg1 domain.WSMessage
	_ = json.Unmarshal(raw1, &msg1)
	_ = c1.Close()

	// Update a quote while disconnected, then reconnect and verify snapshot restores latest state.
	q, _ := fp.GetQuote(ctx, "NSE:CASH:FIXCO")
	q.LastTradedPricePaise = domain.Int64Ptr(12600)
	q.AsOf = svc.Now().Add(-1 * time.Second).Format(time.RFC3339)
	fp.UpdateQuote(q)

	c2, err := ws.DialWithDialer(ctx, pl.DialContext, wsBase+"/api/v1/ws?account_id=acc-zerodha-01&reconnect=1", headers)
	if err != nil {
		return validationReport{}, err
	}
	raw2, err := c2.ReadText(3 * time.Second)
	if err != nil {
		return validationReport{}, err
	}
	_ = c2.Close()

	var msg2 struct {
		Type    string                 `json:"type"`
		Payload domain.SnapshotPayload `json:"payload"`
	}
	_ = json.Unmarshal(raw2, &msg2)
	var restoredLTP int64
	for _, rq := range msg2.Payload.Quotes {
		if rq.InstrumentID == "NSE:CASH:FIXCO" && rq.LastTradedPricePaise != nil {
			restoredLTP = *rq.LastTradedPricePaise
		}
	}
	wsRestored := msg1.Type == "snapshot" && msg2.Type == "snapshot" &&
		msg2.Payload.Account.AccountID == "acc-zerodha-01" &&
		restoredLTP == 12600 && len(msg2.Payload.Blotter) >= 1
	scenarios = append(scenarios, scenarioOutcome{
		Name:   "Websocket reconnect restores snapshot",
		Passed: wsRestored,
		Detail: fmt.Sprintf("initial snapshot received; after disconnect+quote update, reconnect restored LTP=%d paise and blotter=%d",
			restoredLTP, len(msg2.Payload.Blotter)),
		Proof: map[string]interface{}{
			"initial_msg_type":   msg1.Type,
			"reconnect_msg_type": msg2.Type,
			"restored_ltp_paise": restoredLTP,
			"restored_blotter":   len(msg2.Payload.Blotter),
		},
	})

	// Scenario 5: Live write unavailable (both preview and submit fail closed).
	_, livePrevErr := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-zerodha-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        1,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModeLive,
	}, "demo-live-01")
	var liveCode domain.ErrorCode
	if derr, ok := livePrevErr.(*domain.DomainError); ok {
		liveCode = derr.Code
	}
	liveBlocked := liveCode == domain.ErrLiveWriteUnavailable
	scenarios = append(scenarios, scenarioOutcome{
		Name:   "Live write unavailable",
		Passed: liveBlocked,
		Detail: fmt.Sprintf("live execution preview failed closed with %s", liveCode),
		Proof: map[string]interface{}{
			"requested_mode": "live",
			"error_code":     liveCode,
			"live_writes":    false,
		},
	})

	// Deterministic local benchmark (200 iterations of preview + HMAC approval seal).
	const iters = 200
	latencies := make([]float64, 0, iters)
	var sumMs float64
	for i := 0; i < iters; i++ {
		t0 := time.Now()
		p, perr := svc.PreviewOrder(ctx, validTicket, fmt.Sprintf("bench-%04d", i))
		if perr != nil {
			return validationReport{}, perr
		}
		if _, aerr := svc.ApprovePreview(ctx, p.PreviewID, "acc-zerodha-01", "bench", fmt.Sprintf("bench-%04d", i)); aerr != nil {
			return validationReport{}, aerr
		}
		ms := float64(time.Since(t0).Microseconds()) / 1000.0
		latencies = append(latencies, ms)
		sumMs += ms
	}
	sort.Float64s(latencies)
	p95 := latencies[int(float64(len(latencies)-1)*0.95)]

	// Verify exact paise arithmetic for 20 x 12550 = 251,000 paise CNC BUY on NSE.
	// Brokerage=0, STT=0.1%=251, NSE txn=0.003%=8, SEBI=0.0001%=0, Stamp=0.015%=38, GST=18%*(0+8+0)=1 => Total=298 paise.
	exactMatch := prev.GrossValuePaise != nil && *prev.GrossValuePaise == 251000 &&
		prev.Charges != nil && prev.Charges.TotalChargesPaise == 298 &&
		prev.MarginRequiredPaise != nil && *prev.MarginRequiredPaise == 251000

	allPassed := exactMatch
	for _, sc := range scenarios {
		if !sc.Passed {
			allPassed = false
		}
	}

	return validationReport{
		SchemaVersion: domain.SchemaVersionV1,
		Project:       "trading-india/trading-terminal (06/30)",
		GeneratedAt:   svc.Now().Format(time.RFC3339),
		AllPassed:     allPassed,
		SessionState:  string(sess.State),
		Environment: reportEnv{
			GoVersion:   runtime.Version(),
			GOOS:        runtime.GOOS,
			GOARCH:      runtime.GOARCH,
			TradingMode: string(cfg.TradingMode),
			FixedNowUTC: cfg.FixedNow.UTC().Format(time.RFC3339),
			Seed:        "deterministic-fixture-v1",
		},
		Scenarios: scenarios,
		Benchmark: reportBenchmark{
			Workload:   "NSE cash equity order preview + HMAC approval seal (in-memory store)",
			Iterations: iters,
			Units:      "milliseconds",
			AvgMs:      sumMs / float64(iters),
			P95Ms:      p95,
			MaxMs:      latencies[len(latencies)-1],
		},
		Accuracy: reportAccuracy{
			MonetaryRepresentation: "exact_int64_paise",
			SampleInstrument:       "NSE:CASH:FIXCO",
			Quantity:               20,
			LimitPricePaise:        12550,
			GrossValuePaise:        251000,
			TotalChargesPaise:      prev.Charges.TotalChargesPaise,
			MarginRequiredPaise:    *prev.MarginRequiredPaise,
			ExactMatch:             exactMatch,
		},
		Metrics: svc.Metrics().Snapshot(svc.Now()),
		Assumptions: []string{
			"All accounts, holdings, quotes, and fee schedules in CI/demo are 100% synthetic v1 fixtures.",
			"Live broker APIs and live order execution were NOT invoked and remain unverified/disabled.",
			"Upstox sandbox execution is simulated offline unless explicitly opted in against api-sandbox.upstox.com.",
			"All timestamps are persisted in UTC and evaluated against Asia/Kolkata (IST) NSE/BSE equity windows.",
		},
		Verification: map[string]string{
			"fixture_and_paper_tests": "verified_offline",
			"upstox_live_sandbox":     "unverified_offline_only",
			"zerodha_groww_dhan_live": "unverified_not_permitted",
		},
	}, nil
}

func firstCode(errs []domain.DomainError) domain.ErrorCode {
	if len(errs) == 0 {
		return ""
	}
	return errs[0].Code
}

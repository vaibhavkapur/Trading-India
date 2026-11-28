package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/adapters"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/audit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/killswitch"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/metrics"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sandbox"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/scenarios"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sources"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}

	sub := os.Args[1]
	args := os.Args[2:]

	var err error
	switch sub {
	case "demo":
		err = runDemo(args)
	case "report":
		err = runReport(args)
	case "serve":
		err = runServe(args)
	case "review-policy":
		err = runReviewPolicy(args)
	case "verify-audit":
		err = runVerifyAudit(args)
	default:
		usage()
		os.Exit(2)
	}

	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, `SEBI Retail Algo Compliance Engine (prototype — not regulatory certification)

Usage:
  compliance-engine demo          [-fixtures ./fixtures]
  compliance-engine report        [-fixtures ./fixtures] [-out ./reports]
  compliance-engine serve         [-fixtures ./fixtures] [-state ./.local-state] [-addr 127.0.0.1:8088]
  compliance-engine review-policy -base <policy-v1.json> -candidate <policy-v2.json>
  compliance-engine verify-audit  -log <audit_log.jsonl>`)
}

func runDemo(args []string) error {
	fs := flag.NewFlagSet("demo", flag.ContinueOnError)
	fixturesDir := fs.String("fixtures", "./fixtures", "path to synthetic fixtures directory")
	if err := fs.Parse(args); err != nil {
		return err
	}

	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(*fixturesDir, now, "")
	if err != nil {
		return err
	}
	ctx := context.Background()

	fmt.Println("=== SEBI Retail Algo Compliance Engine — Offline Synthetic Demo ===")
	fmt.Printf("Mode: fixture (offline) | Eval Time IST: %s\n\n", domain.FormatIST(now))

	// 1. Valid NSE CASH equity proposal (ALLOW + offline Upstox sandbox dispatch)
	okOrd := scenarios.BaseValidOrder(now, "demo-upstox-01", domain.BrokerUpstox, "acct_fix_upstox_01", "entity-demo-1", "198.51.100.11", domain.ActionPlace)
	okOrd.Mode = domain.ModeSandbox
	okDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: okOrd, Dispatch: true})
	fmt.Printf("[1] Valid Upstox sandbox order (NSE CASH FIXEQA):\n    Verdict=%s | Policy=%s | SandboxAdapter=%s | SandboxOrderID=%s\n",
		okDec.Verdict, okDec.PolicyVersionID, okDec.SandboxDispatch.AdapterName, okDec.SandboxDispatch.SandboxOrderID)

	// 2. Failure scenario A: Missing algo registration on black-box algo (fail closed)
	unregOrd := scenarios.BaseValidOrder(now, "demo-blackbox-unreg", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-demo-2", "198.51.100.10", domain.ActionPlace)
	unregOrd.AlgoCategory = domain.AlgoCategoryBlackBox
	unregOrd.AlgoRegistrationID = ""
	unregDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: unregOrd})
	fmt.Printf("[2] Black-box algo missing registration evidence:\n    Verdict=%s | ErrorCodes=%v\n", unregDec.Verdict, unregDec.ErrorCodes)

	// 3. Failure scenario B: Cross-broker rate-limit evasion blocked
	for i := 1; i <= 10; i++ {
		b := domain.BrokerZerodha
		acct, ip := "acct_fix_zerodha_01", "198.51.100.10"
		if i > 5 {
			b = domain.BrokerDhan
			acct, ip = "acct_fix_dhan_01", "198.51.100.13"
		}
		o := scenarios.BaseValidOrder(now, fmt.Sprintf("demo-cb-%02d", i), b, acct, "entity-demo-cb", ip, domain.ActionModify)
		_ = eng.Evaluate(ctx, engine.EvaluateRequest{Order: o})
	}
	evasion := scenarios.BaseValidOrder(now, "demo-cb-11-groww", domain.BrokerGroww, "acct_fix_groww_01", "entity-demo-cb", "198.51.100.12", domain.ActionCancel)
	evDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: evasion})
	fmt.Printf("[3] Cross-broker limit evasion (5 Zerodha + 5 Dhan -> 11th on Groww):\n    Verdict=%s | ErrorCodes=%v\n", evDec.Verdict, evDec.ErrorCodes)

	// 4. Failure scenario C: Kill switch blocks paper submissions
	_, _ = eng.SetGlobalKillSwitch(true, "demo emergency halt", "demo-operator", "corr-demo-ks")
	paperOrd := scenarios.BaseValidOrder(now, "demo-paper-halted", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-demo-ks", "198.51.100.10", domain.ActionPlace)
	paperOrd.Mode = domain.ModePaper
	paperDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: paperOrd, Dispatch: true})
	fmt.Printf("[4] Paper order submission while kill switch active:\n    Verdict=%s | ErrorCodes=%v | Dispatched=%t\n",
		paperDec.Verdict, paperDec.ErrorCodes, paperDec.SandboxDispatch != nil)

	// 5. Verify immutable SHA-256 audit chain
	ver, err := eng.AuditLog().Verify(now)
	if err != nil {
		return err
	}
	fmt.Printf("[5] Immutable Audit Hash Chain Verification:\n    Valid=%t | Records=%d | LastHash=%s...\n",
		ver.Valid, ver.RecordsChecked, ver.LastHash[:16])

	fmt.Println("\nDemo complete (all data synthetic; live broker tests: unverified).")
	return nil
}

func runReport(args []string) error {
	fs := flag.NewFlagSet("report", flag.ContinueOnError)
	fixturesDir := fs.String("fixtures", "./fixtures", "path to synthetic fixtures directory")
	outDir := fs.String("out", "./reports", "directory to write machine-readable validation report")
	if err := fs.Parse(args); err != nil {
		return err
	}

	rep, err := scenarios.RunAll(context.Background(), *fixturesDir)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(*outDir, 0o755); err != nil {
		return err
	}

	jsonPath := filepath.Join(*outDir, "validation-report.json")
	jsonBytes, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	if err := os.WriteFile(jsonPath, jsonBytes, 0o644); err != nil {
		return err
	}

	mdPath := filepath.Join(*outDir, "validation-report.md")
	if err := os.WriteFile(mdPath, []byte(renderMarkdownReport(rep)), 0o644); err != nil {
		return err
	}

	fmt.Printf("Wrote validation report:\n  JSON: %s\n  MD:   %s\n  AllPassed: %t | Scenarios: %d | AuditRecords: %d | Bench P95: %.2fus\n",
		jsonPath, mdPath, rep.AllPassed, len(rep.Scenarios), rep.AuditIntegrity.RecordsChecked, rep.Benchmark.P95LatencyUS)
	if !rep.AllPassed {
		return fmt.Errorf("one or more verification scenarios failed")
	}
	return nil
}

func runServe(args []string) error {
	fs := flag.NewFlagSet("serve", flag.ContinueOnError)
	fixturesDir := fs.String("fixtures", envOr("COMPLIANCE_FIXTURES_DIR", "./fixtures"), "path to fixtures directory")
	stateDir := fs.String("state", envOr("COMPLIANCE_STATE_DIR", "./.local-state"), "path to durable local state directory")
	addr := fs.String("addr", envOr("COMPLIANCE_LISTEN_ADDR", "127.0.0.1:8088"), "listen address")
	if err := fs.Parse(args); err != nil {
		return err
	}

	modeStr := envOr("TRADING_MODE", "fixture")
	if _, err := domain.ParseMode(modeStr); err != nil {
		return err
	}

	maxStale, err := time.ParseDuration(envOr("COMPLIANCE_POLICY_MAX_STALENESS", "720h"))
	if err != nil {
		return fmt.Errorf("invalid COMPLIANCE_POLICY_MAX_STALENESS: %w", err)
	}
	httpTimeout, err := time.ParseDuration(envOr("COMPLIANCE_HTTP_TIMEOUT", "5s"))
	if err != nil {
		return fmt.Errorf("invalid COMPLIANCE_HTTP_TIMEOUT: %w", err)
	}

	reg, err := sources.LoadFromFile(filepath.Join(*fixturesDir, "sources", "register.json"))
	if err != nil {
		return err
	}
	pStore := policy.NewStore(maxStale)
	if _, err := pStore.LoadDir(filepath.Join(*fixturesDir, "policies")); err != nil {
		return err
	}
	authProv, err := adapters.LoadFixtureAuth(filepath.Join(*fixturesDir, "auth", "sessions.json"))
	if err != nil {
		return err
	}
	instProv, err := adapters.LoadFixtureInstruments(filepath.Join(*fixturesDir, "instruments", "instruments.json"))
	if err != nil {
		return err
	}

	lim, err := ratelimit.New(filepath.Join(*stateDir, "rate_windows.json"))
	if err != nil {
		return err
	}
	ks, err := killswitch.New(filepath.Join(*stateDir, "kill_switch.json"))
	if err != nil {
		return err
	}
	verifyBoot := strings.ToLower(envOr("COMPLIANCE_VERIFY_AUDIT_ON_BOOT", "true")) != "false"
	alog, err := audit.Open(filepath.Join(*stateDir, "audit_log.jsonl"), verifyBoot)
	if err != nil {
		return err
	}

	netEnabled := strings.ToLower(envOr("COMPLIANCE_SANDBOX_NETWORK_ENABLED", "false")) == "true"
	disp, err := sandbox.NewDispatcher(sandbox.Config{
		NetworkEnabled:     netEnabled,
		UpstoxSandboxBase:  envOr("COMPLIANCE_UPSTOX_SANDBOX_BASE_URL", "https://api-sandbox.upstox.com"),
		UpstoxSandboxToken: os.Getenv("COMPLIANCE_UPSTOX_SANDBOX_TOKEN"),
		HTTPTimeout:        httpTimeout,
	})
	if err != nil {
		return err
	}

	logger := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))
	eng, err := engine.New(engine.Options{
		Sources:            reg,
		Policies:           pStore,
		Limiter:            lim,
		KillSwitch:         ks,
		AuditLog:           alog,
		Dispatcher:         disp,
		AuthProvider:       authProv,
		InstrumentProvider: instProv,
		Metrics:            metrics.NewRegistry(),
		Logger:             logger,
	})
	if err != nil {
		return err
	}

	srv := &http.Server{
		Addr:              *addr,
		Handler:           httpapi.New(eng),
		ReadHeaderTimeout: 5 * time.Second,
	}
	logger.Info("starting SEBI Retail Algo Compliance Engine",
		"addr", *addr,
		"default_mode", modeStr,
		"sandbox_network_enabled", netEnabled,
		"policies_loaded", len(pStore.List()),
	)
	return srv.ListenAndServe()
}

func runReviewPolicy(args []string) error {
	fs := flag.NewFlagSet("review-policy", flag.ContinueOnError)
	basePath := fs.String("base", "", "baseline policy JSON path")
	candPath := fs.String("candidate", "", "candidate policy JSON path")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *basePath == "" || *candPath == "" {
		return fmt.Errorf("-base and -candidate are required")
	}
	ps := policy.NewStore(0)
	base, err := ps.LoadFile(*basePath)
	if err != nil {
		return err
	}
	cand, err := ps.LoadFile(*candPath)
	if err != nil {
		return err
	}
	rep, err := policy.ReviewChange(base, cand, time.Now().UTC())
	if err != nil {
		return err
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(rep)
}

func runVerifyAudit(args []string) error {
	fs := flag.NewFlagSet("verify-audit", flag.ContinueOnError)
	logPath := fs.String("log", "", "path to audit_log.jsonl")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *logPath == "" {
		return fmt.Errorf("-log is required")
	}
	l, err := audit.Open(*logPath, false)
	if err != nil {
		return err
	}
	rep, verErr := l.Verify(time.Now().UTC())
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	_ = enc.Encode(rep)
	return verErr
}

func renderMarkdownReport(rep scenarios.ValidationReport) string {
	var b strings.Builder
	b.WriteString("# SEBI Retail Algo Compliance Engine — Validation Report\n\n")
	fmt.Fprintf(&b, "- **Generated (UTC):** `%s`\n", rep.GeneratedAtUTC.Format(time.RFC3339))
	fmt.Fprintf(&b, "- **Generated (IST):** `%s`\n", rep.GeneratedAtIST)
	fmt.Fprintf(&b, "- **Mode:** `%s`\n", rep.Mode)
	fmt.Fprintf(&b, "- **Broker Live/Sandbox Network Tests:** %s\n", rep.BrokerLiveTestsStatus)
	fmt.Fprintf(&b, "- **Overall Result:** `%t`\n\n", rep.AllPassed)

	b.WriteString("## Required & Boundary Scenarios\n\n")
	b.WriteString("| ID | Scenario | Passed | Expected Code | Details |\n")
	b.WriteString("|---|---|---|---|---|\n")
	for _, s := range rep.Scenarios {
		fmt.Fprintf(&b, "| `%s` | %s | %t | `%s` | %s |\n", s.ID, s.Name, s.Passed, s.ExpectedCode, s.Details)
	}

	b.WriteString("\n## Policy Change Review (M5 Sample)\n\n")
	fmt.Fprintf(&b, "- **Summary:** %s\n", rep.PolicyReviewSample.Summary)
	fmt.Fprintf(&b, "- **Changes Detected:** %d (highest severity: `%s`, compliance signoff required: `%t`)\n\n",
		len(rep.PolicyReviewSample.Changes), rep.PolicyReviewSample.HighestSeverity, rep.PolicyReviewSample.RequiresComplianceSignoff)

	b.WriteString("## Immutable Audit Log Integrity\n\n")
	fmt.Fprintf(&b, "- **Valid:** `%t` | **Records Checked:** %d | **Last Hash:** `%s`\n\n",
		rep.AuditIntegrity.Valid, rep.AuditIntegrity.RecordsChecked, rep.AuditIntegrity.LastHash)

	b.WriteString("## Offline Performance Baseline\n\n")
	fmt.Fprintf(&b, "- **Workload:** %s\n", rep.Benchmark.Workload)
	fmt.Fprintf(&b, "- **Seed:** `%d` | **Environment:** `%s`\n", rep.Benchmark.Seed, rep.Benchmark.Environment)
	fmt.Fprintf(&b, "- **Throughput:** %.1f evals/sec | **P50:** %.2f µs | **P95:** %.2f µs | **P99:** %.2f µs | **Max:** %.2f µs\n",
		rep.Benchmark.ThroughputOPS, rep.Benchmark.P50LatencyUS, rep.Benchmark.P95LatencyUS, rep.Benchmark.P99LatencyUS, rep.Benchmark.MaxLatencyUS)
	fmt.Fprintf(&b, "- **Note:** %s\n\n", rep.Benchmark.TargetBasisNote)

	b.WriteString("## Recorded Assumptions\n\n")
	for _, a := range rep.Assumptions {
		fmt.Fprintf(&b, "- %s\n", a)
	}
	return b.String()
}

func envOr(k, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(k)); v != "" {
		return v
	}
	return fallback
}

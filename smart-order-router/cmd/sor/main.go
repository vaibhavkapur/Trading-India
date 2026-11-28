package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"trading-india/smart-order-router/internal/adapters/fixture"
	"trading-india/smart-order-router/internal/api"
	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/observability"
	"trading-india/smart-order-router/internal/replay"
	"trading-india/smart-order-router/internal/report"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(1)
	}

	cmd := os.Args[1]
	fixturesDir := envOr("SOR_FIXTURES_DIR", "fixtures")

	switch cmd {
	case "demo":
		if err := runDemo(fixturesDir); err != nil {
			fmt.Fprintf(os.Stderr, "demo failed: %v\n", err)
			os.Exit(1)
		}
	case "replay":
		if err := runReplay(fixturesDir); err != nil {
			fmt.Fprintf(os.Stderr, "replay failed: %v\n", err)
			os.Exit(1)
		}
	case "report":
		outPath := "out/validation.json"
		if len(os.Args) >= 3 {
			outPath = os.Args[2]
		}
		if err := runReport(fixturesDir, outPath); err != nil {
			fmt.Fprintf(os.Stderr, "report failed: %v\n", err)
			os.Exit(1)
		}
	case "serve":
		if err := runServe(fixturesDir); err != nil {
			fmt.Fprintf(os.Stderr, "serve failed: %v\n", err)
			os.Exit(1)
		}
	default:
		usage()
		os.Exit(1)
	}
}

func usage() {
	fmt.Println("Indian Smart Order Router (sor.v1) — offline synthetic/paper MVP")
	fmt.Println("Usage: sor <demo|replay|report [output.json]|serve>")
}

func runDemo(fixturesDir string) error {
	ctx := context.Background()
	snap, err := fixture.LoadSnapshot(fixturesDir)
	if err != nil {
		return err
	}
	corpus, err := fixture.LoadCorpus(fixturesDir)
	if err != nil {
		return err
	}

	eng := router.NewEngine()
	journal, err := store.NewFileJournalStore("")
	if err != nil {
		return err
	}
	gw := gateway.NewPaperGateway(journal)
	fixedNow, _ := time.Parse(time.RFC3339, "2026-11-28T03:45:00Z")
	gw.SetClock(func() time.Time { return fixedNow })

	fmt.Println("=== Indian Smart Order Router — Synthetic Local Demo (TRADING_MODE=fixture) ===")
	fmt.Println("Note: All inputs are synthetic fixtures. No live broker endpoints are called.")
	fmt.Println()

	// 1. Eligible NSE/BSE equity order
	order := corpus.Orders[0]
	dec := eng.Route(ctx, order, snap)
	fmt.Printf("[1] Primary Route Proposal: %s %d %s (%s/%s)\n", order.Side, order.Quantity, order.Instrument.Symbol, order.Instrument.Segment, order.Product)
	fmt.Printf("    Decision ID: %s | Status: %s | Evaluated: %s (IST: %s)\n", dec.DecisionID, dec.Status, dec.DecidedAtUTC, dec.DecidedAtIST)
	if dec.SelectedRoute != nil {
		sel := dec.SelectedRoute
		fmt.Printf("    Winner: %s (%s) on %s | Score: %d/100000 | Ref Price: %s | Est Fees: %s\n",
			sel.Broker, sel.AccountAlias, sel.Venue, sel.Score.TotalScore,
			domain.FormatINR(sel.Score.ReferencePricePaise), sel.Score.FeeBreakdown.TotalChargesINR)
	}
	for _, r := range dec.Rationale {
		fmt.Printf("    Rationale: %s\n", r)
	}
	fmt.Println("    Sensitivity Analysis:")
	for _, s := range dec.SensitivityAnalysis {
		fmt.Printf("      - %-24s -> %s/%s (score=%d, changed=%v)\n", s.ScenarioName, s.TopBroker, s.TopVenue, s.TopScore, s.ChangedFromPrimary)
	}

	execRep := gw.Execute(ctx, dec)
	fmt.Printf("    Paper Execution: state=%s | broker=%s/%s | explanation=%s\n\n", execRep.FinalState, execRep.SelectedBroker, execRep.SelectedVenue, execRep.Explanation)

	// 2. Failure scenario A: Stale quote rejection
	staleOrder := corpus.Orders[len(corpus.Orders)-1]
	staleDec := eng.Route(ctx, staleOrder, snap)
	fmt.Printf("[2] Failure Scenario — Stale Quote (%s):\n", staleOrder.Instrument.Symbol)
	fmt.Printf("    Status: %s | ErrorCode: %s\n", staleDec.Status, staleDec.ErrorCode)
	fmt.Printf("    Rationale: %s\n\n", staleDec.Rationale[0])

	// 3. Failure scenario B: Ambiguous acknowledgment blocks broker fallback
	ambigOrder := corpus.Orders[1]
	ambigOrder.ClientOrderID = "cid-demo-ambig-001"
	ambigOrder.ExecutionMode = domain.ModePaper
	ambigDec := eng.Route(ctx, ambigOrder, snap)
	gw.SetBrokerOutcome(ambigDec.SelectedRoute.Broker, gateway.OutcomeAmbiguousAck)
	ambigRep := gw.Execute(ctx, ambigDec)
	retryRep := gw.Execute(ctx, ambigDec)
	fmt.Printf("[3] Failure Scenario — Ambiguous Acknowledgment Guard (%s on %s):\n", ambigOrder.Instrument.Symbol, ambigDec.SelectedRoute.Broker)
	fmt.Printf("    1st Attempt: state=%s | attempts=%d | locked=%v | code=%s\n", ambigRep.FinalState, len(ambigRep.Attempts), ambigRep.AmbiguousLocked, ambigRep.ErrorCode)
	fmt.Printf("    2nd Reroute Attempt: state=%s | attempts=%d | code=%s\n\n", retryRep.FinalState, len(retryRep.Attempts), retryRep.ErrorCode)

	// 4. M4 Corpus Replay summary
	corpusRep := replay.RunCorpusReplay(ctx, eng, corpus.Seed, corpus.Orders, snap)
	fmt.Printf("[4] M4 Synthetic Corpus Replay (seed=%d, orders=%d):\n", corpusRep.Seed, corpusRep.TotalOrders)
	fmt.Printf("    %-30s %6s %8s %12s %8s %8s\n", "STRATEGY", "ROUTED", "NO_ROUTE", "TOTAL_FEES", "AVG_P95", "HEALTH")
	for _, b := range corpusRep.Baselines {
		fmt.Printf("    %-30s %6d %8d %12s %6dms %5dbps\n",
			b.Strategy, b.RoutedOrders, b.NoRouteOrders, b.TotalFeesINR, b.AvgP95LatencyMs, b.AvgHealthSuccessBps)
	}
	return nil
}

func runReplay(fixturesDir string) error {
	ctx := context.Background()
	snap, err := fixture.LoadSnapshot(fixturesDir)
	if err != nil {
		return err
	}
	corpus, err := fixture.LoadCorpus(fixturesDir)
	if err != nil {
		return err
	}
	rep := replay.RunCorpusReplay(ctx, router.NewEngine(), corpus.Seed, corpus.Orders, snap)
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(rep)
}

func runReport(fixturesDir, outPath string) error {
	ctx := context.Background()
	rep, err := report.Generate(ctx, fixturesDir)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(outPath), 0o755); err != nil {
		return err
	}
	raw, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	if err := os.WriteFile(outPath, append(raw, '\n'), 0o644); err != nil {
		return err
	}
	if !rep.AllScenariosPassed {
		return fmt.Errorf("one or more required verification scenarios failed; see %s", outPath)
	}
	fmt.Printf("Wrote validation report to %s (all_scenarios_passed=%v, benchmark_p95=%dus)\n",
		outPath, rep.AllScenariosPassed, rep.Benchmark.P95Microseconds)
	return nil
}

func runServe(fixturesDir string) error {
	mode := domain.ExecutionMode(envOr("TRADING_MODE", string(domain.ModeFixture)))
	if err := domain.ValidateExecutionMode(mode); err != nil {
		return err
	}
	snap, err := fixture.LoadSnapshot(fixturesDir)
	if err != nil {
		return err
	}
	journalPath := envOr("SOR_JOURNAL_PATH", "out/journal.jsonl")
	st, err := store.NewFileJournalStore(journalPath)
	if err != nil {
		return err
	}
	timeoutMs, _ := strconv.Atoi(envOr("SOR_EVAL_TIMEOUT_MS", "250"))
	bindAddr := envOr("SOR_BIND_ADDR", "127.0.0.1:8082")

	srv := &api.Server{
		Mode:        mode,
		Engine:      router.NewEngine(),
		Gateway:     gateway.NewPaperGateway(st),
		Store:       st,
		Snapshot:    snap,
		Metrics:     observability.NewMetrics(),
		Logger:      observability.NewRedactedLogger(os.Stdout),
		EvalTimeout: time.Duration(timeoutMs) * time.Millisecond,
	}

	httpServer := &http.Server{
		Addr:              bindAddr,
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       10 * time.Second,
		WriteTimeout:      10 * time.Second,
	}
	srv.Logger.Info("startup", "server_listening", map[string]any{
		"bind_addr":      bindAddr,
		"execution_mode": mode,
	})
	return httpServer.ListenAndServe()
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

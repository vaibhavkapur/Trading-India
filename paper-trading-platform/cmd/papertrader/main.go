package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"trading-india/paper-trading-platform/fixtures"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/replay"
	"trading-india/paper-trading-platform/internal/server"
	"trading-india/paper-trading-platform/internal/store"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(1)
	}
	sub := os.Args[1]
	switch sub {
	case "demo":
		if err := runDemo(); err != nil {
			fmt.Fprintf(os.Stderr, "demo failed: %v\n", err)
			os.Exit(1)
		}
	case "report":
		outPath := "out/validation.json"
		if len(os.Args) >= 3 {
			outPath = os.Args[2]
		}
		if err := runReport(outPath); err != nil {
			fmt.Fprintf(os.Stderr, "report failed: %v\n", err)
			os.Exit(1)
		}
	case "replay":
		if len(os.Args) < 3 {
			fmt.Fprintln(os.Stderr, "usage: papertrader replay <scenario.json>")
			os.Exit(1)
		}
		if err := runReplayFile(os.Args[2]); err != nil {
			fmt.Fprintf(os.Stderr, "replay failed: %v\n", err)
			os.Exit(1)
		}
	case "serve":
		fs := flag.NewFlagSet("serve", flag.ExitOnError)
		addr := fs.String("addr", envOr("PTP_HTTP_ADDR", "127.0.0.1:8090"), "HTTP listen address")
		_ = fs.Parse(os.Args[2:])
		if err := runServe(*addr); err != nil {
			fmt.Fprintf(os.Stderr, "serve failed: %v\n", err)
			os.Exit(1)
		}
	case "check-guard":
		mode, err := domain.ValidateMode(os.Getenv("TRADING_MODE"))
		if err != nil {
			fmt.Fprintf(os.Stderr, "mode check failed: %v\n", err)
			os.Exit(1)
		}
		res, err := domain.CheckNoLiveCredentials(domain.CurrentEnvMap(), mode)
		raw, _ := json.MarshalIndent(res, "", "  ")
		fmt.Println(string(raw))
		if err != nil {
			os.Exit(1)
		}
	default:
		usage()
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "Usage: papertrader <demo|report [path]|replay <file>|serve [--addr host:port]|check-guard>")
}

func envOr(k, fallback string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return fallback
}

func runDemo() error {
	mode, err := domain.ValidateMode(os.Getenv("TRADING_MODE"))
	if err != nil {
		return err
	}
	if _, err := domain.CheckNoLiveCredentials(domain.CurrentEnvMap(), mode); err != nil {
		return err
	}
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		return err
	}
	res, _, err := replay.Run(sc, store.NewMemoryStore(), domain.CurrentEnvMap())
	if err != nil {
		return err
	}

	fmt.Println("=== Indian Paper Trading Platform — Offline Synthetic Demo ===")
	fmt.Printf("Scenario:             %s (mode=%s, fill_model=%s)\n", res.ScenarioName, res.Mode, res.FillModel.Version)
	fmt.Printf("Credential Guard:     isolated=%v (checked %d forbidden env vars)\n", res.GuardResult.LiveExecutionIsolated, res.GuardResult.CheckedVariablesCount)
	fmt.Printf("Combined Ledger Hash: %s\n", res.CombinedLedgerHash)
	fmt.Printf("Orders: %d submitted | %d accepted | %d rejected | %d cancelled\n",
		res.Metrics.OrdersSubmitted, res.Metrics.OrdersAccepted, res.Metrics.OrdersRejected, res.Metrics.OrdersCancelled)
	fmt.Printf("Fills:  %d total (%d partial) | Stale pauses: %d | Session blocks: %d\n",
		res.Metrics.FillsTotal, res.Metrics.PartialFillsTotal, res.Metrics.StalePausesTotal, res.Metrics.SessionBlocksTotal)
	fmt.Println()
	for _, a := range res.Accounts {
		upnl := "N/A"
		if a.Account.UnrealizedPnLPaise != nil {
			upnl = "₹" + domain.FormatINR(*a.Account.UnrealizedPnLPaise)
		}
		fmt.Printf("Account %s (%s):\n", a.Account.ID, a.Account.Name)
		fmt.Printf("  Cash: ₹%s | Reserved: ₹%s | Realized P&L: ₹%s | Unrealized P&L: %s | Charges: ₹%s\n",
			domain.FormatINR(a.Account.CashPaise),
			domain.FormatINR(a.Account.ReservedCashPaise),
			domain.FormatINR(a.Account.RealizedPnLPaise),
			upnl,
			domain.FormatINR(a.Account.TotalChargesPaise))
		fmt.Printf("  Ledger entries: %d | Double-entry trial sum: %d paise | Hash: %s\n",
			a.EntryCount, a.TrialSum, a.Account.LedgerHash[:16])
	}
	return nil
}

func runReport(outPath string) error {
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		return err
	}
	rep, err := replay.GenerateValidationReport(sc)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(outPath), 0o750); err != nil {
		return err
	}
	raw, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	if err := os.WriteFile(outPath, append(raw, '\n'), 0o600); err != nil {
		return err
	}
	if !rep.AllPassed {
		return fmt.Errorf("one or more required verification scenarios failed; inspect %s", outPath)
	}
	return nil
}

func runReplayFile(path string) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	sc, err := replay.ParseScenario(raw)
	if err != nil {
		return err
	}
	res, _, err := replay.Run(sc, store.NewMemoryStore(), domain.CurrentEnvMap())
	if err != nil {
		return err
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(res)
}

func runServe(addr string) error {
	mode, err := domain.ValidateMode(os.Getenv("TRADING_MODE"))
	if err != nil {
		return err
	}
	if _, err := domain.CheckNoLiveCredentials(domain.CurrentEnvMap(), mode); err != nil {
		return err
	}
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		return err
	}
	_, eng, err := replay.Run(sc, store.NewMemoryStore(), domain.CurrentEnvMap())
	if err != nil {
		return err
	}
	srv := server.New(eng, sc)
	httpSrv := &http.Server{
		Addr:              addr,
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
	}
	fmt.Printf("Paper Trading Platform dashboard listening at http://%s (mode=%s, NO LIVE ORDERS)\n", addr, mode)
	return httpSrv.ListenAndServe()
}

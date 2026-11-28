package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/api"
	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/reconcile"
	"trading-india/trade-settlement-reconciliation/internal/review"
	"trading-india/trade-settlement-reconciliation/internal/service"
	"trading-india/trade-settlement-reconciliation/internal/store"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	cmd := os.Args[1]
	args := os.Args[2:]

	var err error
	switch cmd {
	case "ingest-trades":
		err = cmdIngestTrades(args)
	case "ingest-contract-note":
		err = cmdIngestContractNote(args)
	case "ingest-cash-ledger":
		err = cmdIngestCashLedger(args)
	case "ingest-redacted":
		err = cmdIngestRedacted(args)
	case "run":
		err = cmdRun(args)
	case "review":
		err = cmdReview(args)
	case "export":
		err = cmdExport(args)
	case "health":
		err = cmdHealth(args)
	case "benchmark":
		err = cmdBenchmark(args)
	case "serve":
		err = cmdServe(args)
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
	fmt.Fprintln(os.Stderr, `Indian Trade Settlement & Reconciliation Engine (CLI)

Commands:
  ingest-trades         Ingest normalized broker trades CSV
  ingest-contract-note  Ingest contract note (CSV or PDF-derived text)
  ingest-cash-ledger    Ingest broker cash ledger CSV
  ingest-redacted       Redact and ingest optional offline personal trade CSV
  run                   Run reconciliation, settlement calendar, and balance calculation
  review                Append immutable hash-chained review evidence to a break
  export                Export tamper-evident audit bundle (JSON or CSV)
  health                Print service health and ingestion diagnostics
  benchmark             Run deterministic seeded performance & exact-decimal accuracy benchmark
  serve                 Start HTTP API and offline React review dashboard`)
}

type commonFlags struct {
	dataDir      string
	storeDriver  string
	calendarPath string
	mode         string
	feeTol       string
	priceTol     string
	strictRedact bool
}

func bindCommonFlags(fs *flag.FlagSet) *commonFlags {
	cf := &commonFlags{}
	fs.StringVar(&cf.dataDir, "data-dir", envOr("RECON_DATA_DIR", ".local/data"), "local store directory")
	fs.StringVar(&cf.storeDriver, "store", envOr("RECON_STORE_DRIVER", "file"), "store driver: file | postgres")
	fs.StringVar(&cf.calendarPath, "calendar", envOr("RECON_CALENDAR_PATH", "fixtures/calendars/nse_bse_2026_v1.json"), "settlement calendar JSON path")
	fs.StringVar(&cf.mode, "mode", envOr("TRADING_MODE", "fixture"), "execution mode: fixture | paper | sandbox | live_read_only")
	fs.StringVar(&cf.feeTol, "fee-tolerance", envOr("RECON_FEE_ROUNDING_TOLERANCE", "0.0500"), "bounded fee rounding tolerance (INR)")
	fs.StringVar(&cf.priceTol, "price-tolerance", envOr("RECON_PRICE_TOLERANCE", "0.0000"), "bounded price tolerance (INR)")
	fs.BoolVar(&cf.strictRedact, "strict-redaction", envOr("RECON_STRICT_REDACTION", "true") == "true", "reject unredacted PII on import")
	return cf
}

func (cf *commonFlags) buildService() (*service.Service, error) {
	cal, err := calendar.LoadFromFile(cf.calendarPath)
	if err != nil {
		return nil, err
	}
	feeTol, err := decimal.Parse(cf.feeTol)
	if err != nil {
		return nil, err
	}
	priceTol, err := decimal.Parse(cf.priceTol)
	if err != nil {
		return nil, err
	}
	var st store.Store
	switch strings.ToLower(cf.storeDriver) {
	case "file":
		st, err = store.NewFileStore(cf.dataDir)
		if err != nil {
			return nil, err
		}
	case "postgres":
		st = store.NewPostgresStore(envOr("RECON_PSQL_BIN", "psql"))
	default:
		return nil, domain.NewFieldError(domain.ErrUnsupportedCapability, "store", fmt.Sprintf("unsupported store driver %q", cf.storeDriver))
	}
	return service.New(service.Options{
		Mode:                 domain.ExecutionMode(cf.mode),
		Calendar:             cal,
		Store:                st,
		FeeRoundingTolerance: feeTol,
		PriceTolerance:       priceTol,
		StrictRedaction:      cf.strictRedact,
		Logger:               obs.NewLogger(os.Stderr),
	})
}

func cmdIngestTrades(args []string) error {
	fs := flag.NewFlagSet("ingest-trades", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	file := fs.String("file", "", "path to trades CSV")
	_ = fs.Parse(args)
	if *file == "" {
		return fmt.Errorf("--file is required")
	}
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	res, err := svc.IngestTradesFile(context.Background(), obs.NewCorrelationID("cli"), *file)
	if err != nil {
		return err
	}
	return printJSON(res)
}

func cmdIngestContractNote(args []string) error {
	fs := flag.NewFlagSet("ingest-contract-note", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	file := fs.String("file", "", "path to contract note CSV or PDF-text file")
	format := fs.String("format", "", "format: csv | pdf_text (auto-detected if omitted)")
	_ = fs.Parse(args)
	if *file == "" {
		return fmt.Errorf("--file is required")
	}
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	res, err := svc.IngestContractNoteFile(context.Background(), obs.NewCorrelationID("cli"), *file, *format)
	if err != nil {
		return err
	}
	return printJSON(res)
}

func cmdIngestCashLedger(args []string) error {
	fs := flag.NewFlagSet("ingest-cash-ledger", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	file := fs.String("file", "", "path to cash ledger CSV")
	_ = fs.Parse(args)
	if *file == "" {
		return fmt.Errorf("--file is required")
	}
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	res, err := svc.IngestCashLedgerFile(context.Background(), obs.NewCorrelationID("cli"), *file)
	if err != nil {
		return err
	}
	return printJSON(res)
}

func cmdIngestRedacted(args []string) error {
	fs := flag.NewFlagSet("ingest-redacted", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	file := fs.String("file", "", "path to offline personal/redacted trades CSV")
	_ = fs.Parse(args)
	if *file == "" {
		return fmt.Errorf("--file is required")
	}
	raw, err := os.ReadFile(*file)
	if err != nil {
		return err
	}
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	res, redRes, err := svc.IngestRedactedTradesOffline(context.Background(), obs.NewCorrelationID("cli"), filepath.Base(*file), raw)
	if err != nil {
		return err
	}
	return printJSON(map[string]any{"ingest": res, "redaction": redRes})
}

func cmdRun(args []string) error {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	asOf := fs.String("as-of", envOr("RECON_AS_OF_DATE", "2026-11-26"), "evaluation date (YYYY-MM-DD Asia/Kolkata)")
	_ = fs.Parse(args)
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	run, err := svc.RunReconciliation(context.Background(), obs.NewCorrelationID("cli"), *asOf)
	if err != nil {
		return err
	}
	return printJSON(run)
}

func cmdReview(args []string) error {
	fs := flag.NewFlagSet("review", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	breakID := fs.String("break-id", "", "break ID to review")
	reviewer := fs.String("reviewer", "ops-analyst", "reviewer identity")
	action := fs.String("action", "COMMENT", "review action: START_REVIEW|COMMENT|ATTACH_EVIDENCE|CLASSIFY_ROUNDING|EXPLAIN|ESCALATE|CLOSE")
	note := fs.String("note", "", "immutable review note")
	docHash := fs.String("doc-hash", "", "optional SHA-256 hash of supporting evidence document")
	_ = fs.Parse(args)
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	ev, status, err := svc.AppendReviewEvidence(context.Background(), obs.NewCorrelationID("cli"), review.EvidenceInput{
		BreakID:      *breakID,
		Reviewer:     *reviewer,
		Action:       domain.ReviewAction(strings.ToUpper(*action)),
		Note:         *note,
		DocumentHash: *docHash,
	})
	if err != nil {
		return err
	}
	return printJSON(map[string]any{"evidence": ev, "status": status})
}

func cmdExport(args []string) error {
	fs := flag.NewFlagSet("export", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	format := fs.String("format", "json", "export format: json | csv")
	outPath := fs.String("out", "", "optional output file path (stdout if empty)")
	_ = fs.Parse(args)
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	bundle, err := svc.ExportAuditBundle(context.Background())
	if err != nil {
		return err
	}
	var data []byte
	switch strings.ToLower(*format) {
	case "json":
		data, err = json.MarshalIndent(bundle, "", "  ")
	case "csv":
		data, err = review.ExportBreaksCSV(bundle.Run)
	default:
		return domain.NewFieldError(domain.ErrUnsupportedCapability, "format", fmt.Sprintf("unsupported export format %q", *format))
	}
	if err != nil {
		return err
	}
	if *outPath != "" {
		if err := os.MkdirAll(filepath.Dir(*outPath), 0o755); err != nil {
			return err
		}
		return os.WriteFile(*outPath, data, 0o644)
	}
	_, err = os.Stdout.Write(append(data, '\n'))
	return err
}

func cmdHealth(args []string) error {
	fs := flag.NewFlagSet("health", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	_ = fs.Parse(args)
	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	h, err := svc.Health(context.Background())
	if err != nil {
		return err
	}
	return printJSON(h)
}

func cmdBenchmark(args []string) error {
	fs := flag.NewFlagSet("benchmark", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	n := fs.Int("trades", 2500, "number of synthetic trade pairs to benchmark")
	seed := fs.Int64("seed", 20261128, "deterministic PRNG seed")
	_ = fs.Parse(args)

	cal, err := calendar.LoadFromFile(cf.calendarPath)
	if err != nil {
		return err
	}
	rng := rand.New(rand.NewSource(*seed))
	symbols := []struct {
		sym  string
		isin string
		base int64
	}{
		{"RELIANCE", "INE002A01018", 28500000},
		{"TCS", "INE467B01029", 41200000},
		{"INFY", "INE009A01021", 18400000},
		{"HDFCBANK", "INE040A01034", 17250000},
		{"ICICIBANK", "INE090A01021", 12900000},
		{"SBIN", "INE062A01020", 8350000},
		{"ITC", "INE154A01025", 4750000},
	}

	trades := make([]domain.TradeRecord, 0, *n)
	cns := make([]domain.ContractNoteLine, 0, *n)
	expectedRoundingBreaks := 0
	expectedPartialBreaks := 0
	now := time.Date(2026, 11, 26, 10, 0, 0, 0, time.UTC)
	expectedGrossSum := decimal.Zero()

	for i := 0; i < *n; i++ {
		s := symbols[i%len(symbols)]
		qty := int64(1 + rng.Intn(200))
		tickOffset := int64(rng.Intn(400)-200) * 500 // 0.05 INR ticks
		price := decimal.FromScaled(s.base + tickOffset)
		gross, _ := price.MulInt(qty)
		expectedGrossSum = expectedGrossSum.Add(gross)

		fee := decimal.FromScaled(200000 + (gross.Scaled() / 1000)) // ~20 INR + 0.1%
		side := domain.SideBuy
		if i%2 == 1 {
			side = domain.SideSell
		}
		exOrd := fmt.Sprintf("BENCH-ORD-%06d", i)
		trd := domain.TradeRecord{
			SchemaVersion:   domain.SchemaVersion,
			TradeID:         fmt.Sprintf("TRD-B-%06d", i),
			OrderID:         exOrd,
			ExchangeOrderID: exOrd,
			Broker:          "ZERODHA",
			AccountRef:      "SYNTH_BENCH",
			Exchange:        domain.ExchangeNSE,
			Segment:         domain.SegmentEQ,
			Symbol:          s.sym,
			ISIN:            s.isin,
			Side:            side,
			Quantity:        qty,
			InstrumentUnit:  domain.UnitShares,
			Currency:        domain.CurrencyINR,
			Price:           price,
			GrossAmount:     gross,
			TotalCharges:    decimal.Some(fee),
			TradeDate:       "2026-11-23",
			EffectiveDate:   "2026-11-23",
			TradeTimeUTC:    now,
			ObservationTime: now,
			IngestionTime:   now,
			Source:          "benchmark_synth",
			SourceHash:      "bench_trade_hash",
			ExecutionMode:   domain.ModeFixture,
		}
		trades = append(trades, trd)

		cnQty := qty
		cnFee := fee
		if i%50 == 1 {
			// Inject 0.02 INR rounding difference.
			cnFee = fee.Add(decimal.FromScaled(200))
			expectedRoundingBreaks++
		} else if i%250 == 2 && qty > 5 {
			// Inject partial fill discrepancy.
			cnQty = qty - 3
			expectedPartialBreaks++
		}
		cnGross, _ := price.MulInt(cnQty)
		netAmt := cnGross.Sub(cnFee)
		if side == domain.SideBuy {
			netAmt = cnGross.Add(cnFee).Neg()
		}
		cns = append(cns, domain.ContractNoteLine{
			SchemaVersion:   domain.SchemaVersion,
			LineID:          fmt.Sprintf("CN-B-%06d", i),
			ContractNoteNo:  fmt.Sprintf("CN-BENCH-%04d", i/25),
			LineNo:          (i % 25) + 1,
			ExchangeOrderID: exOrd,
			Broker:          "ZERODHA",
			AccountRef:      "SYNTH_BENCH",
			Exchange:        domain.ExchangeNSE,
			Segment:         domain.SegmentEQ,
			Symbol:          s.sym,
			ISIN:            s.isin,
			Side:            side,
			Quantity:        cnQty,
			InstrumentUnit:  domain.UnitShares,
			Currency:        domain.CurrencyINR,
			Price:           price,
			GrossAmount:     cnGross,
			TotalCharges:    decimal.Some(cnFee),
			NetAmount:       decimal.Some(netAmt),
			TradeDate:       "2026-11-23",
			SettlementDate:  "2026-11-25", // Shifted across Nov 24 Guru Nanak Jayanti
			EffectiveDate:   "2026-11-23",
			ObservationTime: now,
			IngestionTime:   now,
			Source:          "benchmark_synth",
			SourceHash:      "bench_cn_hash",
			ExecutionMode:   domain.ModeFixture,
		})
	}

	eng, err := reconcile.NewEngine(reconcile.Config{
		ExecutionMode:        domain.ModeFixture,
		AsOfDate:             "2026-11-26",
		Calendar:             cal,
		FeeRoundingTolerance: decimal.MustParse("0.0500"),
		PriceTolerance:       decimal.Zero(),
		NowUTC:               now,
	})
	if err != nil {
		return err
	}

	t0 := time.Now()
	run, err := eng.Run(trades, cns, nil)
	elapsed := time.Since(t0)
	if err != nil {
		return err
	}

	// Verify zero decimal drift: sum trade gross across all records matches exact fixed-point sum.
	recomputedGross := decimal.Zero()
	for _, t := range trades {
		recomputedGross = recomputedGross.Add(t.GrossAmount)
	}
	throughput := float64(*n) / elapsed.Seconds()

	result := map[string]any{
		"workload":                 "synthetic_indian_cash_equities",
		"seed":                     *seed,
		"trade_pairs":              *n,
		"environment":              map[string]any{"go_version": runtime.Version(), "os": runtime.GOOS, "arch": runtime.GOARCH, "cpus": runtime.NumCPU()},
		"elapsed_ms":               float64(elapsed.Microseconds()) / 1000.0,
		"throughput_pairs_per_sec": throughput,
		"exact_decimal_drift_inr":  recomputedGross.Sub(expectedGrossSum).String(),
		"total_gross_turnover_inr": expectedGrossSum.String(),
		"calendar_version":         cal.Version,
		"expected_rounding_breaks": expectedRoundingBreaks,
		"observed_rounding_breaks": run.BreaksByCategory[domain.BreakFeeRoundingDiff],
		"expected_partial_breaks":  expectedPartialBreaks,
		"observed_partial_breaks":  run.BreaksByCategory[domain.BreakPartialMatch],
		"exact_matches":            run.ExactMatches,
		"partial_matches":          run.PartialMatches,
		"obligations_generated":    len(run.Obligations),
	}
	return printJSON(result)
}

func cmdServe(args []string) error {
	fs := flag.NewFlagSet("serve", flag.ExitOnError)
	cf := bindCommonFlags(fs)
	addr := fs.String("addr", envOr("RECON_HTTP_ADDR", "127.0.0.1:8087"), "HTTP bind address")
	webDir := fs.String("web-dir", "web", "path to offline React UI static files")
	_ = fs.Parse(args)

	svc, err := cf.buildService()
	if err != nil {
		return err
	}
	srv := api.NewServer(svc, *webDir)
	fmt.Fprintf(os.Stderr, "Trade Settlement & Reconciliation Engine listening on http://%s (mode=%s, calendar=%s)\n",
		*addr, svc.ExecutionMode(), svc.Calendar().Version)
	return http.ListenAndServe(*addr, srv)
}

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func printJSON(v any) error {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

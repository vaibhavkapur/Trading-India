package replay

import (
	"encoding/json"
	"fmt"
	"runtime"
	"time"

	"trading-india/paper-trading-platform/internal/charges"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/engine"
	"trading-india/paper-trading-platform/internal/observability"
	"trading-india/paper-trading-platform/internal/session"
	"trading-india/paper-trading-platform/internal/store"
)

// ScenarioAccount defines a funded virtual account in a replay scenario.
type ScenarioAccount struct {
	ID               string       `json:"id"`
	Name             string       `json:"name"`
	InitialCashPaise domain.Paise `json:"initial_cash_paise"`
}

// ScenarioEvent represents a single ordered event in a deterministic replay fixture.
type ScenarioEvent struct {
	Step        int                  `json:"step"`
	Kind        string               `json:"kind"` // QUOTE, ORDER, CANCEL, CHECK_STALE
	ClockUTC    time.Time            `json:"clock_utc"`
	Quote       *domain.Quote        `json:"quote,omitempty"`
	Order       *domain.OrderRequest `json:"order,omitempty"`
	CancelOrder string               `json:"cancel_order_client_id,omitempty"`
	AccountID   string               `json:"account_id,omitempty"`
	ExpectError domain.ErrorCode     `json:"expect_error,omitempty"`
	Description string               `json:"description,omitempty"`
}

// Scenario is a self-contained, versioned synthetic replay specification.
type Scenario struct {
	SchemaVersion  string                  `json:"schema_version"`
	Name           string                  `json:"name"`
	Seed           int64                   `json:"seed"`
	Mode           domain.TradingMode      `json:"mode"`
	MaxStaleMs     int64                   `json:"max_stale_ms"`
	FillModel      domain.FillModelVersion `json:"fill_model"`
	ChargeSchedule charges.Schedule        `json:"charge_schedule"`
	SessionConfig  session.Config          `json:"session_config"`
	Instruments    []domain.Instrument     `json:"instruments"`
	Accounts       []ScenarioAccount       `json:"accounts"`
	Events         []ScenarioEvent         `json:"events"`
}

// StepResult records the deterministic outcome of executing a single ScenarioEvent.
type StepResult struct {
	Step        int              `json:"step"`
	Kind        string           `json:"kind"`
	Description string           `json:"description,omitempty"`
	ClockUTC    time.Time        `json:"clock_utc"`
	OrderID     string           `json:"order_id,omitempty"`
	OrderStatus string           `json:"order_status,omitempty"`
	FillCount   int              `json:"fill_count,omitempty"`
	StalePaused []string         `json:"stale_paused,omitempty"`
	ErrorCode   domain.ErrorCode `json:"error_code,omitempty"`
	ErrorMsg    string           `json:"error_msg,omitempty"`
}

// AccountSummary holds final account metrics and positions after replay.
type AccountSummary struct {
	Account    domain.PaperAccount `json:"account"`
	Positions  []domain.Position   `json:"positions"`
	EntryCount int                 `json:"entry_count"`
	TrialSum   domain.Paise        `json:"trial_balance_sum_paise"`
}

// ReplayResult is the deterministic output of running a Scenario.
type ReplayResult struct {
	SchemaVersion      string                        `json:"schema_version"`
	ScenarioName       string                        `json:"scenario_name"`
	Mode               domain.TradingMode            `json:"mode"`
	Synthetic          bool                          `json:"synthetic"`
	FillModel          domain.FillModelVersion       `json:"fill_model"`
	GuardResult        domain.CredentialGuardResult  `json:"credential_guard"`
	CombinedLedgerHash string                        `json:"combined_ledger_hash"`
	Accounts           []AccountSummary              `json:"accounts"`
	Orders             []domain.SimOrder             `json:"orders"`
	Fills              []domain.SimFill              `json:"fills"`
	Steps              []StepResult                  `json:"steps"`
	Metrics            observability.MetricsSnapshot `json:"metrics"`
}

// ParseScenario decodes a JSON scenario fixture.
func ParseScenario(data []byte) (Scenario, error) {
	var sc Scenario
	if err := json.Unmarshal(data, &sc); err != nil {
		return Scenario{}, domain.NewError(domain.ErrCodeInvalidInput, "failed to parse scenario JSON: "+err.Error(), nil)
	}
	if sc.Mode == "" {
		sc.Mode = domain.ModeFixture
	}
	if sc.MaxStaleMs <= 0 {
		sc.MaxStaleMs = 5000
	}
	if sc.FillModel.Version == "" {
		sc.FillModel = domain.DefaultFillModel()
	}
	if sc.ChargeSchedule.Version == "" {
		sc.ChargeSchedule = charges.DefaultSchedule()
	}
	if sc.SessionConfig.Version == "" {
		sc.SessionConfig = session.DefaultConfig()
	}
	return sc, nil
}

// Run executes a Scenario against a fresh Engine and returns deterministic results plus the Engine instance.
func Run(sc Scenario, st store.Store, env map[string]string) (ReplayResult, *engine.Engine, error) {
	cfg := engine.Config{
		Mode:             sc.Mode,
		FillModel:        sc.FillModel,
		ChargeSchedule:   sc.ChargeSchedule,
		SessionConfig:    sc.SessionConfig,
		MaxStaleDuration: time.Duration(sc.MaxStaleMs) * time.Millisecond,
		Env:              env,
	}
	eng, err := engine.New(cfg, st, observability.NewLogger(nil, 500))
	if err != nil {
		return ReplayResult{}, nil, err
	}
	for _, inst := range sc.Instruments {
		if err := eng.RegisterInstrument(inst); err != nil {
			return ReplayResult{}, nil, err
		}
	}

	var startTS time.Time
	if len(sc.Events) > 0 {
		startTS = sc.Events[0].ClockUTC.UTC().Add(-time.Minute)
	} else {
		startTS = time.Date(2026, 11, 27, 3, 44, 0, 0, time.UTC)
	}
	for _, a := range sc.Accounts {
		if _, err := eng.CreateAccount(a.ID, a.Name, a.InitialCashPaise, startTS); err != nil {
			return ReplayResult{}, nil, err
		}
	}

	clientToOrderID := make(map[string]string)
	steps := make([]StepResult, 0, len(sc.Events))

	for _, ev := range sc.Events {
		sr := StepResult{
			Step:        ev.Step,
			Kind:        ev.Kind,
			Description: ev.Description,
			ClockUTC:    ev.ClockUTC.UTC(),
		}
		switch ev.Kind {
		case "QUOTE":
			if ev.Quote == nil {
				return ReplayResult{}, nil, domain.NewError(domain.ErrCodeInvalidInput, fmt.Sprintf("step %d QUOTE missing quote payload", ev.Step), nil)
			}
			fills, qerr := eng.OnQuote(*ev.Quote, ev.ClockUTC)
			if qerr != nil {
				if de, ok := qerr.(*domain.DomainError); ok {
					sr.ErrorCode = de.Code
					sr.ErrorMsg = de.Message
				} else {
					sr.ErrorMsg = qerr.Error()
				}
			}
			sr.FillCount = len(fills)
		case "ORDER":
			if ev.Order == nil {
				return ReplayResult{}, nil, domain.NewError(domain.ErrCodeInvalidInput, fmt.Sprintf("step %d ORDER missing order payload", ev.Step), nil)
			}
			req := *ev.Order
			if req.SubmittedAtUTC.IsZero() {
				req.SubmittedAtUTC = ev.ClockUTC
			}
			ord, oerr := eng.SubmitOrder(req)
			sr.OrderID = ord.ID
			sr.OrderStatus = string(ord.Status)
			if ord.ID != "" {
				clientToOrderID[req.AccountID+"|"+req.ClientOrderID] = ord.ID
			}
			if oerr != nil {
				if de, ok := oerr.(*domain.DomainError); ok {
					sr.ErrorCode = de.Code
					sr.ErrorMsg = de.Message
				} else {
					sr.ErrorMsg = oerr.Error()
				}
			}
		case "CANCEL":
			key := ev.AccountID + "|" + ev.CancelOrder
			ordID := clientToOrderID[key]
			if ordID == "" {
				ordID = ev.CancelOrder
			}
			ord, cerr := eng.CancelOrder(ordID, ev.ClockUTC)
			sr.OrderID = ord.ID
			sr.OrderStatus = string(ord.Status)
			if cerr != nil {
				if de, ok := cerr.(*domain.DomainError); ok {
					sr.ErrorCode = de.Code
					sr.ErrorMsg = de.Message
				} else {
					sr.ErrorMsg = cerr.Error()
				}
			}
		case "CHECK_STALE":
			sr.StalePaused = eng.CheckStaleness(ev.ClockUTC)
		default:
			return ReplayResult{}, nil, domain.NewError(domain.ErrCodeInvalidInput, fmt.Sprintf("unknown scenario event kind %q", ev.Kind), nil)
		}
		steps = append(steps, sr)
	}

	summaries := make([]AccountSummary, 0, len(sc.Accounts))
	for _, a := range sc.Accounts {
		if err := eng.Ledger().VerifyChain(a.ID); err != nil {
			return ReplayResult{}, nil, err
		}
		acct, pos, err := eng.SnapshotAccount(a.ID)
		if err != nil {
			return ReplayResult{}, nil, err
		}
		entries, err := eng.Ledger().Entries(a.ID)
		if err != nil {
			return ReplayResult{}, nil, err
		}
		tb, err := eng.Ledger().TrialBalance(a.ID)
		if err != nil {
			return ReplayResult{}, nil, err
		}
		var tbSum domain.Paise
		for _, v := range tb {
			tbSum += v
		}
		summaries = append(summaries, AccountSummary{
			Account:    acct,
			Positions:  pos,
			EntryCount: len(entries),
			TrialSum:   tbSum,
		})
	}

	metricsSnap := eng.Metrics().Snapshot()
	// Zero out wall-clock timing fields in deterministic digest section (recorded separately in ValidationReport).
	metricsSnap.MatchTotalNs = 0
	metricsSnap.MatchMaxNs = 0

	res := ReplayResult{
		SchemaVersion:      domain.SchemaReplayReport,
		ScenarioName:       sc.Name,
		Mode:               sc.Mode,
		Synthetic:          sc.Mode == domain.ModeFixture,
		FillModel:          sc.FillModel,
		GuardResult:        eng.GuardResult(),
		CombinedLedgerHash: eng.Ledger().CombinedLedgerHash(),
		Accounts:           summaries,
		Orders:             eng.ListOrders(""),
		Fills:              eng.ListFills(""),
		Steps:              steps,
		Metrics:            metricsSnap,
	}
	return res, eng, nil
}

// ScenarioCheck records a single acceptance-criterion assertion in the validation report.
type ScenarioCheck struct {
	Name    string `json:"name"`
	Passed  bool   `json:"passed"`
	Details string `json:"details"`
}

// BenchmarkEvidence records reproducible performance and exact-arithmetic evidence.
type BenchmarkEvidence struct {
	Workload          string  `json:"workload"`
	Seed              int64   `json:"seed"`
	OrdersProcessed   int     `json:"orders_processed"`
	QuotesProcessed   int     `json:"quotes_processed"`
	FillsGenerated    int     `json:"fills_generated"`
	ElapsedMs         float64 `json:"elapsed_ms"`
	ThroughputOpsSec  float64 `json:"throughput_ops_per_sec"`
	ReconciliationGap int64   `json:"reconciliation_gap_paise"`
}

// StrategyComparisonResult compares two fill models (e.g. 0 bps vs 5 bps slippage) on identical quotes.
type StrategyComparisonResult struct {
	BaselineVersion   string       `json:"baseline_version"`
	SlippageVersion   string       `json:"slippage_version"`
	BaselineCashPaise domain.Paise `json:"baseline_cash_paise"`
	SlippageCashPaise domain.Paise `json:"slippage_cash_paise"`
	SlippageDragPaise domain.Paise `json:"slippage_drag_paise"`
}

// ValidationReport is the machine-readable output written by `make report`.
type ValidationReport struct {
	SchemaVersion      string                   `json:"schema_version"`
	BrokerChecks       string                   `json:"broker_checks"`
	Environment        map[string]string        `json:"environment"`
	Assumptions        []string                 `json:"assumptions"`
	RequiredScenarios  []ScenarioCheck          `json:"required_scenarios"`
	Replay             ReplayResult             `json:"replay"`
	StrategyComparison StrategyComparisonResult `json:"strategy_comparison"`
	Benchmark          BenchmarkEvidence        `json:"benchmark"`
	AllPassed          bool                     `json:"all_passed"`
}

// GenerateValidationReport runs the embedded scenario twice, verifies all 5 required acceptance scenarios,
// runs a multi-model slippage comparison, and captures a reproducible benchmark.
func GenerateValidationReport(sc Scenario) (ValidationReport, error) {
	cleanEnv := map[string]string{"TRADING_MODE": "fixture"}
	run1, _, err := Run(sc, store.NewMemoryStore(), cleanEnv)
	if err != nil {
		return ValidationReport{}, err
	}
	run2, _, err := Run(sc, store.NewMemoryStore(), cleanEnv)
	if err != nil {
		return ValidationReport{}, err
	}

	// Verify 1: No live broker execution credentials loaded (+ prove forbidden env fails closed)
	_, forbiddenErr := domain.CheckNoLiveCredentials(map[string]string{"KITE_ACCESS_TOKEN": "synthetic_test_only"}, domain.ModeFixture)
	check1Passed := run1.GuardResult.Passed && run1.GuardResult.LiveExecutionIsolated && domain.IsCode(forbiddenErr, domain.ErrCodeForbiddenLiveCredential)

	// Verify 2: Insufficient buying power rejected
	insuffRejected := false
	for _, o := range run1.Orders {
		if o.Status == domain.OrderStatusRejected && o.RejectCode == domain.ErrCodeInsufficientBuyingPower {
			insuffRejected = true
			break
		}
	}

	// Verify 3: Partial fills conserve quantity
	partialFound := false
	qtyConserved := true
	fillsByOrder := make(map[string]int64)
	for _, f := range run1.Fills {
		fillsByOrder[f.OrderID] += f.Quantity
		if f.Partial {
			partialFound = true
		}
	}
	for _, o := range run1.Orders {
		if o.Status == domain.OrderStatusRejected {
			continue
		}
		if fillsByOrder[o.ID] != o.FilledQty {
			qtyConserved = false
		}
		if o.Status == domain.OrderStatusFilled && o.FilledQty != o.Quantity {
			qtyConserved = false
		}
		if (o.Status == domain.OrderStatusAccepted || o.Status == domain.OrderStatusPartiallyFilled) && (o.FilledQty+o.RemainingQty != o.Quantity) {
			qtyConserved = false
		}
	}
	check3Passed := partialFound && qtyConserved

	// Verify 4: Stale feed pauses matching
	check4Passed := run1.Metrics.StalePausesTotal > 0

	// Verify 5: Deterministic replay matches ledger hash
	check5Passed := run1.CombinedLedgerHash != "" && run1.CombinedLedgerHash == run2.CombinedLedgerHash

	checks := []ScenarioCheck{
		{
			Name:    "no_live_broker_execution_credentials_loaded",
			Passed:  check1Passed,
			Details: fmt.Sprintf("checked %d forbidden env vars; live_execution_isolated=%v; injected credential rejected=%v", run1.GuardResult.CheckedVariablesCount, run1.GuardResult.LiveExecutionIsolated, domain.IsCode(forbiddenErr, domain.ErrCodeForbiddenLiveCredential)),
		},
		{
			Name:    "insufficient_buying_power_rejected",
			Passed:  insuffRejected,
			Details: fmt.Sprintf("orders rejected with INSUFFICIENT_BUYING_POWER=%d", run1.Metrics.ErrorsByCode[string(domain.ErrCodeInsufficientBuyingPower)]),
		},
		{
			Name:    "partial_fills_conserve_quantity",
			Passed:  check3Passed,
			Details: fmt.Sprintf("partial_fills=%d total_fills=%d quantity_conservation=%v", run1.Metrics.PartialFillsTotal, run1.Metrics.FillsTotal, qtyConserved),
		},
		{
			Name:    "stale_feed_pauses_matching",
			Passed:  check4Passed,
			Details: fmt.Sprintf("stale_pauses_total=%d", run1.Metrics.StalePausesTotal),
		},
		{
			Name:    "deterministic_replay_matches_ledger_hash",
			Passed:  check5Passed,
			Details: fmt.Sprintf("run1=%s run2=%s", run1.CombinedLedgerHash[:16], run2.CombinedLedgerHash[:16]),
		},
	}

	// Stretch goal: compare baseline 0 bps fill model vs 5 bps slippage model on identical scenario
	slipScenario := sc
	slipScenario.FillModel.Version = "fill-model/v1.0-slip5bps"
	slipScenario.FillModel.SlippageBps = 5
	slipRun, _, err := Run(slipScenario, store.NewMemoryStore(), cleanEnv)
	if err != nil {
		return ValidationReport{}, err
	}
	var baseCash, slipCash domain.Paise
	if len(run1.Accounts) > 0 && len(slipRun.Accounts) > 0 {
		baseCash = run1.Accounts[0].Account.CashPaise
		slipCash = slipRun.Accounts[0].Account.CashPaise
	}
	comparison := StrategyComparisonResult{
		BaselineVersion:   run1.FillModel.Version,
		SlippageVersion:   slipRun.FillModel.Version,
		BaselineCashPaise: baseCash,
		SlippageCashPaise: slipCash,
		SlippageDragPaise: baseCash - slipCash,
	}

	// Reproducible synthetic benchmark: 200 orders + 200 quotes in continuous IST session
	bench := runBenchmark(sc.Seed)

	allPassed := bench.ReconciliationGap == 0
	for _, c := range checks {
		if !c.Passed {
			allPassed = false
		}
	}

	return ValidationReport{
		SchemaVersion: domain.SchemaValidationReport,
		BrokerChecks:  "unverified (offline synthetic fixtures only; no live broker APIs invoked)",
		Environment: map[string]string{
			"os":   runtime.GOOS,
			"arch": runtime.GOARCH,
			"go":   runtime.Version(),
		},
		Assumptions: []string{
			"Offline synthetic Indian equity and F&O fixtures only; zero live broker execution credentials.",
			"Monetary accounting uses exact integer INR paise (1 INR = 100 paise); unknown mark prices remain null.",
			"Session rules evaluated in Asia/Kolkata (IST, UTC+05:30); timestamps persisted in UTC.",
			"Indian charges (brokerage, STT, exchange txn, SEBI, stamp duty, GST) use illustrative effective-dated fixture schedule in-charges/2026-11-v1.",
			"Matching latency, top-of-book participation cap, and stale-data pause threshold are explicit in FillModelVersion.",
		},
		RequiredScenarios:  checks,
		Replay:             run1,
		StrategyComparison: comparison,
		Benchmark:          bench,
		AllPassed:          allPassed,
	}, nil
}

func runBenchmark(seed int64) BenchmarkEvidence {
	cfg := engine.DefaultConfig()
	cfg.Env = map[string]string{"TRADING_MODE": "fixture"}
	cfg.FillModel.LatencyMs = 10
	cfg.FillModel.MaxParticipationPct = 100
	eng, _ := engine.New(cfg, store.NewMemoryStore(), nil)
	_ = eng.RegisterInstrument(domain.Instrument{
		SchemaVersion: domain.SchemaInstrument,
		ID:            "NSE:CASH:BENCH_EQ",
		Exchange:      "NSE",
		Segment:       "CASH",
		Symbol:        "BENCH_EQ",
		TickSizePaise: 5,
		LotSize:       1,
		EffectiveDate: "2026-11-27",
		Source:        "synthetic_bench",
	})
	baseTime := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC) // 09:30 IST
	_, _ = eng.CreateAccount("BENCH-ACCT", "Benchmark Paper Account", 100_000_000, baseTime.Add(-time.Minute))

	const numCycles = 200
	start := time.Now()
	for i := 0; i < numCycles; i++ {
		tOrder := baseTime.Add(time.Duration(i*100) * time.Millisecond)
		tQuote := tOrder.Add(20 * time.Millisecond)
		price := domain.Paise(100_000 + int64((i%10)*5))
		side := domain.SideBuy
		if i%2 == 1 {
			side = domain.SideSell
		}
		_, _ = eng.SubmitOrder(domain.OrderRequest{
			ClientOrderID:   fmt.Sprintf("B-%04d", i),
			AccountID:       "BENCH-ACCT",
			InstrumentID:    "NSE:CASH:BENCH_EQ",
			Side:            side,
			OrderType:       domain.OrderTypeLimit,
			Product:         domain.ProductCNC,
			Quantity:        10,
			LimitPricePaise: domain.PtrPaise(price),
			SubmittedAtUTC:  tOrder,
		})
		_, _ = eng.OnQuote(domain.Quote{
			SchemaVersion: domain.SchemaQuote,
			ID:            fmt.Sprintf("BQ-%04d", i),
			Mode:          domain.ModeFixture,
			Source:        "synthetic_bench",
			InstrumentID:  "NSE:CASH:BENCH_EQ",
			EffectiveDate: "2026-11-27",
			ObservedAtUTC: tQuote,
			IngestedAtUTC: tQuote,
			BidPaise:      domain.PtrPaise(price),
			AskPaise:      domain.PtrPaise(price),
			LastPaise:     domain.PtrPaise(price),
			BidSize:       domain.PtrInt64(100),
			AskSize:       domain.PtrInt64(100),
		}, tQuote)
	}
	elapsed := time.Since(start)
	tb, _ := eng.Ledger().TrialBalance("BENCH-ACCT")
	var gap domain.Paise
	for _, v := range tb {
		gap += v
	}
	ops := float64(numCycles*2) / elapsed.Seconds()
	return BenchmarkEvidence{
		Workload:          "200 alternating buy/sell limit orders + 200 continuous-session quotes (double-entry SHA-256 ledger)",
		Seed:              seed,
		OrdersProcessed:   numCycles,
		QuotesProcessed:   numCycles,
		FillsGenerated:    len(eng.ListFills("BENCH-ACCT")),
		ElapsedMs:         float64(elapsed.Microseconds()) / 1000.0,
		ThroughputOpsSec:  float64(int64(ops*100)) / 100.0,
		ReconciliationGap: gap,
	}
}

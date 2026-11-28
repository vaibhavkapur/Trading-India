package scenarios_test

import (
	"testing"
	"time"

	"trading-india/paper-trading-platform/fixtures"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/engine"
	"trading-india/paper-trading-platform/internal/replay"
	"trading-india/paper-trading-platform/internal/store"
)

func setupTestEngine(t *testing.T, slippageBps int64) (*engine.Engine, time.Time) {
	t.Helper()
	cfg := engine.DefaultConfig()
	cfg.Env = map[string]string{"TRADING_MODE": "fixture"}
	cfg.FillModel.LatencyMs = 50
	cfg.FillModel.MaxParticipationPct = 50
	cfg.FillModel.SlippageBps = slippageBps
	cfg.MaxStaleDuration = 5 * time.Second

	eng, err := engine.New(cfg, store.NewMemoryStore(), nil)
	if err != nil {
		t.Fatalf("engine.New failed: %v", err)
	}
	if err := eng.RegisterInstrument(domain.Instrument{
		SchemaVersion: domain.SchemaInstrument,
		ID:            "NSE:CASH:SYNTH_ALPHA",
		Exchange:      "NSE",
		Segment:       "CASH",
		Symbol:        "SYNTH_ALPHA",
		TickSizePaise: 5,
		LotSize:       1,
		EffectiveDate: "2026-11-27",
		Source:        "test",
	}); err != nil {
		t.Fatalf("RegisterInstrument failed: %v", err)
	}
	if err := eng.RegisterInstrument(domain.Instrument{
		SchemaVersion: domain.SchemaInstrument,
		ID:            "NSE:FO:SYNTH_IDX_FUT",
		Exchange:      "NSE",
		Segment:       "FO",
		Symbol:        "SYNTH_IDX_FUT",
		TickSizePaise: 5,
		LotSize:       75,
		EffectiveDate: "2026-11-27",
		Source:        "test",
	}); err != nil {
		t.Fatalf("RegisterInstrument FO failed: %v", err)
	}

	// 09:30:00 IST on Friday 2026-11-27 = 04:00:00 UTC
	t0 := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
	if _, err := eng.CreateAccount("P1", "Primary Paper", 10_000_000, t0.Add(-time.Minute)); err != nil {
		t.Fatalf("CreateAccount failed: %v", err)
	}
	return eng, t0
}

// Required Scenario 1: No live broker execution credentials loaded.
func TestScenario_NoLiveBrokerExecutionCredentialsLoaded(t *testing.T) {
	cfg := engine.DefaultConfig()
	cfg.Env = map[string]string{
		"TRADING_MODE":      "fixture",
		"KITE_ACCESS_TOKEN": "synthetic-forbidden-token",
	}
	if _, err := engine.New(cfg, store.NewMemoryStore(), nil); !domain.IsCode(err, domain.ErrCodeForbiddenLiveCredential) {
		t.Fatalf("expected engine.New to fail closed with FORBIDDEN_LIVE_CREDENTIAL, got %v", err)
	}

	eng, _ := setupTestEngine(t, 0)
	guard := eng.GuardResult()
	if !guard.Passed || !guard.LiveExecutionIsolated || len(guard.DetectedViolations) != 0 {
		t.Fatalf("expected clean engine guard to pass, got %+v", guard)
	}
}

// Required Scenario 2: Insufficient buying power rejected.
func TestScenario_InsufficientBuyingPowerRejected(t *testing.T) {
	eng, t0 := setupTestEngine(t, 0)
	// Account has ₹1,00,000 (10,000,000 paise); attempt to buy 100 @ ₹2,000 = ₹2,00,000
	ord, err := eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID:   "TOO-BIG-1",
		AccountID:       "P1",
		InstrumentID:    "NSE:CASH:SYNTH_ALPHA",
		Side:            domain.SideBuy,
		OrderType:       domain.OrderTypeLimit,
		Product:         domain.ProductCNC,
		Quantity:        100,
		LimitPricePaise: domain.PtrPaise(200_000),
		SubmittedAtUTC:  t0,
	})
	if !domain.IsCode(err, domain.ErrCodeInsufficientBuyingPower) {
		t.Fatalf("expected INSUFFICIENT_BUYING_POWER, got %v", err)
	}
	if ord.Status != domain.OrderStatusRejected || ord.RejectCode != domain.ErrCodeInsufficientBuyingPower {
		t.Fatalf("expected rejected order record, got %+v", ord)
	}
	acct, _, _ := eng.SnapshotAccount("P1")
	if acct.CashPaise != 10_000_000 || acct.ReservedCashPaise != 0 {
		t.Fatalf("rejected order must not mutate cash: %+v", acct)
	}
}

// Required Scenario 3: Partial fills conserve quantity.
func TestScenario_PartialFillsConserveQuantity(t *testing.T) {
	eng, t0 := setupTestEngine(t, 0)

	ord, err := eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID:   "PARTIAL-1",
		AccountID:       "P1",
		InstrumentID:    "NSE:CASH:SYNTH_ALPHA",
		Side:            domain.SideBuy,
		OrderType:       domain.OrderTypeLimit,
		Product:         domain.ProductCNC,
		Quantity:        100,
		LimitPricePaise: domain.PtrPaise(50_000),
		SubmittedAtUTC:  t0,
	})
	if err != nil {
		t.Fatalf("SubmitOrder failed: %v", err)
	}

	// Tick within 50ms latency -> 0 fills
	fills0, err := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q0", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: t0.Add(20 * time.Millisecond), IngestedAtUTC: t0.Add(20 * time.Millisecond),
		BidPaise: domain.PtrPaise(49_950), AskPaise: domain.PtrPaise(50_000), LastPaise: domain.PtrPaise(50_000),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(60),
	}, t0.Add(20*time.Millisecond))
	if err != nil || len(fills0) != 0 {
		t.Fatalf("expected 0 fills during latency window, got %d err=%v", len(fills0), err)
	}

	// Tick 1 after latency: AskSize=60, 50% participation -> fills 30
	fills1, err := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q1", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: t0.Add(100 * time.Millisecond), IngestedAtUTC: t0.Add(100 * time.Millisecond),
		BidPaise: domain.PtrPaise(49_950), AskPaise: domain.PtrPaise(50_000), LastPaise: domain.PtrPaise(50_000),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(60),
	}, t0.Add(100*time.Millisecond))
	if err != nil || len(fills1) != 1 || fills1[0].Quantity != 30 || !fills1[0].Partial {
		t.Fatalf("expected partial fill of 30, got %+v err=%v", fills1, err)
	}
	o1, _ := eng.GetOrder(ord.ID)
	if o1.Status != domain.OrderStatusPartiallyFilled || o1.FilledQty != 30 || o1.RemainingQty != 70 {
		t.Fatalf("quantity conservation failed after partial fill 1: %+v", o1)
	}

	// Tick 2: AskSize=80 -> fills 40 (total 70, remaining 30)
	fills2, _ := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q2", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: t0.Add(200 * time.Millisecond), IngestedAtUTC: t0.Add(200 * time.Millisecond),
		BidPaise: domain.PtrPaise(49_950), AskPaise: domain.PtrPaise(49_950), LastPaise: domain.PtrPaise(49_950),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(80),
	}, t0.Add(200*time.Millisecond))
	if len(fills2) != 1 || fills2[0].Quantity != 40 || !fills2[0].Partial {
		t.Fatalf("expected partial fill of 40, got %+v", fills2)
	}

	// Tick 3: AskSize=200 -> fills remaining 30 (total 100, remaining 0, FILLED)
	fills3, _ := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q3", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: t0.Add(300 * time.Millisecond), IngestedAtUTC: t0.Add(300 * time.Millisecond),
		BidPaise: domain.PtrPaise(49_950), AskPaise: domain.PtrPaise(50_000), LastPaise: domain.PtrPaise(50_000),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(200),
	}, t0.Add(300*time.Millisecond))
	if len(fills3) != 1 || fills3[0].Quantity != 30 || fills3[0].Partial {
		t.Fatalf("expected final fill of 30, got %+v", fills3)
	}

	oFinal, _ := eng.GetOrder(ord.ID)
	var sumFills int64
	for _, f := range eng.ListFills("P1") {
		sumFills += f.Quantity
	}
	if oFinal.Status != domain.OrderStatusFilled || oFinal.FilledQty != 100 || oFinal.RemainingQty != 0 || sumFills != 100 {
		t.Fatalf("final quantity conservation failed: order=%+v sumFills=%d", oFinal, sumFills)
	}
	if err := eng.Ledger().VerifyChain("P1"); err != nil {
		t.Fatalf("ledger verify failed: %v", err)
	}
}

// Required Scenario 4: Stale feed pauses matching.
func TestScenario_StaleFeedPausesMatching(t *testing.T) {
	eng, t0 := setupTestEngine(t, 0)

	ord, err := eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID:   "STALE-TEST-1",
		AccountID:       "P1",
		InstrumentID:    "NSE:CASH:SYNTH_ALPHA",
		Side:            domain.SideBuy,
		OrderType:       domain.OrderTypeLimit,
		Product:         domain.ProductCNC,
		Quantity:        10,
		LimitPricePaise: domain.PtrPaise(50_000),
		SubmittedAtUTC:  t0,
	})
	if err != nil {
		t.Fatalf("SubmitOrder failed: %v", err)
	}

	// Marketable quote observed 8 seconds earlier (> 5s stale threshold) -> MUST pause matching
	staleClock := t0.Add(10 * time.Second)
	fills, err := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q-STALE", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: staleClock.Add(-8 * time.Second),
		IngestedAtUTC: staleClock,
		BidPaise:      domain.PtrPaise(49_000), AskPaise: domain.PtrPaise(49_050), LastPaise: domain.PtrPaise(49_000),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(100),
	}, staleClock)
	if err != nil {
		t.Fatalf("OnQuote returned unexpected error: %v", err)
	}
	if len(fills) != 0 || !eng.IsStale("NSE:CASH:SYNTH_ALPHA") {
		t.Fatalf("expected matching paused on stale quote: fills=%d stale=%v", len(fills), eng.IsStale("NSE:CASH:SYNTH_ALPHA"))
	}
	oAfterStale, _ := eng.GetOrder(ord.ID)
	if oAfterStale.Status != domain.OrderStatusAccepted || oAfterStale.FilledQty != 0 {
		t.Fatalf("order should remain resting during stale pause: %+v", oAfterStale)
	}

	// Fresh quote resumes matching immediately
	freshClock := staleClock.Add(time.Second)
	fillsFresh, err := eng.OnQuote(domain.Quote{
		SchemaVersion: domain.SchemaQuote, ID: "Q-FRESH", Mode: domain.ModeFixture, Source: "sim",
		InstrumentID: "NSE:CASH:SYNTH_ALPHA", EffectiveDate: "2026-11-27",
		ObservedAtUTC: freshClock.Add(-100 * time.Millisecond),
		IngestedAtUTC: freshClock,
		BidPaise:      domain.PtrPaise(49_500), AskPaise: domain.PtrPaise(49_550), LastPaise: domain.PtrPaise(49_500),
		BidSize: domain.PtrInt64(100), AskSize: domain.PtrInt64(100),
	}, freshClock)
	if err != nil || len(fillsFresh) != 1 || eng.IsStale("NSE:CASH:SYNTH_ALPHA") {
		t.Fatalf("expected matching to resume on fresh quote: fills=%d stale=%v err=%v", len(fillsFresh), eng.IsStale("NSE:CASH:SYNTH_ALPHA"), err)
	}
}

// Required Scenario 5: Deterministic replay matches ledger hash.
func TestScenario_DeterministicReplayMatchesLedgerHash(t *testing.T) {
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		t.Fatalf("ParseScenario failed: %v", err)
	}
	cleanEnv := map[string]string{"TRADING_MODE": "fixture"}
	r1, _, err := replay.Run(sc, store.NewMemoryStore(), cleanEnv)
	if err != nil {
		t.Fatalf("Run 1 failed: %v", err)
	}
	r2, _, err := replay.Run(sc, store.NewMemoryStore(), cleanEnv)
	if err != nil {
		t.Fatalf("Run 2 failed: %v", err)
	}
	if r1.CombinedLedgerHash == "" || r1.CombinedLedgerHash != r2.CombinedLedgerHash {
		t.Fatalf("deterministic replay hash mismatch: %s vs %s", r1.CombinedLedgerHash, r2.CombinedLedgerHash)
	}
}

func TestScenario_LotSizeTickSizeCancelAndSlippageComparison(t *testing.T) {
	eng, t0 := setupTestEngine(t, 0)

	// Invalid lot size on F&O contract (lot=75)
	_, err := eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID: "LOT-BAD", AccountID: "P1", InstrumentID: "NSE:FO:SYNTH_IDX_FUT",
		Side: domain.SideBuy, OrderType: domain.OrderTypeLimit, Product: domain.ProductMIS,
		Quantity: 10, LimitPricePaise: domain.PtrPaise(100_000), SubmittedAtUTC: t0,
	})
	if !domain.IsCode(err, domain.ErrCodeInvalidLotSize) {
		t.Fatalf("expected INVALID_LOT_SIZE, got %v", err)
	}

	// Invalid tick size (tick=5 paise, price=50003)
	_, err = eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID: "TICK-BAD", AccountID: "P1", InstrumentID: "NSE:CASH:SYNTH_ALPHA",
		Side: domain.SideBuy, OrderType: domain.OrderTypeLimit, Product: domain.ProductCNC,
		Quantity: 10, LimitPricePaise: domain.PtrPaise(50_003), SubmittedAtUTC: t0,
	})
	if !domain.IsCode(err, domain.ErrCodeInvalidTickSize) {
		t.Fatalf("expected INVALID_TICK_SIZE, got %v", err)
	}

	// Valid resting order -> cancel releases full reserved cash
	ord, err := eng.SubmitOrder(domain.OrderRequest{
		ClientOrderID: "CANCEL-ME", AccountID: "P1", InstrumentID: "NSE:CASH:SYNTH_ALPHA",
		Side: domain.SideBuy, OrderType: domain.OrderTypeLimit, Product: domain.ProductCNC,
		Quantity: 10, LimitPricePaise: domain.PtrPaise(50_000), SubmittedAtUTC: t0,
	})
	if err != nil {
		t.Fatalf("SubmitOrder failed: %v", err)
	}
	acctBefore, _, _ := eng.SnapshotAccount("P1")
	if acctBefore.ReservedCashPaise == 0 {
		t.Fatalf("expected cash to be reserved")
	}
	cancelled, err := eng.CancelOrder(ord.ID, t0.Add(time.Second))
	if err != nil || cancelled.Status != domain.OrderStatusCancelled {
		t.Fatalf("CancelOrder failed: ord=%+v err=%v", cancelled, err)
	}
	acctAfter, _, _ := eng.SnapshotAccount("P1")
	if acctAfter.CashPaise != 10_000_000 || acctAfter.ReservedCashPaise != 0 {
		t.Fatalf("cancel must restore cash to 10,000,000, got %+v", acctAfter)
	}
	// Double cancel rejected
	if _, err := eng.CancelOrder(ord.ID, t0.Add(2*time.Second)); !domain.IsCode(err, domain.ErrCodeInvalidOrderState) {
		t.Fatalf("expected INVALID_ORDER_STATE on duplicate cancel, got %v", err)
	}
}

func TestScenario_ValidationReportAllPassed(t *testing.T) {
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		t.Fatalf("ParseScenario failed: %v", err)
	}
	rep, err := replay.GenerateValidationReport(sc)
	if err != nil {
		t.Fatalf("GenerateValidationReport failed: %v", err)
	}
	if !rep.AllPassed {
		t.Fatalf("expected AllPassed=true, got checks=%+v", rep.RequiredScenarios)
	}
	if rep.StrategyComparison.SlippageDragPaise <= 0 {
		t.Fatalf("expected positive slippage drag in strategy comparison, got %+v", rep.StrategyComparison)
	}
	if rep.Benchmark.ReconciliationGap != 0 || rep.Benchmark.FillsGenerated != 200 {
		t.Fatalf("unexpected benchmark evidence: %+v", rep.Benchmark)
	}
}

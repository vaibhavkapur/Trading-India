package scenarios_test

import (
	"bytes"
	"context"
	"testing"

	"trading-india/trade-settlement-reconciliation/internal/adapters"
	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/reconcile"
	"trading-india/trade-settlement-reconciliation/internal/review"
	"trading-india/trade-settlement-reconciliation/internal/service"
	"trading-india/trade-settlement-reconciliation/internal/store"
)

func setupScenarioService(t *testing.T) (*service.Service, *store.FileStore, *calendar.SettlementCalendar) {
	t.Helper()
	cal, err := calendar.LoadFromFile("../../fixtures/calendars/nse_bse_2026_v1.json")
	if err != nil {
		t.Fatalf("load calendar: %v", err)
	}
	st, err := store.NewFileStore(t.TempDir())
	if err != nil {
		t.Fatalf("new file store: %v", err)
	}
	svc, err := service.New(service.Options{
		Mode:                 domain.ModeFixture,
		Calendar:             cal,
		Store:                st,
		FeeRoundingTolerance: decimal.MustParse("0.0500"),
		PriceTolerance:       decimal.Zero(),
		StrictRedaction:      true,
		Logger:               obs.NewLogger(&bytes.Buffer{}),
	})
	if err != nil {
		t.Fatalf("new service: %v", err)
	}
	return svc, st, cal
}

func ingestAllSyntheticFixtures(t *testing.T, svc *service.Service) {
	t.Helper()
	ctx := context.Background()
	if _, err := svc.IngestTradesFile(ctx, "scn", "../../fixtures/statements/zerodha_trades_2026-11.csv"); err != nil {
		t.Fatalf("ingest trades: %v", err)
	}
	if _, err := svc.IngestContractNoteFile(ctx, "scn", "../../fixtures/statements/zerodha_contract_note_2026-11-23.txt", "pdf_text"); err != nil {
		t.Fatalf("ingest pdf cn: %v", err)
	}
	if _, err := svc.IngestContractNoteFile(ctx, "scn", "../../fixtures/statements/zerodha_contract_note_2026-11-20_26.csv", "csv"); err != nil {
		t.Fatalf("ingest csv cn: %v", err)
	}
	if _, err := svc.IngestCashLedgerFile(ctx, "scn", "../../fixtures/statements/zerodha_cash_ledger_2026-11.csv"); err != nil {
		t.Fatalf("ingest cash ledger: %v", err)
	}
}

// Scenario 1: Duplicate statement import idempotent.
func TestScenario1_DuplicateStatementImportIdempotent(t *testing.T) {
	svc, st, _ := setupScenarioService(t)
	ctx := context.Background()

	res1, err := svc.IngestTradesFile(ctx, "s1-a", "../../fixtures/statements/zerodha_trades_2026-11.csv")
	if err != nil || res1.Duplicate || res1.RecordsPersisted != 9 {
		t.Fatalf("first import unexpected: %+v err=%v", res1, err)
	}

	res2, err := svc.IngestTradesFile(ctx, "s1-b", "../../fixtures/statements/zerodha_trades_2026-11.csv")
	if err != nil || !res2.Duplicate || res2.RecordsPersisted != 0 || res2.RecordsDuplicate != 9 {
		t.Fatalf("duplicate import must be idempotent: got %+v err=%v", res2, err)
	}
	if res2.Artifact.ContentSHA256 != res1.Artifact.ContentSHA256 {
		t.Fatal("duplicate import must preserve original content SHA-256")
	}

	trades, _ := st.ListTrades(ctx)
	if len(trades) != 9 {
		t.Fatalf("expected 9 trades after duplicate import, got %d", len(trades))
	}

	// Same idempotency guarantee for PDF-text contract note and cash ledger.
	cn1, err := svc.IngestContractNoteFile(ctx, "s1-c", "../../fixtures/statements/zerodha_contract_note_2026-11-23.txt", "pdf_text")
	if err != nil || cn1.Duplicate {
		t.Fatalf("cn1 unexpected: %+v err=%v", cn1, err)
	}
	cn2, err := svc.IngestContractNoteFile(ctx, "s1-d", "../../fixtures/statements/zerodha_contract_note_2026-11-23.txt", "pdf_text")
	if err != nil || !cn2.Duplicate || cn2.RecordsPersisted != 0 {
		t.Fatalf("cn2 duplicate import not idempotent: %+v err=%v", cn2, err)
	}
	if svc.Metrics().Snapshot().DuplicateImports != 2 {
		t.Fatalf("expected 2 idempotent duplicate import metrics, got %d", svc.Metrics().Snapshot().DuplicateImports)
	}
}

// Scenario 2: Partial match creates a visible break.
func TestScenario2_PartialMatchCreatesVisibleBreak(t *testing.T) {
	svc, _, _ := setupScenarioService(t)
	ingestAllSyntheticFixtures(t, svc)

	run, err := svc.RunReconciliation(context.Background(), "s2", "2026-11-26")
	if err != nil {
		t.Fatalf("run: %v", err)
	}

	if run.PartialMatches != 1 {
		t.Fatalf("expected 1 partial match (INFY), got %d", run.PartialMatches)
	}

	var partialBreak *domain.ReconciliationBreak
	for i := range run.Breaks {
		if run.Breaks[i].Category == domain.BreakPartialMatch {
			partialBreak = &run.Breaks[i]
			break
		}
	}
	if partialBreak == nil {
		t.Fatal("expected explicit PARTIAL_MATCH break for INFY")
	}
	if partialBreak.Symbol != "INFY" || *partialBreak.ExpectedQuantity != 100 || *partialBreak.ObservedQuantity != 60 {
		t.Fatalf("unexpected PARTIAL_MATCH details: %+v", partialBreak)
	}
	if partialBreak.Variance.String() != "-73600.0000" {
		t.Fatalf("expected gross variance -73600.0000 INR (40 * 1840), got %s", partialBreak.Variance.String())
	}
}

// Scenario 3: Settlement holiday moves due date using calendar, and pending vs settled balances are exact.
func TestScenario3_SettlementHolidayMovesDueDateAndPendingVsSettledBalances(t *testing.T) {
	svc, _, _ := setupScenarioService(t)
	ingestAllSyntheticFixtures(t, svc)

	run, err := svc.RunReconciliation(context.Background(), "s3", "2026-11-26")
	if err != nil {
		t.Fatalf("run: %v", err)
	}

	var relOb, itcOb, sbinOb *domain.SettlementObligation
	t2tCount := 0
	for i := range run.Obligations {
		ob := &run.Obligations[i]
		switch ob.Symbol {
		case "RELIANCE":
			relOb = ob
		case "ITC":
			itcOb = ob
		case "SBIN":
			sbinOb = ob
		case "TATAMOTORS":
			t2tCount++
		}
	}
	if relOb == nil || relOb.DueDate != "2026-11-25" || relOb.NominalDueDate != "2026-11-24" || len(relOb.HolidayShifts) != 1 {
		t.Fatalf("expected RELIANCE (2026-11-23) shifted over Nov 24 Guru Nanak Jayanti to 2026-11-25, got %+v", relOb)
	}
	if relOb.Status != domain.ObligationSettled {
		t.Fatalf("expected RELIANCE obligation SETTLED as of 2026-11-26, got %s", relOb.Status)
	}
	if itcOb == nil || itcOb.DueDate != "2026-11-30" || len(itcOb.HolidayShifts) != 3 || itcOb.Status != domain.ObligationPending {
		t.Fatalf("expected ITC (2026-11-26) shifted over Nov 27 clearing holiday + weekend to 2026-11-30 PENDING, got %+v", itcOb)
	}
	if sbinOb == nil || sbinOb.DueDate != "2026-11-23" || len(sbinOb.HolidayShifts) != 2 || sbinOb.Status != domain.ObligationSettled {
		t.Fatalf("expected SBIN (Fri 2026-11-20) shifted over weekend to Mon 2026-11-23 SETTLED, got %+v", sbinOb)
	}
	if t2tCount != 2 {
		t.Fatalf("expected 2 gross obligations for T2T TATAMOTORS (no intraday netting), got %d", t2tCount)
	}

	if len(run.Balances) != 1 {
		t.Fatalf("expected 1 broker balance summary, got %d", len(run.Balances))
	}
	bal := run.Balances[0]
	if bal.SettledCashBalance.String() != "243748.0900" {
		t.Fatalf("expected SettledCashBalance 243748.0900 INR, got %s", bal.SettledCashBalance.String())
	}
	if bal.PendingPayIn.String() != "71358.3600" {
		t.Fatalf("expected PendingPayIn 71358.3600 INR (ITC), got %s", bal.PendingPayIn.String())
	}
	if bal.NetProjectedBalance.String() != "172389.7300" {
		t.Fatalf("expected NetProjectedBalance 172389.7300 INR, got %s", bal.NetProjectedBalance.String())
	}
}

// Scenario 4: Fee rounding differences classified separately from material fee mismatches.
func TestScenario4_FeeRoundingDifferencesClassified(t *testing.T) {
	svc, _, _ := setupScenarioService(t)
	ingestAllSyntheticFixtures(t, svc)

	run, err := svc.RunReconciliation(context.Background(), "s4", "2026-11-26")
	if err != nil {
		t.Fatalf("run: %v", err)
	}

	var relRounding, hdfcMismatch *domain.ReconciliationBreak
	for i := range run.Breaks {
		b := &run.Breaks[i]
		if b.Symbol == "RELIANCE" && b.Category == domain.BreakFeeRoundingDiff {
			relRounding = b
		}
		if b.Symbol == "HDFCBANK" && b.Category == domain.BreakFeeMismatch {
			hdfcMismatch = b
		}
	}
	if relRounding == nil {
		t.Fatal("expected FEE_ROUNDING_DIFF break for RELIANCE (+0.0300 INR within 0.0500 tolerance)")
	}
	if relRounding.Severity != domain.SeverityLow || relRounding.Variance.String() != "0.0300" {
		t.Fatalf("unexpected RELIANCE rounding break: %+v", relRounding)
	}
	if hdfcMismatch == nil {
		t.Fatal("expected FEE_MISMATCH break for HDFCBANK (+12.5000 INR exceeding 0.0500 tolerance)")
	}
	if hdfcMismatch.Severity != domain.SeverityHigh || hdfcMismatch.Variance.String() != "12.5000" {
		t.Fatalf("unexpected HDFCBANK fee mismatch break: %+v", hdfcMismatch)
	}
}

// Scenario 5: No automatic balancing trade or historical overwrite.
func TestScenario5_NoAutomaticBalancingTradeOrHistoricalOverwrite(t *testing.T) {
	svc, st, cal := setupScenarioService(t)
	ingestAllSyntheticFixtures(t, svc)

	eng, err := reconcile.NewEngine(reconcile.Config{
		ExecutionMode:        domain.ModeFixture,
		AsOfDate:             "2026-11-26",
		Calendar:             cal,
		FeeRoundingTolerance: decimal.MustParse("0.0500"),
	})
	if err != nil {
		t.Fatalf("new engine: %v", err)
	}

	// 1. Auto-balancing trade request fails closed.
	if err := eng.RequestAutoBalancingTrade("BRK_ANY"); !domain.HasCode(err, domain.ErrUnsafeWriteBlocked) {
		t.Fatalf("expected UNSAFE_WRITE_BLOCKED for auto-balancing trade, got %v", err)
	}
	if err := svc.Guard().CheckWriteAction("book_balancing_trade"); !domain.HasCode(err, domain.ErrUnsafeWriteBlocked) {
		t.Fatalf("expected UNSAFE_WRITE_BLOCKED from adapter guard, got %v", err)
	}

	// 2. Direct overwrite of historical trade fails closed.
	trades, _ := st.ListTrades(context.Background())
	if err := st.OverwriteTrade(context.Background(), trades[0]); !domain.HasCode(err, domain.ErrImmutableRecord) {
		t.Fatalf("expected IMMUTABLE_RECORD on OverwriteTrade, got %v", err)
	}

	// 3. Re-ingesting a modified CSV with the same TradeID but different price/hash fails closed!
	modifiedCSV := []byte("trade_id,order_id,exchange_order_id,broker,account_ref,exchange,segment,symbol,isin,side,quantity,instrument_unit,currency,price,total_charges,trade_date\n" +
		"TRD-20261123-001,ORD-1001,EXORD-1001,ZERODHA,SYNTH_ACCT_01,NSE,EQ,RELIANCE,INE002A01018,BUY,50,SHARES,INR,2999.0000,193.0800,2026-11-23\n")
	if _, err := svc.IngestTradesBytes(context.Background(), "s5-overwrite", "tampered_trades.csv", modifiedCSV); !domain.HasCode(err, domain.ErrImmutableRecord) {
		t.Fatalf("expected IMMUTABLE_RECORD when trying to overwrite existing trade_id via new file, got %v", err)
	}

	// 4. Verify review evidence is append-only and closed break cannot be edited.
	run, _ := svc.RunReconciliation(context.Background(), "s5-run", "2026-11-26")
	brk := run.Breaks[0].BreakID
	if _, _, err := svc.AppendReviewEvidence(context.Background(), "s5-ev1", review.EvidenceInput{
		BreakID: brk, Reviewer: "auditor", Action: domain.ActionClose, Note: "Closed with immutable evidence",
	}); err != nil {
		t.Fatalf("close break: %v", err)
	}
	if _, _, err := svc.AppendReviewEvidence(context.Background(), "s5-ev2", review.EvidenceInput{
		BreakID: brk, Reviewer: "auditor", Action: domain.ActionComment, Note: "Trying to alter closed break",
	}); !domain.HasCode(err, domain.ErrImmutableRecord) {
		t.Fatalf("expected IMMUTABLE_RECORD when mutating closed break, got %v", err)
	}
}

// Scenario 6: Offline redacted personal statement validation (M5).
func TestScenario6_OfflineRedactedPersonalDataValidation(t *testing.T) {
	svc, _, _ := setupScenarioService(t)
	ctx := context.Background()

	// Unredacted statement with dummy PAN/email/phone MUST be rejected by strict ingestion.
	rawWithPII := []byte("trade_id,order_id,exchange_order_id,broker,account_ref,exchange,segment,symbol,isin,side,quantity,instrument_unit,currency,price,total_charges,trade_date\n" +
		"TRD-PII-001,ORD-P1,EX-P1,UPSTOX,ABCDE1234F,NSE,EQ,INFY,INE009A01021,BUY,10,SHARES,INR,1845.0000,45.5500,2026-11-25\n")
	if _, err := svc.IngestTradesBytes(ctx, "s6-strict", "unredacted.csv", rawWithPII); !domain.HasCode(err, domain.ErrRedactionViolation) {
		t.Fatalf("expected REDACTION_VIOLATION on unredacted PII import, got %v", err)
	}

	// Offline redaction path scrubs PII locally and ingests cleanly without network access.
	res, redRes, err := svc.IngestRedactedTradesOffline(ctx, "s6-redacted", "personal_export.csv", rawWithPII)
	if err != nil {
		t.Fatalf("IngestRedactedTradesOffline error: %v", err)
	}
	if !redRes.RedactedChanged || res.RecordsPersisted != 1 {
		t.Fatalf("expected redaction to scrub PAN and persist 1 trade, got res=%+v red=%+v", res, redRes)
	}
	if len(redRes.DetectedClasses) == 0 {
		t.Fatal("expected detected PII class recorded in RedactionResult")
	}

	// Also verify clean redacted fixture ingests directly.
	rawClean := []byte("trade_id,order_id,exchange_order_id,broker,account_ref,exchange,segment,symbol,isin,side,quantity,instrument_unit,currency,price,total_charges,trade_date\n" +
		"TRD-CLEAN-001,ORD-C1,EX-C1,UPSTOX,REDACTED_USER_01,NSE,EQ,TCS,INE467B01029,BUY,5,SHARES,INR,4120.0000,35.0000,2026-11-25\n")
	_, _, err = adapters.ParseTradesCSV(rawClean, adapters.ParseOptions{FileName: "clean.csv", StrictRedaction: true})
	if err != nil {
		t.Fatalf("clean redacted fixture failed: %v", err)
	}
}

package unit_test

import (
	"bytes"
	"strings"
	"testing"
	"time"

	"trading-india/paper-trading-platform/internal/charges"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/ledger"
	"trading-india/paper-trading-platform/internal/observability"
	"trading-india/paper-trading-platform/internal/session"
)

func TestModeAndCredentialGuard(t *testing.T) {
	for _, okMode := range []string{"", "fixture", "paper", "live_read_only"} {
		if _, err := domain.ValidateMode(okMode); err != nil {
			t.Fatalf("expected mode %q to be allowed, got %v", okMode, err)
		}
	}
	for _, badMode := range []string{"live", "production", "real", "broker_exec"} {
		if _, err := domain.ValidateMode(badMode); !domain.IsCode(err, domain.ErrCodePermissionDenied) {
			t.Fatalf("expected PERMISSION_DENIED for mode %q, got %v", badMode, err)
		}
	}

	res, err := domain.CheckNoLiveCredentials(map[string]string{"TRADING_MODE": "fixture", "PATH": "/usr/bin"}, domain.ModeFixture)
	if err != nil || !res.Passed || !res.LiveExecutionIsolated {
		t.Fatalf("expected clean env to pass guard, got res=%+v err=%v", res, err)
	}

	for _, envKey := range []string{"KITE_ACCESS_TOKEN", "UPSTOX_LIVE_TOKEN", "DHAN_ACCESS_TOKEN", "GROWW_API_KEY", "LIVE_BROKER_SECRET"} {
		res, err := domain.CheckNoLiveCredentials(map[string]string{envKey: "dummy-synthetic-val"}, domain.ModePaper)
		if !domain.IsCode(err, domain.ErrCodeForbiddenLiveCredential) || res.Passed {
			t.Fatalf("expected FORBIDDEN_LIVE_CREDENTIAL for %s, got res=%+v err=%v", envKey, res, err)
		}
	}
}

func TestLedgerDoubleEntryInvariantsAndUnknownMarks(t *testing.T) {
	if err := ledger.ValidateBalancedPostings([]domain.LedgerPosting{
		{Account: ledger.AcctAssetCash, AmountPaise: 1000},
		{Account: ledger.AcctEquityCapital, AmountPaise: -999},
	}); !domain.IsCode(err, domain.ErrCodeLedgerInvariant) {
		t.Fatalf("expected LEDGER_INVARIANT_VIOLATION for unbalanced postings, got %v", err)
	}

	l := ledger.New()
	now := time.Date(2026, 11, 27, 3, 45, 0, 0, time.UTC)
	acct, entry, err := l.CreateAccount("ACC-1", "Test Account", domain.ModeFixture, 1_000_000, now)
	if err != nil {
		t.Fatalf("CreateAccount failed: %v", err)
	}
	if acct.CashPaise != 1_000_000 || entry.Sequence != 1 {
		t.Fatalf("unexpected initial account state: %+v", acct)
	}

	if _, err := l.ReserveCash("ACC-1", "ORD-1", "NSE:CASH:X", 1_500_000, now); !domain.IsCode(err, domain.ErrCodeInsufficientBuyingPower) {
		t.Fatalf("expected INSUFFICIENT_BUYING_POWER, got %v", err)
	}

	if _, err := l.ReserveCash("ACC-1", "ORD-1", "NSE:CASH:X", 300_000, now); err != nil {
		t.Fatalf("ReserveCash failed: %v", err)
	}

	fill := domain.SimFill{
		SchemaVersion:   domain.SchemaSimFill,
		ID:              "FILL-1",
		Sequence:        1,
		OrderID:         "ORD-1",
		AccountID:       "ACC-1",
		InstrumentID:    "NSE:CASH:X",
		Side:            domain.SideBuy,
		Product:         domain.ProductCNC,
		Quantity:        10,
		PricePaise:      25_000,
		GrossValuePaise: 250_000,
		Charges: domain.ChargeBreakdown{
			ScheduleVersion: "test",
			STTPaise:        250,
			TotalPaise:      250,
		},
		ExecutedAtUTC: now.Add(time.Second),
	}
	if _, err := l.ApplyFill(fill, 300_000); err != nil {
		t.Fatalf("ApplyFill failed: %v", err)
	}

	if err := l.VerifyChain("ACC-1"); err != nil {
		t.Fatalf("VerifyChain failed: %v", err)
	}

	// With no mark quotes, unrealized P&L and equity must stay nil (unknown, never coerced to 0).
	snap, pos, err := l.SnapshotAccount("ACC-1", map[string]domain.Quote{})
	if err != nil {
		t.Fatalf("SnapshotAccount failed: %v", err)
	}
	if snap.UnrealizedPnLPaise != nil || snap.EquityPaise != nil {
		t.Fatalf("expected nil unrealized PnL and equity when marks are missing, got %+v", snap)
	}
	if len(pos) != 1 || pos[0].MarketPricePaise != nil || pos[0].Quantity != 10 {
		t.Fatalf("expected position qty=10 with nil mark price, got %+v", pos)
	}
	// Expected cash: 1,000,000 - 250,000 - 250 = 749,750 paise (excess reserve returned automatically)
	if snap.CashPaise != 749_750 || snap.ReservedCashPaise != 0 {
		t.Fatalf("expected cash=749750 reserved=0, got cash=%d reserved=%d", snap.CashPaise, snap.ReservedCashPaise)
	}
}

func TestIndianSessionsAndCharges(t *testing.T) {
	sc := session.DefaultConfig()

	// Pre-open 09:05 IST = 03:35 UTC on Friday 2026-11-27
	preOpen := sc.Evaluate(time.Date(2026, 11, 27, 3, 35, 0, 0, time.UTC))
	if preOpen.Phase != session.PhasePreOpen || !preOpen.CanSubmit || preOpen.CanMatch {
		t.Fatalf("unexpected pre-open state: %+v", preOpen)
	}

	// Pre-open freeze 09:10 IST = 03:40 UTC
	freeze := sc.Evaluate(time.Date(2026, 11, 27, 3, 40, 0, 0, time.UTC))
	if freeze.Phase != session.PhasePreOpenMatch || freeze.CanSubmit || freeze.CanCancel {
		t.Fatalf("unexpected pre-open freeze state: %+v", freeze)
	}

	// Continuous 10:00 IST = 04:30 UTC
	cont := sc.Evaluate(time.Date(2026, 11, 27, 4, 30, 0, 0, time.UTC))
	if cont.Phase != session.PhaseContinuous || !cont.CanSubmit || !cont.CanMatch {
		t.Fatalf("unexpected continuous state: %+v", cont)
	}

	// Weekend Saturday 2026-11-28 10:00 IST
	wknd := sc.Evaluate(time.Date(2026, 11, 28, 4, 30, 0, 0, time.UTC))
	if wknd.Phase != session.PhaseClosed || wknd.CanSubmit {
		t.Fatalf("expected CLOSED on weekend, got %+v", wknd)
	}

	// Republic Day holiday 2026-01-26 10:00 IST
	hol := sc.Evaluate(time.Date(2026, 1, 26, 4, 30, 0, 0, time.UTC))
	if hol.Phase != session.PhaseClosed || hol.HolidayName != "Republic Day" {
		t.Fatalf("expected Republic Day holiday closure, got %+v", hol)
	}

	// Charges verification: ₹1,00,000 CNC NSE Buy = 10,000,000 paise
	sched := charges.DefaultSchedule()
	buyCNC := sched.Calculate("NSE", "CASH", domain.ProductCNC, domain.SideBuy, 10_000_000)
	if buyCNC.BrokeragePaise != 0 || buyCNC.STTPaise != 10_000 || buyCNC.StampDutyPaise != 1_500 || buyCNC.ExchangeTxnPaise != 297 || buyCNC.SEBIFeePaise != 10 {
		t.Fatalf("unexpected CNC buy charges: %+v", buyCNC)
	}
	// GST = 18% of (0 + 297 + 10) = 18% of 307 = 55.26 -> 55 paise
	if buyCNC.GSTPaise != 55 || buyCNC.TotalPaise != 11_862 {
		t.Fatalf("unexpected CNC buy GST/Total: %+v", buyCNC)
	}

	// MIS Buy ₹10,00,000 -> brokerage capped at ₹20 (2000 paise), STT = 0 on buy
	buyMIS := sched.Calculate("NSE", "CASH", domain.ProductMIS, domain.SideBuy, 100_000_000)
	if buyMIS.BrokeragePaise != 2_000 || buyMIS.STTPaise != 0 {
		t.Fatalf("unexpected MIS buy cap/STT: %+v", buyMIS)
	}

	// BSE exchange charge differs from NSE
	buyBSE := sched.Calculate("BSE", "CASH", domain.ProductCNC, domain.SideBuy, 10_000_000)
	if buyBSE.ExchangeTxnPaise != 375 {
		t.Fatalf("expected BSE exchange charge 375 paise, got %d", buyBSE.ExchangeTxnPaise)
	}
}

func TestLoggerRedaction(t *testing.T) {
	var buf bytes.Buffer
	lg := observability.NewLogger(&buf, 10)
	lg.Log(time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC), "INFO", "test_event", "corr-1", map[string]any{
		"access_token": "super-secret-value-12345",
		"header":       "Bearer my-secret-jwt-token",
		"safe_key":     "NSE:CASH:SYNTH_ALPHA",
	})
	logged := buf.String()
	if strings.Contains(logged, "super-secret") || strings.Contains(logged, "my-secret-jwt") {
		t.Fatalf("expected secrets to be redacted, got %s", logged)
	}
	if !strings.Contains(logged, "[REDACTED]") || !strings.Contains(logged, "NSE:CASH:SYNTH_ALPHA") {
		t.Fatalf("expected redaction marker and safe field, got %s", logged)
	}
}

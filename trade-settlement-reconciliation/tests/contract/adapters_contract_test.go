package contract_test

import (
	"context"
	"os"
	"testing"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/adapters"
	"trading-india/trade-settlement-reconciliation/internal/domain"
)

func TestStatementAdaptersPreserveHashesAndUnknownFields(t *testing.T) {
	pdfRaw, err := os.ReadFile("../../fixtures/statements/zerodha_contract_note_2026-11-23.txt")
	if err != nil {
		t.Fatalf("read fixture: %v", err)
	}
	lines, art, err := adapters.ParseContractNotePDFText(pdfRaw, adapters.ParseOptions{
		FileName:        "zerodha_contract_note_2026-11-23.txt",
		ExecutionMode:   domain.ModeFixture,
		StrictRedaction: true,
	})
	if err != nil {
		t.Fatalf("ParseContractNotePDFText error: %v", err)
	}
	if len(lines) != 6 {
		t.Fatalf("expected 6 contract note lines, got %d", len(lines))
	}
	if art.ContentSHA256 != domain.SHA256Hex(pdfRaw) {
		t.Fatalf("source hash mismatch: got %s", art.ContentSHA256)
	}
	for _, ln := range lines {
		if ln.SchemaVersion != domain.SchemaVersion || ln.SourceHash != art.ContentSHA256 {
			t.Fatalf("contract line missing schema/source hash: %+v", ln)
		}
	}

	// Verify unknown optional fields (blank debit/credit) remain unset rather than zero.
	ledgerRaw, err := os.ReadFile("../../fixtures/statements/zerodha_cash_ledger_2026-11.csv")
	if err != nil {
		t.Fatalf("read cash ledger: %v", err)
	}
	entries, _, err := adapters.ParseCashLedgerCSV(ledgerRaw, adapters.ParseOptions{
		FileName:        "zerodha_cash_ledger_2026-11.csv",
		ExecutionMode:   domain.ModeFixture,
		StrictRedaction: true,
	})
	if err != nil {
		t.Fatalf("ParseCashLedgerCSV error: %v", err)
	}
	if entries[0].Debit.Set {
		t.Fatalf("opening balance entry should have Debit unset (unknown/none), got %s", entries[0].Debit.String())
	}
	if !entries[0].Credit.Set || entries[0].Credit.Value.String() != "500000.0000" {
		t.Fatalf("expected opening credit 500000.0000, got %s", entries[0].Credit.String())
	}
}

func TestBrokerCapabilityMatrixAndFailClosedBoundaries(t *testing.T) {
	// 1. Write tools always fail closed.
	guardFixture := adapters.NewAdapterGuard(adapters.GuardConfig{Mode: domain.ModeFixture})
	if err := guardFixture.CheckWriteAction("place_order"); !domain.HasCode(err, domain.ErrUnsafeWriteBlocked) {
		t.Fatalf("expected UNSAFE_WRITE_BLOCKED, got %v", err)
	}

	// 2. Groww does not support cash_ledger or FO segment -> UNSUPPORTED_CAPABILITY.
	if err := guardFixture.CheckReadCapability("GROWW", domain.SegmentEQ, "", "cash_ledger"); !domain.HasCode(err, domain.ErrUnsupportedCapability) {
		t.Fatalf("expected UNSUPPORTED_CAPABILITY for GROWW cash_ledger, got %v", err)
	}
	if err := guardFixture.CheckReadCapability("GROWW", domain.SegmentFO, "", "trades"); !domain.HasCode(err, domain.ErrUnsupportedCapability) {
		t.Fatalf("expected UNSUPPORTED_CAPABILITY for GROWW FO segment, got %v", err)
	}

	// 3. Zerodha does not support sandbox mode -> UNSUPPORTED_CAPABILITY (no silent fallback to prod).
	guardSandbox := adapters.NewAdapterGuard(adapters.GuardConfig{
		Mode:             domain.ModeSandbox,
		AllowLiveNetwork: true,
		CredentialsValid: true,
	})
	if err := guardSandbox.CheckReadCapability("ZERODHA", domain.SegmentEQ, "https://api.kite.trade/trades", "trades"); !domain.HasCode(err, domain.ErrUnsupportedCapability) {
		t.Fatalf("expected UNSUPPORTED_CAPABILITY for Zerodha sandbox mode, got %v", err)
	}

	// 4. Upstox sandbox allowed only with valid credentials and allowlisted HTTPS host.
	if err := guardSandbox.CheckReadCapability("UPSTOX", domain.SegmentEQ, "https://api-sandbox.upstox.com/v2/trades", "trades"); err != nil {
		t.Fatalf("expected Upstox sandbox read capability to pass, got %v", err)
	}
	if err := guardSandbox.CheckReadCapability("UPSTOX", domain.SegmentEQ, "https://evil.example.com/v2/trades", "trades"); !domain.HasCode(err, domain.ErrPermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED for non-allowlisted host, got %v", err)
	}

	// 5. Missing credentials fail closed in live_read_only mode.
	guardNoCreds := adapters.NewAdapterGuard(adapters.GuardConfig{
		Mode:             domain.ModeLiveReadOnly,
		AllowLiveNetwork: true,
		CredentialsValid: false,
	})
	if err := guardNoCreds.CheckReadCapability("ZERODHA", domain.SegmentEQ, "https://api.kite.trade/trades", "trades"); !domain.HasCode(err, domain.ErrPermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED when credentials invalid, got %v", err)
	}

	// 6. Bounded retry for safe reads recovers from transient SOURCE_UNAVAILABLE, stops on non-retryable error.
	attempts := 0
	err := guardFixture.SafeReadWithRetry(context.Background(), func(ctx context.Context) error {
		attempts++
		if attempts < 2 {
			return domain.NewError(domain.ErrSourceUnavailable, "transient timeout")
		}
		return nil
	})
	if err != nil || attempts != 2 {
		t.Fatalf("expected bounded retry to succeed on attempt 2, got attempts=%d err=%v", attempts, err)
	}

	// Non-retryable error must NOT be retried.
	attempts = 0
	guardFast := adapters.NewAdapterGuard(adapters.GuardConfig{Mode: domain.ModeFixture, MaxSafeReadRetry: 3, ReadTimeout: time.Second})
	err = guardFast.SafeReadWithRetry(context.Background(), func(ctx context.Context) error {
		attempts++
		return domain.NewError(domain.ErrInvalidInput, "bad schema")
	})
	if !domain.HasCode(err, domain.ErrInvalidInput) || attempts != 1 {
		t.Fatalf("expected non-retryable error to stop after 1 attempt, got attempts=%d err=%v", attempts, err)
	}
}

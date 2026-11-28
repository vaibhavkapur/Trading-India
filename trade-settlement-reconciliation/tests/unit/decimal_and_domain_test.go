package unit_test

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/review"
)

func TestDecimalExactArithmeticAndNoFloatDrift(t *testing.T) {
	a := decimal.MustParse("0.10")
	b := decimal.MustParse("0.20")
	sum := a.Add(b)
	if !sum.Equal(decimal.MustParse("0.30")) {
		t.Fatalf("expected 0.3000, got %s", sum.String())
	}

	price := decimal.MustParse("2,850.55")
	gross, err := price.MulInt(50)
	if err != nil {
		t.Fatalf("MulInt error: %v", err)
	}
	if gross.String() != "142527.5000" {
		t.Fatalf("expected 142527.5000, got %s", gross.String())
	}

	// Reject excess precision beyond 4 decimals, scientific notation, empty strings.
	for _, bad := range []string{"", "1e5", "12.34567", "NaN", "12.3.4", "-"} {
		if _, err := decimal.Parse(bad); err == nil {
			t.Errorf("expected Parse(%q) to fail", bad)
		}
	}
}

func TestOptionalDecimalPreservesUnknownInsteadOfZero(t *testing.T) {
	opt, err := decimal.ParseOptional("")
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if opt.Set {
		t.Fatal("expected unset OptionalDecimal for empty string, not zero")
	}
	b, err := json.Marshal(opt)
	if err != nil {
		t.Fatalf("marshal err: %v", err)
	}
	if string(b) != "null" {
		t.Fatalf("expected JSON null for unknown monetary value, got %s", string(b))
	}

	var decoded decimal.OptionalDecimal
	if err := json.Unmarshal([]byte("null"), &decoded); err != nil {
		t.Fatalf("unmarshal null err: %v", err)
	}
	if decoded.Set {
		t.Fatal("expected Set=false after unmarshaling null")
	}

	zeroOpt, err := decimal.ParseOptional("0.00")
	if err != nil || !zeroOpt.Set || !zeroOpt.Value.IsZero() {
		t.Fatalf("explicit 0.00 must be Set=true with value 0; got set=%v val=%s err=%v", zeroOpt.Set, zeroOpt.Value, err)
	}
}

func TestDomainValidationRejectsMalformedAndLiveMode(t *testing.T) {
	if err := domain.ValidateExecutionMode(domain.ExecutionMode("live_execution")); !domain.HasCode(err, domain.ErrPermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED for live_execution mode, got %v", err)
	}

	badTrade := domain.TradeRecord{
		SchemaVersion:  "v0.1.0",
		TradeID:        "T1",
		Broker:         "ZERODHA",
		Exchange:       domain.ExchangeNSE,
		Segment:        domain.SegmentEQ,
		Symbol:         "RELIANCE",
		Side:           domain.SideBuy,
		Quantity:       10,
		InstrumentUnit: domain.UnitShares,
		Currency:       domain.CurrencyINR,
		Price:          decimal.MustParse("100.00"),
		GrossAmount:    decimal.MustParse("1000.00"),
		TradeDate:      "2026-11-23",
		SourceHash:     "abc",
		ExecutionMode:  domain.ModeFixture,
	}
	if err := badTrade.Validate(); !domain.HasCode(err, domain.ErrInvalidInput) {
		t.Fatalf("expected INVALID_INPUT for bad schema version, got %v", err)
	}

	badTrade.SchemaVersion = domain.SchemaVersion
	badTrade.Quantity = 0
	if err := badTrade.Validate(); !domain.HasCode(err, domain.ErrInvalidInput) {
		t.Fatalf("expected INVALID_INPUT for zero quantity, got %v", err)
	}

	badTrade.Quantity = 10
	badTrade.Currency = "USD"
	if err := badTrade.Validate(); !domain.HasCode(err, domain.ErrUnsupportedCapability) {
		t.Fatalf("expected UNSUPPORTED_CAPABILITY for USD currency, got %v", err)
	}
}

func TestSettlementCalendarBoundariesAndStaleDetection(t *testing.T) {
	cal, err := calendar.LoadFromFile("../../fixtures/calendars/nse_bse_2026_v1.json")
	if err != nil {
		t.Fatalf("failed loading calendar: %v", err)
	}

	// Out-of-coverage date must return STALE_INPUT.
	if _, err := cal.ComputeDueDate(domain.SegmentEQ, "2027-01-05"); !domain.HasCode(err, domain.ErrStaleInput) {
		t.Fatalf("expected STALE_INPUT for out-of-range trade date, got %v", err)
	}

	// T+0 on a regular day stays same day.
	resT0, err := cal.ComputeDueDate(domain.SegmentEQT0, "2026-11-23")
	if err != nil || resT0.DueDate != "2026-11-23" {
		t.Fatalf("expected T+0 due 2026-11-23, got %+v err=%v", resT0, err)
	}

	// T+1 on Monday 2026-11-23 skips Tuesday 2026-11-24 (Guru Nanak Jayanti) -> 2026-11-25.
	resHol, err := cal.ComputeDueDate(domain.SegmentEQ, "2026-11-23")
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if resHol.DueDate != "2026-11-25" || len(resHol.HolidayShifts) != 1 || resHol.HolidayShifts[0].SkippedDate != "2026-11-24" {
		t.Fatalf("expected holiday shift across 2026-11-24 to 2026-11-25, got %+v", resHol)
	}

	// T+1 on Thursday 2026-11-26 skips Friday 2026-11-27 (settlement-only holiday) + Sat + Sun -> 2026-11-30.
	resBankHol, err := cal.ComputeDueDate(domain.SegmentEQ, "2026-11-26")
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if resBankHol.DueDate != "2026-11-30" || len(resBankHol.HolidayShifts) != 3 {
		t.Fatalf("expected 3 shifts (Nov 27 holiday + weekend) to 2026-11-30, got %+v", resBankHol)
	}
}

func TestReviewEvidenceHashChainAndTamperDetection(t *testing.T) {
	now := time.Date(2026, 11, 26, 12, 0, 0, 0, time.UTC)
	ev1, err := review.BuildNextEvidence(nil, review.EvidenceInput{
		BreakID:  "BRK_1",
		Reviewer: "analyst-a",
		Action:   domain.ActionStartReview,
		Note:     "Investigating fee rounding delta against exchange circular.",
		NowUTC:   now,
	})
	if err != nil {
		t.Fatalf("ev1 error: %v", err)
	}
	ev2, err := review.BuildNextEvidence([]domain.ReviewEvidence{ev1}, review.EvidenceInput{
		BreakID:  "BRK_1",
		Reviewer: "analyst-a",
		Action:   domain.ActionClose,
		Note:     "Verified +0.03 INR GST/STT rounding on CN-2026-1123-001.",
		NowUTC:   now.Add(time.Minute),
	})
	if err != nil {
		t.Fatalf("ev2 error: %v", err)
	}

	chain := []domain.ReviewEvidence{ev1, ev2}
	if err := review.VerifyChain(chain); err != nil {
		t.Fatalf("valid chain failed verification: %v", err)
	}
	if review.DeriveStatus(chain) != domain.BreakClosedWithEvidence {
		t.Fatalf("expected CLOSED_WITH_EVIDENCE, got %s", review.DeriveStatus(chain))
	}

	// Appending after CLOSED_WITH_EVIDENCE must fail with IMMUTABLE_RECORD.
	if _, err := review.BuildNextEvidence(chain, review.EvidenceInput{
		BreakID: "BRK_1", Reviewer: "analyst-b", Action: domain.ActionComment, Note: "reopen attempt", NowUTC: now.Add(2 * time.Minute),
	}); !domain.HasCode(err, domain.ErrImmutableRecord) {
		t.Fatalf("expected IMMUTABLE_RECORD on closed break, got %v", err)
	}

	// Tampering with historical note breaks hash chain verification.
	chain[0].Note = "tampered note"
	if err := review.VerifyChain(chain); !domain.HasCode(err, domain.ErrImmutableRecord) {
		t.Fatalf("expected IMMUTABLE_RECORD on tampered chain, got %v", err)
	}
}

func TestLogRedactionScrubsPIIAndSecrets(t *testing.T) {
	raw := "client_id=ZX9999 pan ABCDE1234F email user@example.com phone +91-9876543210 access_token=supersecret123456"
	red := obs.RedactString(raw)
	for _, leak := range []string{"ZX9999", "ABCDE1234F", "user@example.com", "9876543210", "supersecret123456"} {
		if strings.Contains(red, leak) {
			t.Fatalf("redaction leaked %q in %q", leak, red)
		}
	}
}

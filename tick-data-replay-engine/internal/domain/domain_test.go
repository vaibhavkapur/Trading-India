package domain

import (
	"strings"
	"testing"
	"time"
)

func TestParseAndFormatPaise(t *testing.T) {
	cases := []struct {
		in   string
		want int64
		fmt  string
		ok   bool
	}{
		{"2950.05", 295005, "2950.05", true},
		{"0.05", 5, "0.05", true},
		{"100", 10000, "100.00", true},
		{"100.5", 10050, "100.50", true},
		{"100.5000", 10050, "100.50", true},
		{"100.505", 0, "", false},  // sub-paise precision must fail
		{"-10.00", 0, "", false},   // negative rejected
		{"", 0, "", false},         // empty rejected
		{"12.34.56", 0, "", false}, // double dot rejected
		{"1e5", 0, "", false},      // scientific notation rejected
	}
	for _, tc := range cases {
		got, err := ParsePaise(tc.in)
		if tc.ok {
			if err != nil {
				t.Fatalf("ParsePaise(%q) unexpected error: %v", tc.in, err)
			}
			if got != tc.want {
				t.Fatalf("ParsePaise(%q) = %d, want %d", tc.in, got, tc.want)
			}
			if f := FormatPaise(got); f != tc.fmt {
				t.Fatalf("FormatPaise(%d) = %q, want %q", got, f, tc.fmt)
			}
		} else {
			if err == nil {
				t.Fatalf("ParsePaise(%q) expected error, got %d", tc.in, got)
			}
			if CodeOf(err) != ErrInvalidInput {
				t.Fatalf("ParsePaise(%q) code = %s, want %s", tc.in, CodeOf(err), ErrInvalidInput)
			}
		}
	}
}

func TestSessionDateAndHoursIST(t *testing.T) {
	// 2026-11-27 03:45:00 UTC == 2026-11-27 09:15:00 IST (NSE/BSE open on Friday)
	openUTC := time.Date(2026, 11, 27, 3, 45, 0, 0, time.UTC)
	if d := SessionDateIST(openUTC); d != "2026-11-27" {
		t.Fatalf("SessionDateIST = %q, want 2026-11-27", d)
	}
	if !IsRegularEquitySessionIST(openUTC) {
		t.Fatalf("expected 09:15 IST Friday to be inside regular session")
	}
	// 2026-11-27 10:01:00 UTC == 15:31:00 IST (after close)
	afterClose := time.Date(2026, 11, 27, 10, 1, 0, 0, time.UTC)
	if IsRegularEquitySessionIST(afterClose) {
		t.Fatalf("expected 15:31 IST to be outside regular session")
	}
	// Saturday 2026-11-28 05:00:00 UTC == 10:30:00 IST
	weekend := time.Date(2026, 11, 28, 5, 0, 0, 0, time.UTC)
	if IsRegularEquitySessionIST(weekend) {
		t.Fatalf("expected Saturday to be outside regular session")
	}
}

func TestRedactSensitiveTokens(t *testing.T) {
	sample := "failed auth api_key=abc123456789xyz access_token=tok_secret_value_12345 client_id=AB1234 PAN ABCDE1234F"
	redacted := Redact(sample)
	for _, leak := range []string{"abc123456789xyz", "tok_secret_value_12345", "AB1234", "ABCDE1234F"} {
		if strings.Contains(redacted, leak) {
			t.Fatalf("Redact leaked sensitive token %q in %q", leak, redacted)
		}
	}
}

func TestEventValidationInvariants(t *testing.T) {
	baseTS := time.Date(2026, 11, 27, 3, 45, 0, 0, time.UTC)
	validEv := RecordedEvent{
		SchemaVersion: SchemaEventV1,
		Ordinal:       1,
		EventTS:       nil, // Absent event_ts is valid and must NOT be coerced to zero
		ReceiveTS:     baseTS,
		IngestTS:      baseTS.Add(2 * time.Millisecond),
		SourceSeq:     nil, // Absent source_seq is valid and must NOT be invented
		Source:        "dhan",
		Instrument:    "BSE:CASH:SYNTHREL",
		EffectiveDate: "2026-11-27",
		ExecutionMode: ModeFixture,
		Kind:          KindQuote,
		Provenance: Provenance{
			DataRights: RightsSynthetic,
			Synthetic:  true,
			CaptureID:  "cap_1",
		},
		Payload: &MarketPayload{
			Currency:  "INR",
			PriceUnit: "paise",
			QtyUnit:   "shares",
			LastPaise: PtrInt64(295005),
		},
	}
	if err := validEv.Validate(false); err != nil {
		t.Fatalf("valid event failed validation: %v", err)
	}
	effTS, fallback := validEv.EffectiveTimestamp(AxisEventTime)
	if !fallback || !effTS.Equal(baseTS) {
		t.Fatalf("expected fallback to receive_ts when event_ts is nil")
	}

	// Crossed quote must fail.
	crossed := validEv
	crossed.Payload = &MarketPayload{
		Currency:  "INR",
		PriceUnit: "paise",
		QtyUnit:   "shares",
		BidPaise:  PtrInt64(300000),
		AskPaise:  PtrInt64(299900),
	}
	if err := crossed.Validate(false); CodeOf(err) != ErrInvalidInput {
		t.Fatalf("expected INVALID_INPUT for crossed quote, got %v", err)
	}

	// Private capture in fixture mode must fail closed.
	priv := validEv
	priv.Provenance = Provenance{
		DataRights: RightsLicensedPrivate,
		Synthetic:  false,
		LicenseRef: "LIC-2026-01",
		CaptureID:  "cap_priv",
	}
	if err := priv.Validate(false); CodeOf(err) != ErrPrivateCaptureRejected {
		t.Fatalf("expected PRIVATE_CAPTURE_REJECTED in fixture mode, got %v", err)
	}

	// Private capture in paper mode without allowPrivate must fail with PERMISSION_DENIED.
	priv.ExecutionMode = ModePaper
	if err := priv.Validate(false); CodeOf(err) != ErrPermissionDenied {
		t.Fatalf("expected PERMISSION_DENIED without allowPrivate, got %v", err)
	}
	if err := priv.Validate(true); err != nil {
		t.Fatalf("expected licensed_private in paper mode with allowPrivate to succeed, got %v", err)
	}
}

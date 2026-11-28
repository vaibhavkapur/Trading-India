package unit_test

import (
	"fmt"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/scenarios"
)

func fixturesDir(t *testing.T) string {
	t.Helper()
	return filepath.Join("..", "..", "fixtures")
}

func TestPaiseExactDecimalConversion(t *testing.T) {
	cases := []struct {
		in      string
		want    domain.Paise
		wantFmt string
		wantErr bool
	}{
		{"0", 0, "0.00", false},
		{"2450.5", 245050, "2450.50", false},
		{"2450.05", 245005, "2450.05", false},
		{"100000.00", 10000000, "100000.00", false},
		{"-10.00", 0, "", true},
		{"10.123", 0, "", true},
		{"abc", 0, "", true},
	}
	for _, tc := range cases {
		got, err := domain.ParseINRToPaise(tc.in)
		if tc.wantErr {
			if err == nil {
				t.Errorf("ParseINRToPaise(%q): expected error, got %d", tc.in, got)
			}
			continue
		}
		if err != nil {
			t.Fatalf("ParseINRToPaise(%q): unexpected error: %v", tc.in, err)
		}
		if got != tc.want || got.FormatINR() != tc.wantFmt {
			t.Errorf("ParseINRToPaise(%q) = %d (%s), want %d (%s)", tc.in, got, got.FormatINR(), tc.want, tc.wantFmt)
		}
	}
}

func TestOrderContextValidation(t *testing.T) {
	now := scenarios.FixedEvalTime
	valid := scenarios.BaseValidOrder(now, "ord-unit-1", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-1", "198.51.100.10", domain.ActionPlace)
	if err := valid.Validate(); err != nil {
		t.Fatalf("expected valid order, got %v", err)
	}

	// Missing price on LIMIT order must fail with ERR_INVALID_INPUT.
	badLimit := valid
	badLimit.PricePaise = nil
	if err := badLimit.Validate(); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("expected ERR_INVALID_INPUT for LIMIT without price, got %v", err)
	}

	// Non-positive quantity must fail.
	badQty := valid
	badQty.Quantity = 0
	if err := badQty.Validate(); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("expected ERR_INVALID_INPUT for zero quantity, got %v", err)
	}

	// Malformed IP must fail.
	badIP := valid
	badIP.SourceIP = "not-an-ip"
	if err := badIP.Validate(); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("expected ERR_INVALID_INPUT for invalid IP, got %v", err)
	}

	// Unknown mode must fail closed.
	badMode := valid
	badMode.Mode = "live"
	if err := badMode.Validate(); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("expected ERR_INVALID_INPUT for unsupported live mode, got %v", err)
	}
}

func TestRedactionScrubsSecretsAndPAN(t *testing.T) {
	raw := "Authorization: Bearer supersecretvalue12345 api_key=sk_test_999999 client PAN ABCDE1234F"
	clean := redact.Text(raw)
	if strings.Contains(clean, "supersecretvalue12345") || strings.Contains(clean, "sk_test_999999") || strings.Contains(clean, "ABCDE1234F") {
		t.Fatalf("redaction leaked sensitive data: %s", clean)
	}
	if got := redact.MaskIP("198.51.100.42"); got != "198.51.100.xxx" {
		t.Fatalf("MaskIP = %q, want 198.51.100.xxx", got)
	}
	h1 := redact.HashIdentifier("acct", "zerodha:CLIENT_RAW_987654")
	h2 := redact.HashIdentifier("acct", "zerodha:CLIENT_RAW_987654")
	if h1 != h2 || strings.Contains(h1, "CLIENT_RAW_987654") {
		t.Fatalf("HashIdentifier not stable or leaked raw id: %q", h1)
	}
}

func TestPolicyStalenessAndSignedReleases(t *testing.T) {
	now := scenarios.FixedEvalTime
	st := policy.NewStore(24 * time.Hour)
	pv, err := st.LoadFile(filepath.Join(fixturesDir(t), "policies", "sebi-retail-algo-v1.json"))
	if err != nil {
		t.Fatalf("load policy: %v", err)
	}

	ord := scenarios.BaseValidOrder(now, "ord-stale", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-1", "198.51.100.10", domain.ActionPlace)
	// Policy published 2026-11-20, eval 2026-11-28 (> 24h) -> must fail closed ERR_POLICY_STALE.
	if _, _, err := st.Resolve(ord, now); domain.CodeOf(err) != domain.CodePolicyStale {
		t.Fatalf("expected ERR_POLICY_STALE, got %v", err)
	}

	// Signed policy verification (stretch feature).
	key := []byte("fixture-test-hmac-key-only")
	signedStore := policy.NewStore(720 * time.Hour)
	signedStore.SetSigningKey(key)

	if err := signedStore.Add(pv); domain.CodeOf(err) != domain.CodePolicySignatureInvalid {
		t.Fatalf("expected unsigned policy rejection with ERR_POLICY_SIGNATURE_INVALID, got %v", err)
	}

	sig, err := policy.SignPolicy(pv, key)
	if err != nil {
		t.Fatalf("sign policy: %v", err)
	}
	pv.SignatureHex = sig
	if err := signedStore.Add(pv); err != nil {
		t.Fatalf("expected signed policy to load, got %v", err)
	}
	if _, _, err := signedStore.Resolve(ord, now); err != nil {
		t.Fatalf("expected signed policy to resolve, got %v", err)
	}
}

func TestPolicyChangeReviewDetectsHighSeverityDiffs(t *testing.T) {
	st := policy.NewStore(0)
	v1, err := st.LoadFile(filepath.Join(fixturesDir(t), "policies", "sebi-retail-algo-v1.json"))
	if err != nil {
		t.Fatalf("load v1: %v", err)
	}
	v2, err := st.LoadFile(filepath.Join(fixturesDir(t), "policies", "sebi-retail-algo-v2-candidate.json"))
	if err != nil {
		t.Fatalf("load v2: %v", err)
	}

	rep, err := policy.ReviewChange(v1, v2, scenarios.FixedEvalTime)
	if err != nil {
		t.Fatalf("ReviewChange: %v", err)
	}
	if !rep.RequiresComplianceSignoff || rep.HighestSeverity != "high" {
		t.Fatalf("expected high-severity signoff required, got severity=%s signoff=%t", rep.HighestSeverity, rep.RequiresComplianceSignoff)
	}
	if len(rep.Changes) < 5 {
		t.Fatalf("expected multiple structured diffs between v1 and v2, got %d", len(rep.Changes))
	}
}

func TestAtomicRateLimiterConcurrencyInvariant(t *testing.T) {
	lim, err := ratelimit.New("")
	if err != nil {
		t.Fatalf("new limiter: %v", err)
	}
	now := scenarios.FixedEvalTime
	specs := []domain.RatePolicySpec{
		{
			WindowName:                "retail_ops_1s",
			WindowDurationMS:          1000,
			PerAccountLimitOps:        10,
			CrossBrokerEntityLimitOps: 10,
			SharedActions:             []domain.OrderAction{domain.ActionPlace, domain.ActionModify, domain.ActionCancel},
		},
	}

	const workers = 40
	var allowedCount atomic.Int64
	var deniedCount atomic.Int64
	var wg sync.WaitGroup
	wg.Add(workers)
	for i := 0; i < workers; i++ {
		i := i
		go func() {
			defer wg.Done()
			act := domain.ValidActions()[i%3]
			ord := scenarios.BaseValidOrder(now, fmt.Sprintf("conc-%02d", i), domain.BrokerZerodha, "acct_conc", "entity_conc", "198.51.100.10", act)
			res, err := lim.CheckAndReserve(ord, specs, true, now, true)
			if err != nil {
				t.Errorf("unexpected error: %v", err)
				return
			}
			if res.Allowed {
				allowedCount.Add(1)
			} else {
				deniedCount.Add(1)
			}
		}()
	}
	wg.Wait()

	if allowedCount.Load() != 10 || deniedCount.Load() != 30 {
		t.Fatalf("atomic concurrency invariant violated: allowed=%d denied=%d (want 10 allowed, 30 denied)",
			allowedCount.Load(), deniedCount.Load())
	}
}

// Package testkit holds helpers shared by the gate's tests: paths to the
// synthetic fixtures and a builder for well-formed proposals. It is imported
// only from _test files.
package testkit

import (
	"encoding/json"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
)

// Base is the fixture clock's starting instant: Friday 27 November 2026,
// 10:30 IST, inside the cash session.
var Base = time.Date(2026, 11, 27, 5, 0, 0, 0, time.UTC)

// Secret is the approval-signing key used in tests.
var Secret = []byte("test-only-approval-secret") // pragma: allowlist secret

// Root is the project directory (the one holding fixtures/ and config/).
func Root() string {
	_, file, _, _ := runtime.Caller(0)
	return filepath.Clean(filepath.Join(filepath.Dir(file), "..", "..", ".."))
}

// FixturesDir is the synthetic fixture directory.
func FixturesDir() string { return filepath.Join(Root(), "fixtures") }

// Bundle loads the versioned policy.
func Bundle(tb testing.TB) *policy.Bundle {
	tb.Helper()
	b, err := policy.LoadBundle(filepath.Join(Root(), "config", "policy.v1.json"))
	if err != nil {
		tb.Fatalf("load policy: %v", err)
	}
	return b
}

// Fees loads the synthetic fee schedule.
func Fees(tb testing.TB) *policy.FeeSchedule {
	tb.Helper()
	f, err := policy.LoadFeeSchedule(filepath.Join(Root(), "config", "fees.synthetic.v1.json"))
	if err != nil {
		tb.Fatalf("load fees: %v", err)
	}
	return f
}

// Spec describes a proposal to build.
type Spec struct {
	ID         string
	Instrument contract.Instrument
	Quote      contract.Quote
	Side       string
	Product    string
	Quantity   int64
	LimitPaise int64
	Now        time.Time
	Supersedes string
}

// Proposal builds a sealed LIMIT proposal for the demo account.
func Proposal(s Spec) contract.OrderProposal {
	limit := s.LimitPaise
	p := contract.OrderProposal{
		SchemaVersion:   contract.SchemaVersion,
		ProposalID:      s.ID,
		IntentID:        "int-" + s.ID,
		CorrelationID:   "cor-" + s.ID,
		AccountID:       "PAPER-0001",
		PrincipalID:     "demo-user",
		AgentID:         "atp-agent",
		Mode:            contract.ModeFixture,
		Instrument:      s.Instrument,
		Side:            s.Side,
		Product:         s.Product,
		OrderType:       contract.OrderTypeLimit,
		Validity:        contract.ValidityDay,
		Quantity:        s.Quantity,
		LimitPricePaise: &limit,
		PriceBasis:      contract.PriceBasisTouch,
		ReferenceQuote: contract.QuoteRef{
			BidPaise: s.Quote.BidPaise, AskPaise: s.Quote.AskPaise, LTPPaise: s.Quote.LTPPaise,
			ExchangeTS: s.Quote.ExchangeTS, ReceivedAt: s.Quote.ReceivedAt, Source: s.Quote.Source,
		},
		CreatedAt: s.Now,
		ExpiresAt: s.Now.Add(5 * time.Minute),
	}
	if s.Supersedes != "" {
		prev := s.Supersedes
		p.Supersedes = &prev
	}
	evidence, _ := json.Marshal(map[string]any{
		"schema_version": contract.SchemaVersion,
		"summary":        "synthetic test evidence for " + s.ID,
	})
	p.Evidence = evidence
	Seal(&p)
	return p
}

// Seal recomputes the derived fields after a test changes a proposal the way
// an honest client would: notional, evidence digest and terms hash.
func Seal(p *contract.OrderProposal) {
	if p.LimitPricePaise != nil {
		p.NotionalPaise = p.Quantity * *p.LimitPricePaise
	}
	p.EvidenceDigest = contract.Digest(p.Evidence)
	p.TermsHash = contract.ComputeTermsHash(p)
}

package approval_test

import (
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/approval"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
)

func proposal(id string) contract.OrderProposal {
	isin := "INE0SYN01018"
	return testkit.Proposal(testkit.Spec{
		ID: id,
		Instrument: contract.Instrument{InstrumentKey: "NSE:MERUBANK", Exchange: "NSE", Segment: "CM", Symbol: "MERUBANK",
			Series: "EQ", ISIN: &isin, Name: "Meru Bank Ltd", LotSize: 1, TickSizePaise: 5},
		Quote: contract.Quote{BidPaise: 245000, AskPaise: 245050, LTPPaise: 245025, ExchangeTS: testkit.Base, ReceivedAt: testkit.Base},
		Side:  "BUY", Product: "CNC", Quantity: 10, LimitPaise: 245050, Now: testkit.Base,
	})
}

func service(t *testing.T) *approval.Service {
	t.Helper()
	s, err := approval.NewService(testkit.Secret)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func code(e *contract.Error) string {
	if e == nil {
		return ""
	}
	return e.Code
}

func TestSecretMustBeLongEnough(t *testing.T) {
	if _, err := approval.NewService([]byte("short")); err == nil {
		t.Fatal("a short signing key must be refused")
	}
	if _, err := approval.NewService(nil); err == nil {
		t.Fatal("a missing signing key must be refused")
	}
}

func TestIssueVerifyRedeem(t *testing.T) {
	s := service(t)
	p := proposal("prop-a")
	now := testkit.Base
	a, token, err := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionApprove, now, 2*time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	if a.Status != contract.ApprovalIssued || a.TermsHash != p.TermsHash || !a.ExpiresAt.Equal(now.Add(2*time.Minute)) {
		t.Fatalf("approval %+v", a)
	}
	if !strings.HasPrefix(token, "apv1.apr_000001.") || strings.Contains(token, string(testkit.Secret)) {
		t.Fatalf("token %q", token)
	}
	if e := s.Verify(token, &a, &p, now.Add(time.Minute)); e != nil {
		t.Fatalf("verify: %v", e)
	}

	permit, e := s.Redeem(token, &a, &p, now.Add(time.Minute), "exe_000001", "ATP-apr_000001")
	if e != nil {
		t.Fatal(e)
	}
	if !permit.Valid() || permit.TermsHash() != p.TermsHash || permit.ClientOrderID() != "ATP-apr_000001" || permit.ApprovalID() != "apr_000001" {
		t.Fatalf("permit %+v", permit)
	}
	if a.Status != contract.ApprovalConsumed || a.ConsumedAt == nil || a.ExecutionID == nil || *a.ExecutionID != "exe_000001" {
		t.Fatalf("approval after redeem %+v", a)
	}
	// Second redemption is refused and yields no permit.
	again, e := s.Redeem(token, &a, &p, now.Add(time.Minute), "exe_000002", "ATP-apr_000001")
	if code(e) != contract.CodeApprovalConsumed || again.Valid() {
		t.Fatalf("second redeem: %v, permit valid=%v", e, again.Valid())
	}
}

func TestZeroPermitIsNotValid(t *testing.T) {
	var p approval.ExecutionPermit
	if p.Valid() {
		t.Fatal("a zero-value permit must not be valid")
	}
}

func TestTokensDifferPerApproval(t *testing.T) {
	s := service(t)
	p := proposal("prop-a")
	_, t1, _ := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionApprove, testkit.Base, time.Minute)
	_, t2, _ := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionApprove, testkit.Base, time.Minute)
	if t1 == t2 {
		t.Fatal("two approvals with identical fields must still get different tokens (nonce)")
	}
}

func TestVerifyRefusals(t *testing.T) {
	now := testkit.Base
	type setup struct {
		s     *approval.Service
		a     contract.Approval
		p     contract.OrderProposal
		token string
		at    time.Time
	}
	fresh := func(t *testing.T) *setup {
		s := service(t)
		p := proposal("prop-a")
		a, token, err := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionApprove, now, 2*time.Minute)
		if err != nil {
			t.Fatal(err)
		}
		return &setup{s: s, a: a, p: p, token: token, at: now.Add(time.Second)}
	}
	cases := map[string]struct {
		edit func(*testing.T, *setup)
		want string
	}{
		"valid":                   {func(*testing.T, *setup) {}, ""},
		"last valid instant":      {func(_ *testing.T, x *setup) { x.at = now.Add(2*time.Minute - time.Millisecond) }, ""},
		"expired at the boundary": {func(_ *testing.T, x *setup) { x.at = now.Add(2 * time.Minute) }, contract.CodeApprovalExpired},
		"empty token":             {func(_ *testing.T, x *setup) { x.token = "" }, contract.CodeApprovalInvalid},
		"wrong prefix":            {func(_ *testing.T, x *setup) { x.token = "apv2" + x.token[4:] }, contract.CodeApprovalInvalid},
		"truncated mac":           {func(_ *testing.T, x *setup) { x.token = x.token[:len(x.token)-1] }, contract.CodeApprovalInvalid},
		"uppercase mac": {func(_ *testing.T, x *setup) {
			x.token = x.token[:len(x.token)-64] + strings.ToUpper(x.token[len(x.token)-64:])
		}, contract.CodeApprovalInvalid},
		"extra segment":      {func(_ *testing.T, x *setup) { x.token += ".x" }, contract.CodeApprovalInvalid},
		"no stored approval": {func(_ *testing.T, x *setup) { x.a = contract.Approval{} }, contract.CodeApprovalInvalid},
		"signed by another key": {func(t *testing.T, x *setup) {
			other, _ := approval.NewService([]byte("another-signing-key-0000"))
			x.s = other
		}, contract.CodeApprovalInvalid},
		"stored hash rewritten":    {func(_ *testing.T, x *setup) { x.a.TermsHash = contract.Digest([]byte("x")) }, contract.CodeApprovalInvalid},
		"stored expiry extended":   {func(_ *testing.T, x *setup) { x.a.ExpiresAt = x.a.ExpiresAt.Add(time.Hour) }, contract.CodeApprovalInvalid},
		"stored approver replaced": {func(_ *testing.T, x *setup) { x.a.ApproverID = "someone-else" }, contract.CodeApprovalInvalid},
		"stored decision flipped":  {func(_ *testing.T, x *setup) { x.a.Decision = contract.DecisionReject }, contract.CodeApprovalInvalid},
		"other proposal":           {func(_ *testing.T, x *setup) { x.p = proposal("prop-b") }, contract.CodeApprovalProposalMismatch},
		"quantity changed": {func(_ *testing.T, x *setup) {
			x.p.Quantity = 1000
		}, contract.CodeTermsChanged},
		"quantity changed and hash recomputed": {func(_ *testing.T, x *setup) {
			x.p.Quantity = 1000
			testkit.Seal(&x.p)
		}, contract.CodeTermsChanged},
		"price changed": {func(_ *testing.T, x *setup) {
			lower := int64(100)
			x.p.LimitPricePaise = &lower
			testkit.Seal(&x.p)
		}, contract.CodeTermsChanged},
		"consumed": {func(_ *testing.T, x *setup) { x.a.Status = contract.ApprovalConsumed }, contract.CodeApprovalConsumed},
		"revoked":  {func(_ *testing.T, x *setup) { x.a.Status = contract.ApprovalRevoked }, contract.CodeApprovalRevoked},
		"consumed is reported even after expiry": {func(_ *testing.T, x *setup) {
			x.a.Status = contract.ApprovalConsumed
			x.at = now.Add(time.Hour)
		}, contract.CodeApprovalConsumed},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			x := fresh(t)
			tc.edit(t, x)
			var stored *contract.Approval
			if x.a.ApprovalID != "" {
				stored = &x.a
			}
			if got := code(x.s.Verify(x.token, stored, &x.p, x.at)); got != tc.want {
				t.Fatalf("got %q, want %q", got, tc.want)
			}
		})
	}
}

func TestRejectionHasNoToken(t *testing.T) {
	s := service(t)
	p := proposal("prop-a")
	a, token, err := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionReject, testkit.Base, time.Minute)
	if err != nil || token != "" || a.Status != contract.ApprovalRejected {
		t.Fatalf("reject: %v %q %s", err, token, a.Status)
	}
}

func TestApprovalNeverOutlivesTheProposal(t *testing.T) {
	s := service(t)
	p := proposal("prop-a") // expires five minutes after Base
	a, _, _ := s.Issue(&p, "apr_000001", "demo-user", contract.DecisionApprove, testkit.Base.Add(4*time.Minute), 2*time.Minute)
	if !a.ExpiresAt.Equal(p.ExpiresAt) {
		t.Fatalf("approval expires %s, proposal %s", a.ExpiresAt, p.ExpiresAt)
	}
}

func TestParseToken(t *testing.T) {
	mac := strings.Repeat("a", 64)
	if id, got, ok := approval.ParseToken(" apv1.apr_000009." + mac + "\n"); !ok || id != "apr_000009" || got != mac {
		t.Fatalf("parse: %q %q %v", id, got, ok)
	}
	for _, bad := range []string{"", "apv1", "apv1..x", "apv1.apr 1." + mac, "apv1.apr_1." + mac[:63], "bearer.apr_1." + mac} {
		if _, _, ok := approval.ParseToken(bad); ok {
			t.Errorf("%q should not parse", bad)
		}
	}
}

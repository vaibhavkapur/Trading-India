package gate

import (
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/metrics"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/venue"
)

const bank = "NSE:MERUBANK"

type harness struct {
	t       testing.TB
	dir     string
	clk     *clock.Fixture
	svc     *Service
	metrics *metrics.Registry
	seq     int
	secret  []byte

	agent, owner, admin Principal
}

func newHarness(t testing.TB) *harness {
	t.Helper()
	h := &harness{
		t: t, dir: t.TempDir(), secret: testkit.Secret,
		agent: Principal{ID: "atp-agent", Kind: KindAgent, UserID: "demo-user", AccountID: "PAPER-0001", Scopes: AgentScopes()},
		owner: Principal{ID: "demo-user", Kind: KindHuman, UserID: "demo-user", AccountID: "PAPER-0001", Scopes: ApproverScopes()},
		admin: Principal{ID: "fixture-admin", Kind: KindAdmin, Scopes: AdminScopes()},
	}
	h.open()
	t.Cleanup(func() { _ = h.svc.Close() })
	return h
}

// open starts a gate on the harness's data directory, as a process start would.
func (h *harness) open() {
	h.t.Helper()
	h.clk = clock.NewFixture(testkit.Base, false)
	h.metrics = metrics.New()
	svc, err := New(Options{
		Mode: contract.ModeFixture, DataDir: h.dir, FixturesDir: testkit.FixturesDir(),
		Bundle: testkit.Bundle(h.t), Fees: testkit.Fees(h.t), Clock: h.clk, FixtureClock: h.clk,
		ApprovalSecret: h.secret, Metrics: h.metrics,
		Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	if err != nil {
		h.t.Fatalf("start gate: %v", err)
	}
	h.svc = svc
}

// restart closes the gate and starts a new one on the same data directory.
func (h *harness) restart() {
	h.t.Helper()
	if err := h.svc.Close(); err != nil {
		h.t.Fatalf("close: %v", err)
	}
	h.open()
}

func (h *harness) advance(d time.Duration) {
	h.t.Helper()
	if _, e := h.svc.AdvanceClock(h.admin, int64(d/time.Second)); e != nil {
		h.t.Fatalf("advance clock: %v", e)
	}
}

func (h *harness) faults(f venue.Faults) {
	h.t.Helper()
	if _, e := h.svc.SetFaults(h.admin, f); e != nil {
		h.t.Fatalf("set faults: %v", e)
	}
}

// build makes a sealed proposal priced from the gate's current quote. limit
// zero means "at the touch": the ask for a buy, the bid for a sell.
func (h *harness) build(key, side, product string, qty, limit int64, edit ...func(*contract.OrderProposal)) contract.OrderProposal {
	h.t.Helper()
	rec, ok := h.svc.venue.Instrument(key)
	if !ok {
		h.t.Fatalf("no instrument %s", key)
	}
	q, err := h.svc.venue.Quote(key)
	if err != nil {
		// Instruments without a quote still need a syntactically valid reference.
		q = contract.Quote{BidPaise: 10000, AskPaise: 10000, LTPPaise: 10000, ExchangeTS: h.clk.Now(), ReceivedAt: h.clk.Now(), Source: "none"}
	}
	if limit == 0 {
		limit = q.AskPaise
		if side == contract.SideSell {
			limit = q.BidPaise
		}
	}
	h.seq++
	p := testkit.Proposal(testkit.Spec{
		ID: "prop-" + string(rune('a'+h.seq/26)) + string(rune('a'+h.seq%26)), Instrument: rec.Instrument, Quote: q,
		Side: side, Product: product, Quantity: qty, LimitPaise: limit, Now: h.clk.Now(),
	})
	for _, fn := range edit {
		fn(&p)
	}
	if len(edit) > 0 {
		testkit.Seal(&p)
	}
	return p
}

func (h *harness) register(p contract.OrderProposal) ProposalView {
	h.t.Helper()
	v, e := h.svc.Register(h.agent, p)
	if e != nil {
		h.t.Fatalf("register %s: %v", p.ProposalID, e)
	}
	return v
}

// approved registers a proposal that passes policy and approves it.
func (h *harness) approved(p contract.OrderProposal) (ProposalView, string) {
	h.t.Helper()
	v := h.register(p)
	if v.Status != contract.ProposalAwaitingApproval {
		h.t.Fatalf("proposal %s is %s, violations %v", p.ProposalID, v.Status, v.Decision.Violations)
	}
	resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	if e != nil {
		h.t.Fatalf("approve %s: %v", p.ProposalID, e)
	}
	if resp.ApprovalToken == nil {
		h.t.Fatalf("approve %s: no token returned", p.ProposalID)
	}
	return resp.Proposal, *resp.ApprovalToken
}

func (h *harness) execute(p contract.OrderProposal, token string) (contract.PaperExecution, *contract.Error) {
	return h.svc.Execute(h.owner, ExecuteRequest{ProposalID: p.ProposalID, ApprovalToken: token, TermsHash: p.TermsHash})
}

func (h *harness) orders() []venue.Order {
	h.t.Helper()
	o, err := h.svc.venue.Orders()
	if err != nil {
		h.t.Fatalf("orders: %v", err)
	}
	return o
}

func wantCode(t testing.TB, e *contract.Error, code string) {
	t.Helper()
	if e == nil {
		t.Fatalf("expected %s, got success", code)
	}
	if e.Code != code {
		t.Fatalf("expected %s, got %s: %s", code, e.Code, e.Message)
	}
}

func hasViolation(d *contract.PolicyDecision, code string) bool {
	for _, v := range d.Violations {
		if v == code {
			return true
		}
	}
	return false
}

func wantViolation(t testing.TB, d *contract.PolicyDecision, code string) {
	t.Helper()
	if d == nil {
		t.Fatalf("no decision recorded")
	}
	if d.Result != contract.ResultDeny || !hasViolation(d, code) {
		t.Fatalf("expected DENY with %s, got %s %v", code, d.Result, d.Violations)
	}
}

func eventTypes(h *harness, proposalID string) map[string]int {
	out := map[string]int{}
	for _, e := range h.svc.audit.Query(audit.Filter{ProposalID: proposalID}) {
		out[e.Type]++
	}
	return out
}

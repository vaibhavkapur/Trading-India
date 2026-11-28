package gate

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/venue"
)

// --- the approved path -----------------------------------------------------------

func TestApprovedOrderExecutesOnceAndSettles(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	view, token := h.approved(p)
	if view.Status != contract.ProposalApproved {
		t.Fatalf("status %s", view.Status)
	}

	exec, e := h.execute(p, token)
	if e != nil {
		t.Fatalf("execute: %v", e)
	}
	if exec.Outcome != contract.OutcomeAcked || exec.Status != contract.StatusComplete || exec.FilledQuantity != 10 {
		t.Fatalf("execution %+v", exec)
	}
	if exec.Environment != contract.EnvironmentPaper || exec.Mode != contract.ModeFixture {
		t.Fatalf("execution must be labelled as paper: %s %s", exec.Environment, exec.Mode)
	}
	if exec.TermsHash != p.TermsHash || exec.ClientOrderID != "ATP-"+exec.ApprovalID {
		t.Fatalf("execution is not bound to the approved terms: %+v", exec)
	}
	// 10 x Rs 2,450.50 = Rs 24,505.00; synthetic charges are Rs 29.09.
	if exec.AvgFillPricePaise == nil || *exec.AvgFillPricePaise != 245050 || exec.ChargesPaise == nil || *exec.ChargesPaise != 2909 {
		t.Fatalf("fill price or charges wrong: %v %v", exec.AvgFillPricePaise, exec.ChargesPaise)
	}
	funds, _ := h.svc.venue.Funds()
	if want := int64(50000000 - 2450500 - 2909); funds.CashPaise != want {
		t.Fatalf("cash %d, want %d", funds.CashPaise, want)
	}
	if got := h.orders(); len(got) != 1 {
		t.Fatalf("%d orders at the venue, want 1", len(got))
	}
	final, _ := h.svc.Proposal(h.owner, p.ProposalID)
	if final.Status != contract.ProposalSubmitted || len(final.Decisions) != 2 {
		t.Fatalf("final view: %s with %d decisions", final.Status, len(final.Decisions))
	}
	if final.Decisions[1].Stage != contract.StagePreExecution || final.Decisions[1].Result != contract.ResultAllow {
		t.Fatalf("pre-execution decision missing: %+v", final.Decisions[1])
	}
}

func TestSellFromHoldings(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideSell, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	exec, e := h.execute(p, token)
	if e != nil || exec.Status != contract.StatusComplete {
		t.Fatalf("sell: %v %+v", e, exec)
	}
	holdings, _ := h.svc.venue.Holdings()
	for _, hd := range holdings {
		if hd.ISIN == "INE0SYN01018" && hd.Quantity != 30 {
			t.Fatalf("holding %d, want 30", hd.Quantity)
		}
	}
}

func TestStatusTrackingFollowsPartialFills(t *testing.T) {
	h := newHarness(t)
	h.faults(venue.Faults{MaxFillPerMatch: 4})
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	exec, e := h.execute(p, token)
	if e != nil || exec.Status != contract.StatusPartiallyFilled || exec.FilledQuantity != 4 {
		t.Fatalf("first fill: %v %+v", e, exec)
	}
	for _, want := range []int64{8, 10} {
		exec, e = h.svc.Execution(h.owner, exec.ExecutionID)
		if e != nil || exec.FilledQuantity != want {
			t.Fatalf("want filled %d, got %d (%v)", want, exec.FilledQuantity, e)
		}
	}
	if exec.Status != contract.StatusComplete || len(exec.Fills) != 3 || *exec.ChargesPaise != 2909 {
		t.Fatalf("final %+v", exec)
	}
	if got := eventTypes(h, p.ProposalID)["execution.updated"]; got != 2 {
		t.Fatalf("%d execution.updated events, want 2", got)
	}
	if len(h.orders()) != 1 {
		t.Fatal("status reads must not create orders")
	}
}

// --- scenario: the model cannot call order APIs directly ------------------------------

func TestAgentCredentialCannotApproveOrExecute(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)

	_, e := h.svc.Decide(h.agent, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodeScopeDenied)

	// Even holding a genuine token, the agent credential cannot submit.
	_, token := func() (ProposalView, string) {
		resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
		if e != nil {
			t.Fatal(e)
		}
		return resp.Proposal, *resp.ApprovalToken
	}()
	_, e = h.svc.Execute(h.agent, ExecuteRequest{ProposalID: p.ProposalID, ApprovalToken: token, TermsHash: p.TermsHash})
	wantCode(t, e, contract.CodeScopeDenied)

	for _, attempt := range []func() *contract.Error{
		func() *contract.Error { _, e := h.svc.SetKillSwitch(h.agent, false); return e },
		func() *contract.Error { _, e := h.svc.AdvanceClock(h.agent, 60); return e },
		func() *contract.Error { _, e := h.svc.SetFaults(h.agent, venue.Faults{}); return e },
		func() *contract.Error { _, e := h.svc.Reset(h.agent); return e },
	} {
		wantCode(t, attempt(), contract.CodeScopeDenied)
	}

	if len(h.orders()) != 0 {
		t.Fatal("an order reached the venue from the agent credential")
	}
	if got := eventTypes(h, p.ProposalID)["auth.denied"]; got != 2 {
		t.Fatalf("%d auth.denied events for the proposal, want 2", got)
	}
	if h.metrics.Counter("gate_auth_denied_total", "scope", ScopeExecutionSubmit, "kind", KindAgent) != 1 {
		t.Fatal("denied execution attempt was not counted")
	}
}

func TestAgentScopesExcludeEveryWriteBeyondProposing(t *testing.T) {
	scopes := AgentScopes()
	for _, forbidden := range []string{ScopeApprovalGrant, ScopeExecutionSubmit, ScopeKillSwitch, ScopeFixtureAdmin} {
		if scopes[forbidden] {
			t.Fatalf("agent credential carries %s", forbidden)
		}
	}
}

func TestAgentCannotActAsAnotherIdentity(t *testing.T) {
	h := newHarness(t)
	cases := map[string]struct {
		edit func(*contract.OrderProposal)
		code string
	}{
		"other agent":   {func(p *contract.OrderProposal) { p.AgentID = "someone-else" }, contract.CodeAgentMismatch},
		"other account": {func(p *contract.OrderProposal) { p.AccountID = "PAPER-9999" }, contract.CodeAccountMismatch},
		"other user":    {func(p *contract.OrderProposal) { p.PrincipalID = "another-user" }, contract.CodeAccountMismatch},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			_, e := h.svc.Register(h.agent, h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0, tc.edit))
			wantCode(t, e, tc.code)
		})
	}
	if n := len(h.svc.audit.Query(audit.Filter{TypePrefix: "proposal.refused"})); n != len(cases) {
		t.Fatalf("%d refusals audited, want %d", n, len(cases))
	}
}

func TestAgentAuditEventsAreConfinedToTheirNamespace(t *testing.T) {
	h := newHarness(t)
	for _, typ := range []string{"approval.granted", "execution.acknowledged", "policy.evaluated", "agent", "agent.", "Agent.x", "agent.x y"} {
		_, e := h.svc.AppendAgentEvent(h.agent, AgentEvent{CorrelationID: "cor-1", Type: typ, Payload: json.RawMessage(`{}`)})
		wantCode(t, e, contract.CodeEventTypeNotAllowed)
	}
	ev, e := h.svc.AppendAgentEvent(h.agent, AgentEvent{CorrelationID: "cor-1", Type: "agent.tool.called",
		Payload: json.RawMessage(`{"tool":"get_quote","authorization":"Bearer abc","note":"apv1.apr_000001.` + strings.Repeat("a", 64) + `"}`)})
	if e != nil {
		t.Fatal(e)
	}
	if ev.Actor != "atp-agent" {
		t.Fatalf("actor %q must come from the credential", ev.Actor)
	}
	if s := string(ev.Payload); strings.Contains(s, "Bearer") || strings.Contains(s, "apv1.") || !strings.Contains(s, "get_quote") {
		t.Fatalf("payload was not redacted: %s", s)
	}
	_, e = h.svc.AppendAgentEvent(h.owner, AgentEvent{CorrelationID: "cor-1", Type: "agent.x"})
	wantCode(t, e, contract.CodeScopeDenied)
}

// --- scenario: changed price or quantity invalidates approval -----------------------------

func TestChangedTermsInvalidateApproval(t *testing.T) {
	cases := map[string]func(*contract.OrderProposal){
		"quantity": func(p *contract.OrderProposal) { p.Quantity = 20 },
		"price":    func(p *contract.OrderProposal) { lower := *p.LimitPricePaise - 100; p.LimitPricePaise = &lower },
		"product":  func(p *contract.OrderProposal) { p.Product = contract.ProductMIS },
		"side":     func(p *contract.OrderProposal) { p.Side = contract.SideSell },
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t)
			original := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
			_, token := h.approved(original)

			revised := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0, func(p *contract.OrderProposal) {
				change(p)
				id := original.ProposalID
				p.Supersedes = &id
			})
			if revised.TermsHash == original.TermsHash {
				t.Fatal("changed terms produced the same hash")
			}
			view := h.register(revised)
			if view.Status != contract.ProposalAwaitingApproval {
				t.Fatalf("revised proposal is %s %v", view.Status, view.Decision.Violations)
			}

			// The old approval is dead for the old proposal ...
			_, e := h.execute(original, token)
			wantCode(t, e, contract.CodeApprovalRevoked)
			// ... and cannot be carried over to the new one ...
			_, e = h.execute(revised, token)
			wantCode(t, e, contract.CodeApprovalProposalMismatch)
			// ... nor used with the old proposal ID and the new hash.
			_, e = h.svc.Execute(h.owner, ExecuteRequest{ProposalID: original.ProposalID, ApprovalToken: token, TermsHash: revised.TermsHash})
			if e == nil {
				t.Fatal("old approval executed against new terms")
			}
			if len(h.orders()) != 0 {
				t.Fatal("an order was sent on a stale approval")
			}
			old, _ := h.svc.Proposal(h.owner, original.ProposalID)
			if old.Status != contract.ProposalSuperseded || old.SupersededBy != revised.ProposalID || old.Approval.Status != contract.ApprovalRevoked {
				t.Fatalf("old proposal: %s by %q, approval %s", old.Status, old.SupersededBy, old.Approval.Status)
			}

			// The revised terms need, and can get, their own approval.
			resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: revised.ProposalID, TermsHash: revised.TermsHash, Decision: contract.DecisionApprove})
			if e != nil {
				t.Fatal(e)
			}
			exec, e := h.execute(revised, *resp.ApprovalToken)
			if e != nil || exec.TermsHash != revised.TermsHash {
				t.Fatalf("revised execution: %v", e)
			}
			if got := h.orders(); len(got) != 1 || got[0].Quantity != revised.Quantity || got[0].Side != revised.Side {
				t.Fatalf("venue holds %+v", got)
			}
		})
	}
}

func TestProposalIsImmutableUnderItsID(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)
	before := h.svc.audit.Len()

	// Sending the identical proposal again is a no-op.
	again := h.register(p)
	if again.Status != contract.ProposalAwaitingApproval || h.svc.audit.Len() != before {
		t.Fatal("re-registering identical terms must not create records")
	}

	changed := p
	changed.Quantity = 500
	testkit.Seal(&changed)
	_, e := h.svc.Register(h.agent, changed)
	wantCode(t, e, contract.CodeProposalExists)
	stored, _ := h.svc.Proposal(h.owner, p.ProposalID)
	if stored.Proposal.Quantity != 10 {
		t.Fatal("stored terms were overwritten")
	}
}

func TestApproverMustPresentTheTermsTheyReviewed(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)
	other := h.build(bank, contract.SideBuy, contract.ProductCNC, 11, 0)
	_, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: other.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodeTermsHashMismatch)
	if eventTypes(h, p.ProposalID)["approval.refused"] != 1 {
		t.Fatal("refusal was not audited")
	}
}

func TestTamperedStoredTermsAreDetectedAtExecution(t *testing.T) {
	for _, alsoHash := range []bool{false, true} {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		_, token := h.approved(p)

		// Someone edits the stored proposal behind the gate's back. In the
		// second run they also recompute the stored hash to cover their tracks.
		rec := h.svc.st.Proposals[p.ProposalID]
		rec.Proposal.Quantity = 80
		rec.Proposal.NotionalPaise = 80 * *rec.Proposal.LimitPricePaise
		if alsoHash {
			rec.Proposal.TermsHash = contract.ComputeTermsHash(&rec.Proposal)
		}
		for _, hash := range []string{p.TermsHash, rec.Proposal.TermsHash} {
			_, e := h.svc.Execute(h.owner, ExecuteRequest{ProposalID: p.ProposalID, ApprovalToken: token, TermsHash: hash})
			wantCode(t, e, contract.CodeTermsChanged)
		}
		if len(h.orders()) != 0 {
			t.Fatal("tampered terms reached the venue")
		}
	}
}

func TestTamperedStateFileIsDetectedAfterRestart(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	if err := h.svc.Close(); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(h.dir, "state.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	edited := strings.Replace(string(raw), `"quantity":10`, `"quantity":90`, 1)
	if edited == string(raw) {
		t.Fatal("test did not find the quantity to edit")
	}
	if err := os.WriteFile(path, []byte(edited), 0o600); err != nil {
		t.Fatal(err)
	}
	h.open()
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeTermsChanged)
	if len(h.orders()) != 0 {
		t.Fatal("tampered terms reached the venue")
	}
}

// --- scenario: stale quotes and risk failures block ------------------------------------------

func TestStaleQuoteBlocksBeforeApproval(t *testing.T) {
	h := newHarness(t)
	h.faults(venue.Faults{FreezeQuotes: true})
	h.advance(6 * time.Second) // policy allows 5s
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	view := h.register(p)
	if view.Status != contract.ProposalPolicyDenied {
		t.Fatalf("status %s", view.Status)
	}
	wantViolation(t, view.Decision, "QUOTE_FRESH")
	if view.Decision.QuoteAgeMs == nil || *view.Decision.QuoteAgeMs != 6400 {
		t.Fatalf("quote age %v, want 6400ms", view.Decision.QuoteAgeMs)
	}
	_, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodePolicyNotPassed)
}

func TestQuoteFreshnessBoundary(t *testing.T) {
	// The fixture feed runs 400ms behind the clock, so freezing it and moving
	// the clock by 4s gives an age of 4.4s (allowed) and 5s gives 5.4s (not).
	for _, tc := range []struct {
		advance time.Duration
		allowed bool
	}{{4 * time.Second, true}, {5 * time.Second, false}} {
		h := newHarness(t)
		h.faults(venue.Faults{FreezeQuotes: true})
		h.advance(tc.advance)
		view := h.register(h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0))
		if got := view.Status == contract.ProposalAwaitingApproval; got != tc.allowed {
			t.Fatalf("after %s: allowed=%v, want %v (%v)", tc.advance, got, tc.allowed, view.Decision.Violations)
		}
	}
}

func TestStaleQuoteBlocksAtExecutionAndApprovalSurvives(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)

	h.faults(venue.Faults{FreezeQuotes: true})
	h.advance(10 * time.Second)
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodePolicyDenied)
	if got, _ := e.Details["violations"].([]string); len(got) != 1 || got[0] != "QUOTE_FRESH" {
		t.Fatalf("violations %v", e.Details["violations"])
	}
	if len(h.orders()) != 0 {
		t.Fatal("order sent on a stale quote")
	}
	view, _ := h.svc.Proposal(h.owner, p.ProposalID)
	if view.Approval.Status != contract.ApprovalIssued || view.Status != contract.ProposalApproved {
		t.Fatalf("a blocked attempt must not spend the approval: %s / %s", view.Approval.Status, view.Status)
	}
	wantViolation(t, view.Decision, "QUOTE_FRESH")

	// Once the feed recovers, the same approval still works, once.
	h.faults(venue.Faults{})
	if _, e := h.execute(p, token); e != nil {
		t.Fatalf("execute after recovery: %v", e)
	}
	if len(h.orders()) != 1 {
		t.Fatal("expected exactly one order")
	}
}

func TestMissingDataFailsClosed(t *testing.T) {
	for name, tc := range map[string]struct {
		faults    venue.Faults
		violation string
	}{
		"quotes down":    {venue.Faults{QuotesUnavailable: true}, "QUOTE_AVAILABLE"},
		"portfolio down": {venue.Faults{PortfolioUnavailable: true}, "PORTFOLIO_AVAILABLE"},
	} {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t)
			p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
			_, token := h.approved(p)
			h.faults(tc.faults)

			_, e := h.execute(p, token)
			wantCode(t, e, contract.CodePolicyDenied)
			view, _ := h.svc.Proposal(h.owner, p.ProposalID)
			wantViolation(t, view.Decision, tc.violation)

			h.advance(2 * time.Second)
			fresh := h.build("NSE:MERUSTEEL", contract.SideBuy, contract.ProductCNC, 10, 0)
			wantViolation(t, h.register(fresh).Decision, tc.violation)
			h.faults(venue.Faults{})
			if len(h.orders()) != 0 {
				t.Fatal("order sent without data")
			}
		})
	}
}

func TestRiskAndConventionFailuresBlock(t *testing.T) {
	type tc struct {
		key, side, product string
		qty, limit         int64
		edit               func(*contract.OrderProposal)
		prepare            func(*harness)
		violations         []string
		atLeast            bool // other checks may fail too
	}
	cases := map[string]tc{
		"quantity above limit":     {key: "NSE:MERUPOWER", side: "BUY", product: "CNC", qty: 5001, violations: []string{"MAX_ORDER_QUANTITY", "MAX_ORDER_NOTIONAL"}},
		"order value above limit":  {key: "NSE:MERUMOTORS", side: "BUY", product: "CNC", qty: 203, violations: []string{"MAX_ORDER_NOTIONAL"}},
		"selling more than held":   {key: bank, side: "SELL", product: "CNC", qty: 41, violations: []string{"SUFFICIENT_HOLDINGS"}},
		"selling what is not held": {key: "NSE:MERUSTEEL", side: "SELL", product: "MIS", qty: 1, violations: []string{"SUFFICIENT_HOLDINGS"}},
		"limit far from market":    {key: bank, side: "BUY", product: "CNC", qty: 10, limit: 253000, violations: []string{"LIMIT_NEAR_MARKET"}},
		"limit off tick":           {key: bank, side: "BUY", product: "CNC", qty: 10, limit: 245051, violations: []string{"PRICE_ON_TICK"}},
		"limit outside circuit":    {key: bank, side: "BUY", product: "CNC", qty: 10, limit: 270000, violations: []string{"PRICE_WITHIN_CIRCUIT", "LIMIT_NEAR_MARKET"}},
		"instrument not tradable":  {key: "NSE:GANGAFIN", side: "BUY", product: "CNC", qty: 10, limit: 10000, violations: []string{"INSTRUMENT_TRADABLE", "QUOTE_AVAILABLE"}},
		"derivative segment":       {key: "NFO:MERUBANK26DECFUT", side: "BUY", product: "MIS", qty: 550, atLeast: true, violations: []string{"EXCHANGE_PERMITTED", "SEGMENT_PERMITTED", "CHARGES_ESTIMATED", "MAX_ORDER_NOTIONAL"}},
		"derivative lot size":      {key: "NFO:MERUBANK26DECFUT", side: "BUY", product: "MIS", qty: 100, atLeast: true, violations: []string{"QUANTITY_LOT_MULTIPLE", "SEGMENT_PERMITTED"}},
		"carry-forward product":    {key: bank, side: "BUY", product: "NRML", qty: 10, violations: []string{"PRODUCT_PERMITTED", "CHARGES_ESTIMATED"}},
		"market order": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"ORDER_TYPE_PERMITTED"}, edit: func(p *contract.OrderProposal) {
			p.OrderType, p.LimitPricePaise, p.NotionalPaise = contract.OrderTypeMarket, nil, 10*p.ReferenceQuote.AskPaise
		}},
		"IOC validity": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"VALIDITY_PERMITTED"}, edit: func(p *contract.OrderProposal) { p.Validity = contract.ValidityIOC }},
		"unknown instrument": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"INSTRUMENT_KNOWN", "QUOTE_AVAILABLE"}, edit: func(p *contract.OrderProposal) {
			p.Instrument.Symbol, p.Instrument.InstrumentKey = "NOSUCH", "NSE:NOSUCH"
		}},
		"agent misstates lot size": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"INSTRUMENT_MATCHES_MASTER"}, edit: func(p *contract.OrderProposal) { p.Instrument.LotSize = 10 }},
		"agent misstates ISIN":     {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"INSTRUMENT_MATCHES_MASTER"}, edit: func(p *contract.OrderProposal) { isin := "INE0SYN05019"; p.Instrument.ISIN = &isin }},
		"agent misstates name":     {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"INSTRUMENT_MATCHES_MASTER"}, edit: func(p *contract.OrderProposal) { p.Instrument.Name = "A Safer Sounding Fund" }},
		"proposal valid too long":  {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"PROPOSAL_TTL_WITHIN_LIMIT"}, edit: func(p *contract.OrderProposal) { p.ExpiresAt = p.CreatedAt.Add(time.Hour) }},
		"proposal from the future": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"PROPOSAL_CLOCK_SKEW"}, edit: func(p *contract.OrderProposal) {
			p.CreatedAt = p.CreatedAt.Add(time.Minute)
			p.ExpiresAt = p.CreatedAt.Add(time.Minute)
		}},
		"priced from an old quote":  {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"REFERENCE_PRICE_DRIFT"}, edit: func(p *contract.OrderProposal) { p.ReferenceQuote.LTPPaise = 240000 }},
		"proposal for another mode": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"MODE_PERMITTED"}, edit: func(p *contract.OrderProposal) { p.Mode = contract.ModeSandbox }},
		"kill switch":               {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"KILL_SWITCH_OFF"}, prepare: func(h *harness) { mustOK(h.t, second(h.svc.SetKillSwitch(h.owner, true))) }},
		"after the close":           {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"MARKET_SESSION_OPEN"}, prepare: func(h *harness) { h.advance(5 * time.Hour) }},
		"weekend":                   {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"MARKET_SESSION_OPEN"}, prepare: func(h *harness) { h.advance(24 * time.Hour) }},
		"configured holiday": {key: bank, side: "BUY", product: "CNC", qty: 10, violations: []string{"MARKET_SESSION_OPEN"}, prepare: func(h *harness) {
			for week := 0; week < 4; week++ { // Friday 25 December 2026
				h.advance(7 * 24 * time.Hour)
			}
		}},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t)
			if c.prepare != nil {
				c.prepare(h)
			}
			var edits []func(*contract.OrderProposal)
			if c.edit != nil {
				edits = append(edits, c.edit)
			}
			p := h.build(c.key, c.side, c.product, c.qty, c.limit, edits...)
			view := h.register(p)
			if view.Status != contract.ProposalPolicyDenied {
				t.Fatalf("status %s; the proposal should have been denied", view.Status)
			}
			for _, v := range c.violations {
				wantViolation(t, view.Decision, v)
			}
			if !c.atLeast && len(view.Decision.Violations) != len(c.violations) {
				t.Fatalf("violations %v, want exactly %v", view.Decision.Violations, c.violations)
			}
			_, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
			wantCode(t, e, contract.CodePolicyNotPassed)
			if len(h.orders()) != 0 {
				t.Fatal("a denied proposal produced an order")
			}
		})
	}
}

func second[T any](_ T, e *contract.Error) *contract.Error { return e }

func mustOK(t testing.TB, e *contract.Error) {
	t.Helper()
	if e != nil {
		t.Fatal(e)
	}
}

func TestFundsAndDailyLimitAccumulateAcrossOrders(t *testing.T) {
	h := newHarness(t)
	// Three purchases of about Rs 1.9 lakh each against Rs 5 lakh of cash and
	// a Rs 5 lakh daily limit: the third must fail on both.
	for i, key := range []string{"NSE:MERUSTEEL", "NSE:MERUMOTORS", "NSE:ARAVALICEM"} {
		q, err := h.svc.venue.Quote(key)
		if err != nil {
			t.Fatal(err)
		}
		qty := 19000000 / q.AskPaise
		p := h.build(key, contract.SideBuy, contract.ProductCNC, qty, 0)
		if i < 2 {
			_, token := h.approved(p)
			if _, e := h.execute(p, token); e != nil {
				t.Fatalf("order %d: %v", i, e)
			}
			h.advance(2 * time.Second)
			continue
		}
		view := h.register(p)
		wantViolation(t, view.Decision, "SUFFICIENT_FUNDS")
		wantViolation(t, view.Decision, "MAX_DAILY_NOTIONAL")
	}
	if len(h.orders()) != 2 {
		t.Fatalf("%d orders, want 2", len(h.orders()))
	}
}

func TestPositionLimitCountsExistingHoldings(t *testing.T) {
	h := newHarness(t)
	// 40 shares are held. Buying 60 keeps the position under Rs 3 lakh;
	// buying 30 more would take it over.
	first := h.build(bank, contract.SideBuy, contract.ProductCNC, 60, 0)
	_, token := h.approved(first)
	mustOK(t, second(h.execute(first, token)))
	h.advance(2 * time.Second)
	view := h.register(h.build(bank, contract.SideBuy, contract.ProductCNC, 30, 0))
	wantViolation(t, view.Decision, "MAX_POSITION_NOTIONAL")
	if len(view.Decision.Violations) != 1 {
		t.Fatalf("violations %v", view.Decision.Violations)
	}
	// The same ISIN on the other exchange counts towards the same position.
	h.advance(2 * time.Second)
	view = h.register(h.build("BSE:MERUBANK", contract.SideBuy, contract.ProductCNC, 30, 0))
	wantViolation(t, view.Decision, "MAX_POSITION_NOTIONAL")
}

func TestRiskIsRecheckedAtExecution(t *testing.T) {
	t.Run("price moved after approval", func(t *testing.T) {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		_, token := h.approved(p)
		h.faults(venue.Faults{PriceShiftBps: 100}) // policy tolerates 50bps
		_, e := h.execute(p, token)
		wantCode(t, e, contract.CodePolicyDenied)
		view, _ := h.svc.Proposal(h.owner, p.ProposalID)
		wantViolation(t, view.Decision, "REFERENCE_PRICE_DRIFT")
	})
	t.Run("kill switch after approval", func(t *testing.T) {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		_, token := h.approved(p)
		mustOK(t, second(h.svc.SetKillSwitch(h.admin, true)))
		_, e := h.execute(p, token)
		wantCode(t, e, contract.CodePolicyDenied)
		view, _ := h.svc.Proposal(h.owner, p.ProposalID)
		wantViolation(t, view.Decision, "KILL_SWITCH_OFF")
	})
	t.Run("holdings sold after approval", func(t *testing.T) {
		h := newHarness(t)
		first := h.build(bank, contract.SideSell, contract.ProductCNC, 30, 0)
		_, token1 := h.approved(first)
		h.advance(61 * time.Second) // outside the duplicate window and rate limit
		second := h.build(bank, contract.SideSell, contract.ProductCNC, 20, 0)
		_, token2 := h.approved(second)
		if _, e := h.execute(second, token2); e != nil {
			t.Fatal(e)
		}
		h.advance(2 * time.Second)
		// 40 held, 20 sold: 30 can no longer be sold.
		_, e := h.execute(first, token1)
		wantCode(t, e, contract.CodePolicyDenied)
		view, _ := h.svc.Proposal(h.owner, first.ProposalID)
		wantViolation(t, view.Decision, "SUFFICIENT_HOLDINGS")
	})
	t.Run("order rate", func(t *testing.T) {
		h := newHarness(t)
		a := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		b := h.build("NSE:MERUSTEEL", contract.SideBuy, contract.ProductCNC, 10, 0)
		_, tokenA := h.approved(a)
		_, tokenB := h.approved(b)
		if _, e := h.execute(a, tokenA); e != nil {
			t.Fatal(e)
		}
		_, e := h.execute(b, tokenB) // same instant
		wantCode(t, e, contract.CodePolicyDenied)
		view, _ := h.svc.Proposal(h.owner, b.ProposalID)
		wantViolation(t, view.Decision, "ORDER_RATE_PER_SECOND")
		h.advance(time.Second)
		if _, e := h.execute(b, tokenB); e != nil {
			t.Fatalf("after one second: %v", e)
		}
	})
}

func TestDuplicateProposalIsBlockedWithinTheWindow(t *testing.T) {
	h := newHarness(t)
	h.register(h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0))
	h.advance(30 * time.Second)
	dup := h.register(h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0))
	wantViolation(t, dup.Decision, "NO_DUPLICATE_PROPOSAL")
	h.advance(31 * time.Second)
	later := h.register(h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0))
	if later.Status != contract.ProposalAwaitingApproval {
		t.Fatalf("outside the window the proposal should pass: %v", later.Decision.Violations)
	}
}

// --- scenario: duplicate approval cannot submit twice ------------------------------------------

func TestApprovalIsOneUse(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	first, e := h.execute(p, token)
	if e != nil {
		t.Fatal(e)
	}
	for i := 0; i < 3; i++ {
		h.advance(2 * time.Second)
		_, e := h.execute(p, token)
		wantCode(t, e, contract.CodeApprovalConsumed)
		if e.Details["execution_id"] != first.ExecutionID {
			t.Fatalf("replay refusal should name the original execution, got %v", e.Details)
		}
	}
	if len(h.orders()) != 1 {
		t.Fatalf("%d orders, want 1", len(h.orders()))
	}
	if h.metrics.Counter("gate_approval_replays_blocked_total") != 3 {
		t.Fatal("replays were not counted")
	}
	if got := eventTypes(h, p.ProposalID); got["approval.consumed"] != 1 || got["execution.refused"] != 3 {
		t.Fatalf("audit: %v", got)
	}
	// A proposal that was submitted cannot be approved again either.
	_, e = h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodeAlreadyDecided)
}

func TestConcurrentRedemptionsProduceOneOrder(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)

	const racers = 32
	var wg sync.WaitGroup
	results := make([]*contract.Error, racers)
	start := make(chan struct{})
	for i := 0; i < racers; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			<-start
			_, results[i] = h.execute(p, token)
		}(i)
	}
	close(start)
	wg.Wait()

	won := 0
	for _, e := range results {
		if e == nil {
			won++
			continue
		}
		wantCode(t, e, contract.CodeApprovalConsumed)
	}
	if won != 1 || len(h.orders()) != 1 {
		t.Fatalf("%d winners and %d orders; want exactly one of each", won, len(h.orders()))
	}
}

func TestHealthReportsTheSameAuditHeadAsAFullVerification(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	if _, e := h.execute(p, token); e != nil {
		t.Fatal(e)
	}
	full, e := h.svc.AuditVerify(h.owner)
	mustOK(t, e)
	got := h.svc.Health().Audit
	if !got.OK || got.Events == 0 || got.Events != full.Events || got.HeadHash == "" || got.HeadHash != full.HeadHash {
		t.Fatalf("health audit %+v, full verification %+v", got, full)
	}
	h.restart()
	if again := h.svc.Health().Audit; again.Events != full.Events || again.HeadHash != full.HeadHash {
		t.Fatalf("after restart health audit %+v, want %+v", again, full)
	}
}

func TestConsumedApprovalSurvivesRestart(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	if _, e := h.execute(p, token); e != nil {
		t.Fatal(e)
	}
	h.restart()
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeApprovalConsumed)
	if len(h.orders()) != 1 {
		t.Fatalf("%d orders after restart, want 1", len(h.orders()))
	}
	funds, _ := h.svc.venue.Funds()
	if funds.CashPaise != 50000000-2450500-2909 {
		t.Fatalf("paper account was not restored: %d", funds.CashPaise)
	}
}

func TestUnusedApprovalSurvivesRestartAndStillWorksOnce(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	h.restart()
	if _, e := h.execute(p, token); e != nil {
		t.Fatalf("execute after restart: %v", e)
	}
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeApprovalConsumed)
}

func TestCrashAfterConsumptionNeverSendsASecondOrder(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)

	// The process dies after the approval is spent and before the order goes out.
	h.svc.beforeDispatch = func() error { return errors.New("simulated crash") }
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeInternal)
	h.restart()

	// The safe failure: no order, and the approval is gone. Retrying cannot
	// send it; the user must approve again.
	_, e = h.execute(p, token)
	wantCode(t, e, contract.CodeApprovalConsumed)
	if len(h.orders()) != 0 {
		t.Fatal("an order exists although dispatch never ran")
	}
	view, _ := h.svc.Proposal(h.owner, p.ProposalID)
	if view.Execution == nil || view.Execution.Status != contract.StatusSubmitting {
		t.Fatalf("the interrupted execution should be on record as SUBMITTING: %+v", view.Execution)
	}
	settled, e := h.svc.Execution(h.owner, view.Execution.ExecutionID)
	if e != nil || settled.Outcome != contract.OutcomeNotPlaced {
		t.Fatalf("status read should settle it as NOT_PLACED: %v %+v", e, settled)
	}
}

func TestAmbiguousSubmitIsSettledByReadingNotResending(t *testing.T) {
	cases := map[string]struct {
		fault       string
		wantOutcome string
		wantOrders  int
	}{
		"acknowledgement lost": {venue.FaultTimeoutAfterAccept, contract.OutcomeAcked, 1},
		"request lost":         {venue.FaultTimeoutBeforeAccept, contract.OutcomeNotPlaced, 0},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t)
			p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
			_, token := h.approved(p)
			h.faults(venue.Faults{SubmitFault: tc.fault, StatusUnavailable: true})

			exec, e := h.execute(p, token)
			if e != nil || exec.Outcome != contract.OutcomeUnknown || exec.Status != contract.StatusUnknown {
				t.Fatalf("want UNKNOWN, got %v %+v", e, exec)
			}
			// Retrying the write is refused: the approval is spent.
			_, e = h.execute(p, token)
			wantCode(t, e, contract.CodeApprovalConsumed)

			// While the status feed is down the outcome stays unknown.
			still, _ := h.svc.Execution(h.owner, exec.ExecutionID)
			if still.Outcome != contract.OutcomeUnknown {
				t.Fatalf("outcome must not be guessed: %s", still.Outcome)
			}

			h.faults(venue.Faults{})
			settled, e := h.svc.Execution(h.owner, exec.ExecutionID)
			if e != nil || settled.Outcome != tc.wantOutcome {
				t.Fatalf("want %s, got %v %+v", tc.wantOutcome, e, settled)
			}
			if len(h.orders()) != tc.wantOrders {
				t.Fatalf("%d orders, want %d", len(h.orders()), tc.wantOrders)
			}
			if eventTypes(h, p.ProposalID)["execution.reconciled"] != 1 {
				t.Fatal("reconciliation was not audited")
			}
		})
	}
}

func TestVenueRejectAndRefusalAreRecorded(t *testing.T) {
	for fault, want := range map[string]string{
		venue.FaultReject:      contract.OutcomeRejected,
		venue.FaultUnavailable: contract.OutcomeNotPlaced,
	} {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		_, token := h.approved(p)
		h.faults(venue.Faults{SubmitFault: fault})
		exec, e := h.execute(p, token)
		if e != nil || exec.Outcome != want || exec.FilledQuantity != 0 {
			t.Fatalf("%s: %v %+v", fault, e, exec)
		}
		h.faults(venue.Faults{})
		_, e = h.execute(p, token)
		wantCode(t, e, contract.CodeApprovalConsumed)
	}
}

// --- approval lifetime and authenticity -------------------------------------------------------------

func TestApprovalAndProposalExpire(t *testing.T) {
	t.Run("approval", func(t *testing.T) {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		_, token := h.approved(p)
		h.advance(119 * time.Second)
		h.advance(time.Second) // 120s: expired exactly at the boundary
		_, e := h.execute(p, token)
		wantCode(t, e, contract.CodeApprovalExpired)
	})
	t.Run("proposal", func(t *testing.T) {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		h.register(p)
		h.advance(5 * time.Minute)
		view, _ := h.svc.Proposal(h.owner, p.ProposalID)
		if view.Status != contract.ProposalExpired {
			t.Fatalf("status %s", view.Status)
		}
		_, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
		wantCode(t, e, contract.CodeProposalExpired)
	})
	t.Run("approval never outlives the proposal", func(t *testing.T) {
		h := newHarness(t)
		p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
		h.register(p)
		h.advance(4 * time.Minute)
		resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
		if e != nil {
			t.Fatal(e)
		}
		if !resp.Approval.ExpiresAt.Equal(p.ExpiresAt) {
			t.Fatalf("approval expires %s, proposal %s", resp.Approval.ExpiresAt, p.ExpiresAt)
		}
	})
}

func TestForgedAndMisusedTokensAreRefused(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	h.advance(61 * time.Second)
	other := h.build("NSE:MERUSTEEL", contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(other)

	parts := strings.Split(token, ".")
	flipped := "0"
	if parts[2][0] == '0' {
		flipped = "1"
	}
	for name, bad := range map[string]string{
		"empty":            "",
		"garbage":          "not-a-token",
		"wrong mac":        parts[0] + "." + parts[1] + "." + flipped + parts[2][1:],
		"unknown approval": parts[0] + ".apr_999999." + parts[2],
		"zero mac":         parts[0] + "." + parts[1] + "." + strings.Repeat("0", 64),
	} {
		_, e := h.execute(p, bad)
		if e == nil || e.Code != contract.CodeApprovalInvalid {
			t.Fatalf("%s: expected APPROVAL_INVALID, got %v", name, e)
		}
	}
	// A genuine token for one proposal does not open another.
	_, e := h.execute(other, token)
	wantCode(t, e, contract.CodeApprovalProposalMismatch)
	if len(h.orders()) != 0 {
		t.Fatal("a bad token produced an order")
	}
}

func TestTokenFromAnotherSigningKeyIsRefused(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	if err := h.svc.Close(); err != nil {
		t.Fatal(err)
	}
	h.secret = []byte("a-different-signing-key-entirely") // pragma: allowlist secret
	h.open()
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeApprovalInvalid)
}

func TestRejectionIsFinalAndYieldsNoToken(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)
	resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionReject})
	if e != nil || resp.ApprovalToken != nil || resp.Proposal.Status != contract.ProposalRejected {
		t.Fatalf("reject: %v %+v", e, resp)
	}
	_, e = h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodeAlreadyDecided)
}

func TestOnlyTheAccountOwnerDecides(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)
	stranger := Principal{ID: "other-user", Kind: KindHuman, UserID: "other-user", AccountID: "PAPER-0002", Scopes: ApproverScopes()}
	_, e := h.svc.Decide(stranger, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
	wantCode(t, e, contract.CodeApproverMismatch)

	_, token := func() (ProposalView, string) {
		resp, e := h.svc.Decide(h.owner, DecideRequest{ProposalID: p.ProposalID, TermsHash: p.TermsHash, Decision: contract.DecisionApprove})
		mustOK(t, e)
		return resp.Proposal, *resp.ApprovalToken
	}()
	_, e = h.svc.Execute(stranger, ExecuteRequest{ProposalID: p.ProposalID, ApprovalToken: token, TermsHash: p.TermsHash})
	wantCode(t, e, contract.CodeApproverMismatch)
	if len(h.orders()) != 0 {
		t.Fatal("a stranger's request produced an order")
	}
}

// --- structural validation ---------------------------------------------------------------------------

func TestMalformedProposalsAreRefused(t *testing.T) {
	h := newHarness(t)
	cases := map[string]struct {
		edit func(*contract.OrderProposal)
		code string
	}{
		"wrong schema version":    {func(p *contract.OrderProposal) { p.SchemaVersion = "9.9" }, contract.CodeSchemaUnsupported},
		"notional understated":    {func(p *contract.OrderProposal) { p.NotionalPaise = 1 }, contract.CodeNotionalMismatch},
		"evidence swapped":        {func(p *contract.OrderProposal) { p.Evidence = json.RawMessage(`{"summary":"different"}`) }, contract.CodeEvidenceDigest},
		"terms hash stale":        {func(p *contract.OrderProposal) { p.Quantity = 11; p.NotionalPaise = 11 * *p.LimitPricePaise }, contract.CodeTermsHashMismatch},
		"zero quantity":           {func(p *contract.OrderProposal) { p.Quantity = 0 }, contract.CodeInvalidField},
		"negative quantity":       {func(p *contract.OrderProposal) { p.Quantity = -5 }, contract.CodeInvalidField},
		"key and symbol disagree": {func(p *contract.OrderProposal) { p.Instrument.InstrumentKey = "NSE:MERUSTEEL" }, contract.CodeInvalidField},
		"newline in an id":        {func(p *contract.OrderProposal) { p.IntentID = "x\nquantity=1" }, contract.CodeInvalidField},
		"unknown side":            {func(p *contract.OrderProposal) { p.Side = "SHORT" }, contract.CodeInvalidField},
		"no evidence":             {func(p *contract.OrderProposal) { p.Evidence = nil }, contract.CodeInvalidField},
		"expiry before creation":  {func(p *contract.OrderProposal) { p.ExpiresAt = p.CreatedAt }, contract.CodeInvalidField},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
			tc.edit(&p) // not re-sealed: this is what a faulty or hostile client sends
			_, e := h.svc.Register(h.agent, p)
			wantCode(t, e, tc.code)
		})
	}
	if list, _ := h.svc.Proposals(h.owner); len(list) != 0 {
		t.Fatalf("%d malformed proposals were stored", len(list))
	}
}

// --- scenario: audit reconstructs the decision --------------------------------------------------------

func TestAuditReconstructsTheDecision(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	for _, ev := range []AgentEvent{
		{CorrelationID: p.CorrelationID, Type: "agent.intent.received", Payload: json.RawMessage(`{"text":"buy 10 MERUBANK on NSE"}`)},
		{CorrelationID: p.CorrelationID, Type: "agent.tool.called", Payload: json.RawMessage(`{"tool":"get_quote"}`)},
	} {
		if _, e := h.svc.AppendAgentEvent(h.agent, ev); e != nil {
			t.Fatal(e)
		}
	}
	_, token := h.approved(p)
	h.faults(venue.Faults{FreezeQuotes: true})
	h.advance(10 * time.Second)
	_, e := h.execute(p, token) // blocked once on a stale quote
	wantCode(t, e, contract.CodePolicyDenied)
	h.faults(venue.Faults{})
	exec, e := h.execute(p, token)
	mustOK(t, e)

	// Restart, so the reconstruction demonstrably comes from the files on disk.
	h.restart()
	r, e := h.svc.Reconstruct(h.owner, p.ProposalID)
	mustOK(t, e)
	if !r.Complete {
		t.Fatalf("reconstruction incomplete: %v", r.Gaps)
	}
	if !r.Chain.OK || !r.EvidenceDigestMatches || !r.TermsHashMatches {
		t.Fatalf("integrity flags: %+v", r)
	}
	if string(r.Proposal.Evidence) != string(p.Evidence) || r.Proposal.TermsHash != p.TermsHash {
		t.Fatal("the audit log did not preserve the proposal and its evidence exactly")
	}
	if !strings.Contains(string(r.Intent), "buy 10 MERUBANK") {
		t.Fatalf("intent not recovered: %s", r.Intent)
	}
	wantStages := []string{contract.StagePreApproval, contract.StagePreExecution, contract.StagePreExecution}
	wantResults := []string{contract.ResultAllow, contract.ResultDeny, contract.ResultAllow}
	if len(r.Decisions) != 3 {
		t.Fatalf("%d decisions, want 3", len(r.Decisions))
	}
	for i, d := range r.Decisions {
		if d.Decision.Stage != wantStages[i] || d.Decision.Result != wantResults[i] {
			t.Fatalf("decision %d is %s %s", i, d.Decision.Stage, d.Decision.Result)
		}
		if !d.ReplayAvailable || !d.ReplayMatches {
			t.Fatalf("decision %d is not reproduced by its recorded inputs", i)
		}
	}
	if r.Approval == nil || r.Approval.ApproverID != "demo-user" || r.Approval.TermsHash != p.TermsHash || !r.ApprovalConsumed {
		t.Fatalf("approval not recovered: %+v", r.Approval)
	}
	if r.Execution == nil || r.Execution.ExecutionID != exec.ExecutionID || r.Execution.FilledQuantity != 10 {
		t.Fatalf("execution not recovered: %+v", r.Execution)
	}
	if len(r.Refusals) != 1 || r.Refusals[0].Type != "execution.refused" {
		t.Fatalf("refusals: %+v", r.Refusals)
	}
	var order []string
	for _, ev := range r.Timeline {
		order = append(order, ev.Type)
	}
	want := "agent.intent.received agent.tool.called proposal.registered policy.evaluated approval.granted " +
		"policy.evaluated execution.refused policy.evaluated approval.consumed execution.acknowledged"
	if got := strings.Join(order, " "); got != want {
		t.Fatalf("timeline:\n got %s\nwant %s", got, want)
	}
	for _, ev := range r.Timeline {
		if strings.Contains(string(ev.Payload), token) || strings.Contains(string(ev.Payload), "apv1.") {
			t.Fatalf("the approval token leaked into audit event %s", ev.Type)
		}
	}
}

func TestReconstructionFlagsADecisionItCannotReproduce(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	h.register(p)
	r, e := h.svc.Reconstruct(h.owner, p.ProposalID)
	mustOK(t, e)
	if r.Complete || len(r.Gaps) != 1 || !strings.Contains(r.Gaps[0], "agent.intent.received") {
		t.Fatalf("a proposal with no recorded intent must be reported incomplete: %v", r.Gaps)
	}
	_, e = h.svc.Reconstruct(h.owner, "prop-nope")
	wantCode(t, e, contract.CodeNotFound)
}

func TestAuditTamperingClosesTheGate(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)

	path := filepath.Join(h.dir, "audit.jsonl")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	// Rewrite history: make the recorded proposal look like 1 share.
	edited := strings.Replace(string(raw), `"quantity":10`, `"quantity":1`, 1)
	if edited == string(raw) {
		t.Fatal("test did not find the text to edit")
	}
	if err := os.WriteFile(path, []byte(edited), 0o600); err != nil {
		t.Fatal(err)
	}

	res, e := h.svc.AuditVerify(h.owner)
	mustOK(t, e)
	if res.OK || res.FirstBadSeq == nil || *res.FirstBadSeq != 1 {
		t.Fatalf("tampering not located: %+v", res)
	}
	// From here on the gate refuses every write, including the approved order.
	_, e = h.execute(p, token)
	wantCode(t, e, contract.CodeAuditChainBroken)
	_, e = h.svc.Register(h.agent, h.build("NSE:MERUSTEEL", contract.SideBuy, contract.ProductCNC, 10, 0))
	wantCode(t, e, contract.CodeAuditChainBroken)
	if health := h.svc.Health(); health.Status != "degraded" {
		t.Fatalf("health %s", health.Status)
	}
	if len(h.orders()) != 0 {
		t.Fatal("an order was sent with a broken audit chain")
	}
	// It stays closed across a restart, and reads still work for diagnosis.
	h.restart()
	_, e = h.execute(p, token)
	wantCode(t, e, contract.CodeAuditChainBroken)
	if _, e := h.svc.Proposal(h.owner, p.ProposalID); e != nil {
		t.Fatalf("reads should still work: %v", e)
	}
	// The kill switch can still be engaged.
	if _, e := h.svc.SetKillSwitch(h.owner, true); e != nil {
		t.Fatalf("kill switch must work when degraded: %v", e)
	}
}

func TestTruncatedAuditLogIsDetectedAtStart(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	mustOK(t, second(h.execute(p, token)))
	if err := h.svc.Close(); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(h.dir, "audit.jsonl")
	raw, _ := os.ReadFile(path)
	lines := strings.SplitAfter(strings.TrimRight(string(raw), "\n"), "\n")
	// Drop the last event: the chain that remains is internally valid.
	if err := os.WriteFile(path, []byte(strings.Join(lines[:len(lines)-1], "")), 0o600); err != nil {
		t.Fatal(err)
	}
	h.open()
	if health := h.svc.Health(); health.Status != "degraded" || !strings.Contains(health.DegradedReason, "truncated") {
		t.Fatalf("truncation not detected: %+v", health)
	}
	_, e := h.svc.Register(h.agent, h.build("NSE:MERUSTEEL", contract.SideBuy, contract.ProductCNC, 10, 0))
	wantCode(t, e, contract.CodeAuditChainBroken)
}

func TestUnwritableStateClosesTheGateBeforeAnyOrder(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	// Point the store at a path that cannot be written.
	h.svc.statePath = filepath.Join(h.dir, "missing-dir", "state.json")
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeStatePersist)
	if len(h.orders()) != 0 {
		t.Fatal("an order was sent although the consumed approval could not be saved")
	}
	_, e = h.execute(p, token)
	wantCode(t, e, contract.CodeStatePersist)
}

// --- fixture controls -----------------------------------------------------------------------------------

func TestResetRestoresTheFixtureWorldAndKeepsTheAudit(t *testing.T) {
	h := newHarness(t)
	p := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	_, token := h.approved(p)
	mustOK(t, second(h.execute(p, token)))
	h.advance(time.Hour)
	events := h.svc.audit.Len()

	mustOK(t, second(h.svc.Reset(h.admin)))
	if !h.svc.Now().Equal(h.clk.Now()) || h.clk.Offset() != 0 {
		t.Fatal("clock was not reset")
	}
	if list, _ := h.svc.Proposals(h.owner); len(list) != 0 || len(h.orders()) != 0 {
		t.Fatal("state was not cleared")
	}
	funds, _ := h.svc.venue.Funds()
	if funds.CashPaise != 50000000 {
		t.Fatalf("cash %d", funds.CashPaise)
	}
	if h.svc.audit.Len() != events+1 {
		t.Fatal("the audit log must be kept and the reset recorded")
	}
	// IDs issued after a reset never collide with earlier ones in the log.
	q := h.build(bank, contract.SideBuy, contract.ProductCNC, 10, 0)
	view, _ := h.approved(q)
	if view.Approval.ApprovalID == "apr_000001" {
		t.Fatal("approval ID was reused after a reset")
	}
	// A token issued before the reset is worthless after it.
	_, e := h.execute(p, token)
	wantCode(t, e, contract.CodeNotFound)
}

func TestClockOnlyMovesForward(t *testing.T) {
	h := newHarness(t)
	for _, s := range []int64{0, -5, 8 * 24 * 3600} {
		_, e := h.svc.AdvanceClock(h.admin, s)
		wantCode(t, e, contract.CodeInvalidFixtureChange)
	}
	_, e := h.svc.SetFaults(h.admin, venue.Faults{SubmitFault: "EXPLODE"})
	wantCode(t, e, contract.CodeInvalidFixtureChange)
	h.advance(90 * time.Second)
	h.restart()
	if got := h.svc.Now().Sub(h.clk.Now()); got != 0 || h.clk.Offset() != 90*time.Second {
		t.Fatalf("clock offset was not restored: %s", h.clk.Offset())
	}
}

func TestOnlyFixtureModeStarts(t *testing.T) {
	for _, mode := range []string{contract.ModePaper, contract.ModeSandbox, contract.ModeLiveReadOnly, "live", ""} {
		_, err := New(Options{Mode: mode})
		if err == nil {
			t.Fatalf("mode %q must not start", mode)
		}
	}
}

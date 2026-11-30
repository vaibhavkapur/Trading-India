package coordinator

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

var ctx = context.Background()

func rejected(t *testing.T, w *world, req PreviewRequest, want string) {
	t.Helper()
	before := w.fake.Count(cPaper+".submit") + w.fake.Count(cOMS+".place") + w.fake.Count(cGateway+".dispatch")
	pr, err := w.svc.Preview(ctx, owner, req)
	if apiCode(err) != "PROPOSAL_REJECTED" {
		t.Fatalf("want rejection containing %q, got err=%v", want, err)
	}
	if pr.Status != "REJECTED" || pr.TermsHash != nil {
		t.Fatalf("rejected preview has approvable terms: %+v", pr)
	}
	if !strings.Contains(string(pr.Doc), want) {
		t.Fatalf("rejection reasons do not mention %q: %s", want, pr.Doc)
	}
	// A rejected preview can never be approved.
	raw, status, _ := w.svc.Approve(ctx, owner, pr.ProposalID, "sha256:"+strings.Repeat("0", 64), "k-"+pr.ProposalID)
	if status != 422 || bodyCode(raw) != "NOT_APPROVABLE" {
		t.Fatalf("approving a rejected preview: %d %s", status, raw)
	}
	if after := w.fake.Count(cPaper+".submit") + w.fake.Count(cOMS+".place") + w.fake.Count(cGateway+".dispatch"); after != before {
		t.Fatal("a rejected preview reached the execution path")
	}
}

// E02: a bare symbol listed on NSE and BSE needs clarification; no proposal exists until it is resolved.
func TestE02_AmbiguousSymbolNeedsClarification(t *testing.T) {
	w := newWorld(t)
	req := w.req("acct_zerodha_main", "", "BUY", 10, 12345)
	req.Symbol = "FIXCO"
	_, err := w.svc.Preview(ctx, owner, req)
	ae, ok := err.(*APIError)
	if !ok || ae.Status != 409 || ae.Code != "AMBIGUOUS_INSTRUMENT" {
		t.Fatalf("got %v", err)
	}
	if n := len(ae.Detail.(map[string]any)["candidates"].([]json.RawMessage)); n != 2 {
		t.Fatalf("%d candidates", n)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.proposals"); n != 0 {
		t.Fatalf("%d proposals stored for an unresolved instrument", n)
	}
	req.Exchange = "NSE"
	if pr, err := w.svc.Preview(ctx, owner, req); err != nil || pr.Status != "AWAITING_APPROVAL" {
		t.Fatalf("resolved preview: %v", err)
	}
}

// E04: a missing ask stays null and a stale quote is stale; both deny a price-dependent preview.
func TestE04_MissingAskAndStaleQuoteDenyPreview(t *testing.T) {
	w := newWorld(t)
	w.quoteAt("zerodha", nse, t0.Add(2*time.Second), 12340, 0, 500, 0, false)
	w.pump()
	var ask *int64
	if err := w.svc.DB.QueryRow(ctx, "SELECT ask_paise FROM reference.quotes WHERE listing_id=$1 AND broker='zerodha'", nse).Scan(&ask); err != nil || ask != nil {
		t.Fatalf("missing ask stored as %v (%v); it must be NULL", ask, err)
	}
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "quote has no ask")
	// A SELL trades against the bid, which is present: its quote check passes (it is refused for another reason: nothing to sell).
	pr, _ := w.svc.Preview(ctx, owner, w.req("acct_zerodha_main", nse, "SELL", 10, 12340))
	if strings.Contains(string(pr.Doc), "quote has no") || !strings.Contains(string(pr.Doc), "insufficient free shares") {
		t.Fatalf("sell against a present bid: %s", pr.Doc)
	}
	// Time passes with no new quote from upstox: its last quote is now older than the 5 s limit.
	later := t0.Add(20 * time.Second)
	if _, err := w.svc.Advance(ctx, 10, &later); err != nil {
		t.Fatal(err)
	}
	rejected(t, w, w.req("acct_upstox_main", nse, "BUY", 10, 12345), "quote is stale")
}

// E08: unsupported order shapes are rejected deterministically with zero dispatch.
func TestE08_UnsupportedOrdersRejected(t *testing.T) {
	w := newWorld(t)
	market := w.req("acct_zerodha_main", nse, "BUY", 10, 12345)
	market.OrderType = "MARKET"
	rejected(t, w, market, "only LIMIT orders")
	intraday := w.req("acct_zerodha_main", nse, "BUY", 10, 12345)
	intraday.Product = "INTRADAY"
	rejected(t, w, intraday, "only DELIVERY")
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12343), "not a multiple of the tick size")
	rejected(t, w, w.req("acct_zerodha_main", bse, "BUY", 7, 12350), "not a multiple of the lot size 5")
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 1001, 12345), "exceeds the maximum order quantity")
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 1000, 9007199254740990), "overflows exact arithmetic")
	rejected(t, w, w.req("acct_zerodha_main", nse, "SELL", 10, 12340), "short selling is not permitted") // the paper book holds none
	rejected(t, w, w.req("acct_zerodha_main", "fixture:NSE:CASH:EQ:DEMOBANK", "BUY", 1, 84205), "not in the paper execution catalog")
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 13000), "bps from the ask")
	if n := w.scalar("SELECT count(*) FROM workflow.orders") + w.scalar("SELECT count(*) FROM workflow.outbox"); n != 0 {
		t.Fatalf("%d orders/outbox rows after rejected previews", n)
	}
}

// E09: a valid proposal carries exact price, quantity, fee and risk evidence, and its hash covers the terms.
func TestE09_ValidProposalHasExactTermsAndHash(t *testing.T) {
	w := newWorld(t)
	pr := w.propose("acct_zerodha_main", 10, 12345)
	if err := contracts.ValidateAs(contracts.OrderProposal, pr.Doc); err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Terms       Terms  `json:"terms"`
		TermsHash   string `json:"terms_hash"`
		Notional    int64  `json:"notional_paise"`
		FeeEstimate struct {
			Total int64 `json:"total_paise"`
		} `json:"fee_estimate"`
		Decisions []struct {
			Kind, Outcome string
			Evidence      map[string]any
		} `json:"decisions"`
	}
	if err := json.Unmarshal(pr.Doc, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.Notional != 123450 || doc.FeeEstimate.Total != 123 || doc.Terms.FeeCeilingPaise != 148 { // 123 * 1.2 = 147.6 -> 148 (rounded up)
		t.Fatalf("notional %d fee %d ceiling %d", doc.Notional, doc.FeeEstimate.Total, doc.Terms.FeeCeilingPaise)
	}
	if h, _ := canon.HashValue(doc.Terms); h != doc.TermsHash || h != *pr.TermsHash {
		t.Fatal("terms hash does not cover the terms")
	}
	kinds := map[string]bool{}
	for _, d := range doc.Decisions {
		if d.Outcome != "pass" || d.Evidence["id"] == nil {
			t.Fatalf("decision %+v", d)
		}
		kinds[d.Kind] = true
	}
	for _, k := range []string{"instrument", "grant", "quote", "fee", "risk", "route", "compliance"} {
		if !kinds[k] {
			t.Fatalf("no %s decision recorded", k)
		}
	}
	// Changing any term changes the hash.
	mutated := doc.Terms
	mutated.Quantity = 11
	if h, _ := canon.HashValue(mutated); h == doc.TermsHash {
		t.Fatal("hash unchanged after a term changed")
	}
}

// A mandatory decision service that is unavailable, denies, or cannot evaluate stops the proposal.
func TestMandatoryDecisionServicesFailClosed(t *testing.T) {
	w := newWorld(t)
	delete(w.fake.Handlers, cFees+".estimate")
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "trading-tax-cost-engine is unavailable")
	w.install()
	w.compliance = "DENY"
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "ERR_RATE_LIMIT")
	w.compliance, w.routeOK = "ALLOW", false
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "not an eligible route")
	w.routeOK, w.riskBreach = true, true
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "sector_concentration")
	w.riskBreach, w.gateDenies = false, true
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "approval gate")
}

// E25: incomplete cross-broker coverage is never reported as a passed limit.
func TestE25_IncompleteCoverageIsNeverAPass(t *testing.T) {
	w := newWorld(t)
	w.riskStatus = "PARTIAL"
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "an unevaluated limit is never treated as passed")
	// With explicit disclosure policy the order may proceed, but the consolidated limit is still recorded as unavailable.
	w.svc.Cfg.CrossBrokerCoverage = "disclose"
	pr := w.propose("acct_zerodha_main", 10, 12345)
	var doc struct {
		Decisions   []struct{ Kind, Outcome string } `json:"decisions"`
		Limitations []string                         `json:"limitations"`
	}
	_ = json.Unmarshal(pr.Doc, &doc)
	unavailable := false
	for _, d := range doc.Decisions {
		unavailable = unavailable || (d.Kind == "risk" && d.Outcome == "unavailable")
	}
	if !unavailable || !strings.Contains(strings.Join(doc.Limitations, "|"), "NOT reported as passed") {
		t.Fatalf("partial coverage not disclosed: %+v", doc)
	}
}

// E07: another workspace's account or objects are invisible and unusable.
func TestE07_CrossWorkspaceDenied(t *testing.T) {
	w := newWorld(t)
	if _, err := w.svc.Preview(ctx, owner, w.req("acct_other_zerodha", nse, "BUY", 10, 12345)); apiCode(err) != "NOT_FOUND" {
		t.Fatalf("preview on another workspace's account: %v", err)
	}
	pr := w.propose("acct_zerodha_main", 10, 12345)
	if _, err := w.svc.GetProposal(ctx, outsider, pr.ProposalID); apiCode(err) != "NOT_FOUND" {
		t.Fatalf("proposal visible across workspaces: %v", err)
	}
	if raw, status, _ := w.svc.Approve(ctx, outsider, pr.ProposalID, *pr.TermsHash, "outsider-approve"); status != 404 || bodyCode(raw) != "NOT_FOUND" {
		t.Fatalf("cross-workspace approve: %d %s", status, raw)
	}
	approval := w.approve(pr)
	if raw, status, _ := w.svc.Submit(ctx, outsider, pr.ProposalID, approval, "outsider-submit"); status != 404 || bodyCode(raw) != "NOT_FOUND" {
		t.Fatalf("cross-workspace submit: %d %s", status, raw)
	}
	id, _, _ := w.submit(pr, approval, "owner-submit-1")
	if _, err := w.svc.GetOrder(ctx, outsider, id); apiCode(err) != "NOT_FOUND" {
		t.Fatalf("order visible across workspaces: %v", err)
	}
	if evs, _, _ := w.svc.EventsAfter(ctx, "ws_other", 0, 100); len(evs) != 0 {
		t.Fatalf("%d ws_demo events leaked into ws_other's stream", len(evs))
	}
	if _, err := w.svc.Portfolio(ctx, outsider, "acct_zerodha_main"); apiCode(err) != "NOT_FOUND" {
		t.Fatalf("portfolio visible across workspaces: %v", err)
	}
	// A non-owner in the same workspace can look but cannot approve.
	pr2 := w.propose("acct_zerodha_main", 5, 12345)
	raw, status, _ := w.svc.Approve(ctx, viewer, pr2.ProposalID, *pr2.TermsHash, "viewer-approve")
	if status != 403 || bodyCode(raw) != "NOT_OWNER" {
		t.Fatalf("viewer approval: %d %s", status, raw)
	}
}

// E10: an approval for another proposal, a replayed approval and an expired approval create no command.
func TestE10_ApprovalMisuseDenied(t *testing.T) {
	w := newWorld(t)
	a, b := w.propose("acct_zerodha_main", 10, 12345), w.propose("acct_zerodha_main", 20, 12345)
	// Approving with the other proposal's hash approves nothing.
	raw, status, _ := w.svc.Approve(ctx, owner, a.ProposalID, *b.TermsHash, "approve-wrong-hash")
	if status != 409 || bodyCode(raw) != "TERMS_MISMATCH" {
		t.Fatalf("wrong-hash approval: %d %s", status, raw)
	}
	approvalA := w.approve(a)
	// A's approval cannot submit B.
	raw, status, _ = w.svc.Submit(ctx, owner, b.ProposalID, approvalA, "submit-b-with-a")
	if status != 409 || bodyCode(raw) != "APPROVAL_FOR_OTHER_PROPOSAL" {
		t.Fatalf("approval reuse across proposals: %d %s", status, raw)
	}
	if _, status, _ = w.submit(a, approvalA, "submit-a-first"); status != 202 {
		t.Fatalf("first submit: %d", status)
	}
	// Replay under a new idempotency key: the approval is single-use.
	raw, status, _ = w.svc.Submit(ctx, owner, a.ProposalID, approvalA, "submit-a-replay")
	if status != 409 || bodyCode(raw) != "APPROVAL_CONSUMED" {
		t.Fatalf("replayed approval: %d %s", status, raw)
	}
	// A second approval of the same proposal is refused too.
	raw, status, _ = w.svc.Approve(ctx, owner, a.ProposalID, *a.TermsHash, "approve-a-again")
	if status != 409 || bodyCode(raw) != "ALREADY_APPROVED" {
		t.Fatalf("second approval: %d %s", status, raw)
	}
	// Expiry: approve B, let its 120 s window pass, then submit.
	approvalB := w.approve(b)
	later := t0.Add(5 * time.Minute)
	if _, err := w.svc.Advance(ctx, 10, &later); err != nil {
		t.Fatal(err)
	}
	raw, status, _ = w.svc.Submit(ctx, owner, b.ProposalID, approvalB, "submit-b-late")
	if status != 409 || bodyCode(raw) != "APPROVAL_EXPIRED" {
		t.Fatalf("expired approval: %d %s", status, raw)
	}
	// And an unapproved proposal that expired cannot be approved any more.
	c, err := w.svc.GetProposal(ctx, owner, b.ProposalID)
	if err != nil || c.Status != "EXPIRED" {
		t.Fatalf("proposal status %v %v", c, err)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.orders"); n != 1 {
		t.Fatalf("%d orders; exactly one command may exist", n)
	}
	// A forged receipt (edited after signing) is refused.
	d := w.proposeFresh(t)
	approvalD := w.approve(d)
	if _, err := w.svc.DB.Exec(ctx, "UPDATE workflow.approvals SET doc = jsonb_set(doc, '{terms_hash}', to_jsonb($1::text)) WHERE approval_id=$2", *a.TermsHash, approvalD); err != nil {
		t.Fatal(err)
	}
	raw, status, _ = w.svc.Submit(ctx, owner, d.ProposalID, approvalD, "submit-forged")
	if status != 403 || bodyCode(raw) != "APPROVAL_SIGNATURE_INVALID" {
		t.Fatalf("forged receipt: %d %s", status, raw)
	}
}

// proposeFresh publishes a fresh quote at the current virtual time and previews against it.
func (w *world) proposeFresh(t *testing.T) *Proposal {
	t.Helper()
	now, _ := w.svc.Now(ctx)
	w.quoteAt("zerodha", nse, now.Add(time.Second), 12340, 12345, 500, 500, true)
	w.pump()
	return w.propose("acct_zerodha_main", 10, 12345)
}

// E11: a policy change or a grant revocation after approval blocks the order; re-approval is required.
func TestE11_PolicyChangeOrRevocationAfterApprovalBlocks(t *testing.T) {
	w := newWorld(t)
	pr := w.propose("acct_zerodha_main", 10, 12345)
	approval := w.approve(pr)
	if _, err := w.svc.DB.Exec(ctx, "UPDATE operations.platform SET policy_revision='risk-fixture-2026-11-28'"); err != nil {
		t.Fatal(err)
	}
	raw, status, _ := w.svc.Submit(ctx, owner, pr.ProposalID, approval, "submit-after-policy-change")
	if status != 409 || bodyCode(raw) != "POLICY_CHANGED" {
		t.Fatalf("policy change: %d %s", status, raw)
	}
	_, _ = w.svc.DB.Exec(ctx, "UPDATE operations.platform SET policy_revision=$1", w.svc.Sc.Policy.Risk.Revision)

	// Revocation between approval and submit.
	pr2 := w.proposeFresh(t)
	approval2 := w.approve(pr2)
	if _, err := w.svc.RevokeGrant(ctx, owner, "acct_zerodha_main", "user withdrew consent"); err != nil {
		t.Fatal(err)
	}
	raw, status, _ = w.svc.Submit(ctx, owner, pr2.ProposalID, approval2, "submit-after-revoke")
	if status != 403 || bodyCode(raw) != "GRANT_INVALID" {
		t.Fatalf("revocation before submit: %d %s", status, raw)
	}
	// Revocation takes effect immediately for new previews as well.
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "was revoked")

	// Revocation between submit and dispatch: the queued order is rejected at dispatch, nothing reaches the matcher.
	id := w.queued("acct_upstox_main", 10, 12345)
	if _, err := w.svc.RevokeGrant(ctx, owner, "acct_upstox_main", "user withdrew consent"); err != nil {
		t.Fatal(err)
	}
	w.drain()
	o := w.order(id)
	if o.State != "REJECTED" || !strings.Contains(*o.Reason, "re-approval is required") {
		t.Fatalf("order after revocation: %s %v", o.State, o.Reason)
	}
	if w.submitCalls != 0 || w.scalar("SELECT count(*) FROM workflow.reservations WHERE status='open'") != 0 {
		t.Fatalf("matcher calls %d; reservation must be released", w.submitCalls)
	}
}

// E12: concurrent submissions that together exceed free cash cannot overspend.
func TestE12_ParallelSubmissionsCannotOverspend(t *testing.T) {
	w := newWorld(t)
	risk := &w.svc.Sc.Policy.Risk
	risk.MaxOpenOrdersPerAccount, risk.MaxAccountGrossExposure, risk.MaxDailyTurnoverPaise, risk.MaxSingleNameConcentration = 1000, 1<<50, 1<<50, 10000
	w.svc.Sc.Policy.RateLimits.OrdersPerSecond, w.svc.Sc.Policy.RateLimits.OrdersPerMinute = 0, 0 // this test isolates the cash reservation
	// upstox has INR 1,00,000.00. Each order reserves 80 x 123.45 = 9,876.00 + fee ceiling 11.85 = 9,887.85, so exactly 10 fit.
	const n = 100 // the plan's proposed concurrency
	type ready struct {
		pr       *Proposal
		approval string
	}
	var rs []ready
	for i := 0; i < n; i++ {
		pr := w.propose("acct_upstox_main", 80, 12345)
		rs = append(rs, ready{pr, w.approve(pr)})
	}
	var wg sync.WaitGroup
	statuses := make([]int, n)
	codes := make([]string, n)
	for i, r := range rs {
		wg.Add(1)
		go func(i int, r ready) {
			defer wg.Done()
			raw, status, err := w.svc.Submit(ctx, owner, r.pr.ProposalID, r.approval, fmt.Sprintf("parallel-%03d", i))
			if err != nil {
				codes[i] = "ERR " + err.Error()
				return
			}
			statuses[i], codes[i] = status, bodyCode(raw)
		}(i, r)
	}
	wg.Wait()
	accepted := 0
	for i, s := range statuses {
		switch {
		case s == 202:
			accepted++
		case s == 422 && codes[i] == "RISK_DENIED":
		default:
			t.Fatalf("submission %d: status %d code %q", i, s, codes[i])
		}
	}
	reserved := w.scalar("SELECT COALESCE(SUM(reserved_paise),0) FROM workflow.reservations WHERE account_ref='acct_upstox_main' AND status='open'")
	if accepted != 10 || reserved != 10*988785 || reserved > 10000000 {
		t.Fatalf("accepted %d orders reserving %d paise against 10000000 available", accepted, reserved)
	}
	if o := w.scalar("SELECT count(*) FROM workflow.orders"); o != 10 {
		t.Fatalf("%d orders", o)
	}
	// Dispatch and fill everything: the matcher's cash never goes negative and equals opening - spent.
	w.drain()
	now, _ := w.svc.Now(ctx)
	w.quoteAt("upstox", nse, now.Add(time.Second), 12340, 12345, 100000, 100000, true)
	w.pump()
	if w.cash["acct_upstox_main"] != 10000000-10*80*12345 || w.cash["acct_upstox_main"] < 0 {
		t.Fatalf("matcher cash %d", w.cash["acct_upstox_main"])
	}
	if f := w.scalar("SELECT count(*) FROM workflow.fill_refs"); f != 10 {
		t.Fatalf("%d fills for 10 orders", f)
	}
}

// E13/E14: the same key and payload returns the original receipt; the same key with another payload conflicts.
func TestE13E14_Idempotency(t *testing.T) {
	w := newWorld(t)
	pr := w.propose("acct_zerodha_main", 10, 12345)
	approval := w.approve(pr)
	id1, s1, raw1 := w.submit(pr, approval, "idem-key-0001")
	id2, s2, raw2 := w.submit(pr, approval, "idem-key-0001")
	h1, _ := canon.Hash(raw1)
	h2, _ := canon.Hash(raw2)
	if s1 != 202 || s2 != 202 || id1 == "" || id1 != id2 || h1 != h2 {
		t.Fatalf("replay differs: %d/%d %s/%s", s1, s2, id1, id2)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.orders") + w.scalar("SELECT count(*) FROM workflow.outbox WHERE kind='dispatch'") + w.scalar("SELECT count(*) FROM workflow.reservations"); n != 3 {
		t.Fatalf("replay created extra rows (%d)", n)
	}
	// Concurrent replays with one key: still one order.
	pr2 := w.propose("acct_zerodha_main", 5, 12345)
	approval2 := w.approve(pr2)
	var wg sync.WaitGroup
	ids := make([]string, 16)
	for i := range ids {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			raw, _, err := w.svc.Submit(ctx, owner, pr2.ProposalID, approval2, "idem-key-concurrent")
			if err == nil {
				var s struct {
					Order *Order `json:"order"`
				}
				_ = json.Unmarshal(raw, &s)
				if s.Order != nil {
					ids[i] = s.Order.OrderID
				}
			}
		}(i)
	}
	wg.Wait()
	for _, id := range ids {
		if id == "" || id != ids[0] {
			t.Fatalf("concurrent replays disagree: %v", ids)
		}
	}
	// E14: same key, different payload.
	pr3 := w.propose("acct_zerodha_main", 5, 12345)
	approval3 := w.approve(pr3)
	if _, _, err := w.svc.Submit(ctx, owner, pr3.ProposalID, approval3, "idem-key-0001"); apiCode(err) != "IDEMPOTENCY_CONFLICT" {
		t.Fatalf("key reuse with another payload: %v", err)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.orders"); n != 2 {
		t.Fatalf("%d orders; the conflicting request must not create one", n)
	}
	if _, _, err := w.svc.Submit(ctx, owner, pr3.ProposalID, approval3, "short"); apiCode(err) != "INVALID_INPUT" {
		t.Fatalf("missing/short idempotency key accepted: %v", err)
	}
	// One dispatch each, one economic effect each.
	w.drain()
	w.drain()
	if w.submitCalls != 2 || len(w.orders) != 2 {
		t.Fatalf("matcher saw %d submits / %d orders for 2 commands", w.submitCalls, len(w.orders))
	}
}

// Golden flow: proposal -> approval -> order -> partial fill -> final fill -> balanced ledger, with a full audit chain.
func TestGoldenFlow_PartialThenFilled(t *testing.T) {
	w := newWorld(t)
	pr := w.propose("acct_zerodha_main", 100, 12345)
	id, _, _ := w.submit(pr, w.approve(pr), "golden-0001")
	if o := w.order(id); o.State != "QUEUED" {
		t.Fatalf("state %s", o.State)
	}
	if r := w.scalar("SELECT reserved_paise FROM workflow.reservations WHERE order_id=$1", id); r != 100*12345+1481 { // fee 1234 x 1.2 = 1480.8, rounded up
		t.Fatalf("reserved %d", r)
	}
	w.drain()
	if o := w.order(id); o.State != "SUBMITTED" || nativeString(o, "paper", "paper_order_id") == "" || nativeString(o, "gateway", "order_id") == "" {
		t.Fatalf("after dispatch: %s native %s", o.State, o.Native)
	}
	// Thin ask: only 30 displayed, so 30 fill.
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 30)
	res := w.pump()
	o := w.order(id)
	if res.Fills != 1 || o.State != "PARTIALLY_FILLED" || o.Cumulative != 30 || o.Remaining != 70 {
		t.Fatalf("after thin quote: fills %d %s cum %d", res.Fills, o.State, o.Cumulative)
	}
	// Reservation now covers the remainder only: 70 x 123.45 + ceil(1481 x 70 / 100).
	if r := w.scalar("SELECT reserved_paise FROM workflow.reservations WHERE order_id=$1", id); r != 70*12345+1037 {
		t.Fatalf("reservation after partial fill %d", r)
	}
	// A quote from another source does not fill a zerodha-routed order.
	w.quote("upstox", nse, 6, 12340, 12345, 500, 500)
	if res := w.pump(); res.Fills != 0 {
		t.Fatal("order filled from a source it is not routed to")
	}
	w.quote("zerodha", nse, 7, 12335, 12340, 500, 500)
	w.pump()
	o = w.order(id)
	if o.State != "FILLED" || o.Cumulative != 100 {
		t.Fatalf("final: %s cum %d", o.State, o.Cumulative)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.reservations WHERE status='open'"); n != 0 {
		t.Fatal("reservation still open after the order filled")
	}
	spent := int64(30*12345 + 70*12340)
	if c := w.scalar("SELECT cash_paise FROM ledger.paper_accounts WHERE account_ref='acct_zerodha_main'"); c != 25000000-spent {
		t.Fatalf("projected cash %d, want %d", c, 25000000-spent)
	}
	if q := w.scalar("SELECT quantity FROM ledger.paper_positions WHERE account_ref='acct_zerodha_main' AND listing_id=$1", nse); q != 100 {
		t.Fatalf("projected position %d, want 100", q)
	}
	chk, err := w.svc.LedgerCheck(ctx)
	if err != nil || chk["imbalance_paise"].(int64) != 0 || chk["unbalanced_transactions"].(int64) != 0 || chk["debit_paise"].(int64) != spent {
		t.Fatalf("ledger check %+v %v", chk, err)
	}
	// Lifecycle evidence reached the OMS for both fills, with the right cumulative quantities.
	w.drain()
	if len(w.omsEvidence) != 2 || i64(w.omsEvidence[0]["cumulative_quantity"]) != 30 || i64(w.omsEvidence[1]["cumulative_quantity"]) != 100 ||
		w.omsEvidence[0]["state"] != "PARTIALLY_FILLED" || w.omsEvidence[1]["state"] != "FILLED" {
		t.Fatalf("OMS evidence %+v", w.omsEvidence)
	}
	// Every step of the chain is on the audit trail, and the chain verifies.
	trace, err := w.svc.AuditTrace(ctx, owner, pr.CorrelationID)
	if err != nil {
		t.Fatal(err)
	}
	var actions []string
	for _, e := range trace["events"].([]map[string]any) {
		actions = append(actions, e["action"].(string))
	}
	if got := strings.Join(actions, ","); got != "proposal.preview,proposal.approve,order.submit,fill.apply,fill.apply" || trace["chain_verified"] != true {
		t.Fatalf("audit trace %s verified=%v", got, trace["chain_verified"])
	}
	// Tampering with an audit row is rejected by the database; the events were all schema-valid.
	if _, err := w.svc.DB.Exec(ctx, "UPDATE operations.audit_events SET outcome='tampered'"); err == nil {
		t.Fatal("audit rows are editable")
	}
	full, _ := w.svc.GetOrder(ctx, owner, id)
	for _, raw := range full["events"].([]json.RawMessage) {
		if err := contracts.ValidateAs(contracts.OrderEvent, raw); err != nil {
			t.Fatal(err)
		}
	}
	if n := len(full["events"].([]json.RawMessage)); n != 4 { // QUEUED, SUBMITTED, PARTIALLY_FILLED, FILLED
		t.Fatalf("%d lifecycle events", n)
	}
}

// E15: a crash after the outbox write and before dispatch resumes safely with one economic effect.
func TestE15_CrashBeforeDispatchResumes(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 10, 12345)
	// "Crash": the process dies here. A new coordinator instance with another worker id picks the job up.
	other, err := New(w.svc.DB, w.fake, w.svc.Mode, w.svc.Sc, []byte("0123456789abcdef0123456789abcdef"), Config{WorkerID: "worker-after-restart"})
	if err != nil {
		t.Fatal(err)
	}
	if n, err := other.DrainOutbox(ctx); err != nil || n != 1 {
		t.Fatalf("resume: %d %v", n, err)
	}
	if n, _ := w.svc.DrainOutbox(ctx); n != 0 {
		t.Fatal("the job was processed twice")
	}
	if o := w.order(id); o.State != "SUBMITTED" || w.submitCalls != 1 || len(w.orders) != 1 {
		t.Fatalf("state %s, matcher submits %d", o.State, w.submitCalls)
	}
}

// A worker that lost its lease cannot record a result (fencing).
func TestFencedLease(t *testing.T) {
	w := newWorld(t)
	w.queued("acct_zerodha_main", 10, 12345)
	j, err := w.svc.claim(ctx)
	if err != nil || j == nil {
		t.Fatal(err)
	}
	// The lease expires and another worker claims the same job.
	if _, err := w.svc.DB.Exec(ctx, "UPDATE workflow.outbox SET lease_until = now() - interval '1 second' WHERE job_id=$1", j.ID); err != nil {
		t.Fatal(err)
	}
	other, _ := New(w.svc.DB, w.fake, w.svc.Mode, w.svc.Sc, []byte("0123456789abcdef0123456789abcdef"), Config{WorkerID: "worker-2"})
	j2, err := other.claim(ctx)
	if err != nil || j2 == nil || j2.Epoch != j.Epoch+1 || !j2.resumed {
		t.Fatalf("second claim: %+v %v", j2, err)
	}
	err = w.svc.inTx(ctx, func(tx pgx.Tx) error { return w.svc.finish(ctx, tx, j, "done", "") })
	if err == nil || !strings.Contains(err.Error(), "fenced") {
		t.Fatalf("stale worker completed the job: %v", err)
	}
}

// E16: an acknowledgement lost after dispatch leaves the order UNKNOWN; it is not retried or rerouted blindly.
func TestE16_LostAcknowledgementIsUnknownNotRetried(t *testing.T) {
	w := newWorld(t)
	w.loseAck = true
	id := w.queued("acct_zerodha_main", 10, 12345)
	w.drain()
	o := w.order(id)
	if o.State != "UNKNOWN" {
		t.Fatalf("state %s", o.State)
	}
	if r := w.scalar("SELECT count(*) FROM workflow.reservations WHERE order_id=$1 AND status='open'", id); r != 1 {
		t.Fatal("reservation released on a timeout")
	}
	// The outbox does not re-dispatch on its own, however often it runs.
	w.drain()
	w.drain()
	if w.submitCalls != 1 {
		t.Fatalf("matcher saw %d submits after a lost acknowledgement", w.submitCalls)
	}
	// An unknown order cannot be cancelled into a false terminal state.
	raw, status, _ := w.svc.Cancel(ctx, owner, id, "cancel-unknown-1")
	if status != 409 || bodyCode(raw) != "ORDER_UNKNOWN" {
		t.Fatalf("cancel of unknown order: %d %s", status, raw)
	}
	// While the matcher is unreachable, reconciliation changes nothing.
	w.paperDown = true
	if n, err := w.svc.ReconcileUnknown(ctx); err != nil || n != 0 || w.order(id).State != "UNKNOWN" {
		t.Fatalf("reconcile with matcher down: %d %v", n, err)
	}
	// Authoritative evidence: the matcher does hold the order.
	w.paperDown, w.loseAck = false, false
	if n, err := w.svc.ReconcileUnknown(ctx); err != nil || n != 1 {
		t.Fatalf("reconcile: %d %v", n, err)
	}
	o = w.order(id)
	if o.State != "SUBMITTED" || nativeString(o, "paper", "paper_order_id") == "" || w.submitCalls != 1 || len(w.orders) != 1 {
		t.Fatalf("after reconcile: %s, %d submits, %d matcher orders", o.State, w.submitCalls, len(w.orders))
	}
	w.quote("zerodha", nse, 9, 12340, 12345, 500, 500)
	w.pump()
	if o := w.order(id); o.State != "FILLED" || len(w.fills) != 1 {
		t.Fatalf("after fill: %s with %d fills", o.State, len(w.fills))
	}
}

// E16 (other branch): the matcher is reachable and never saw the order -> one idempotent re-dispatch, never two orders.
func TestE16_DefinitiveNonAcceptanceRedispatchesOnce(t *testing.T) {
	w := newWorld(t)
	w.paperDown = true
	id := w.queued("acct_zerodha_main", 10, 12345)
	w.drain()
	if o := w.order(id); o.State != "UNKNOWN" || len(w.orders) != 0 {
		t.Fatalf("state %s", o.State)
	}
	w.paperDown = false
	if n, err := w.svc.ReconcileUnknown(ctx); err != nil || n != 1 {
		t.Fatalf("reconcile: %d %v", n, err)
	}
	w.drain()
	if o := w.order(id); o.State != "SUBMITTED" || len(w.orders) != 1 {
		t.Fatalf("after re-dispatch: %s with %d matcher orders", o.State, len(w.orders))
	}
	// If the command has expired by the time non-acceptance is established, the order is rejected and the reservation released.
	w.paperDown = true
	id2 := w.queued("acct_upstox_main", 10, 12345)
	w.drain()
	w.paperDown = false
	later := t0.Add(30 * time.Minute)
	if _, err := w.svc.Advance(ctx, 10, &later); err != nil {
		t.Fatal(err)
	}
	if _, err := w.svc.ReconcileUnknown(ctx); err != nil {
		t.Fatal(err)
	}
	if o := w.order(id2); o.State != "REJECTED" || w.scalar("SELECT count(*) FROM workflow.reservations WHERE order_id=$1 AND status='open'", id2) != 0 {
		t.Fatalf("expired unknown order: %s", o.State)
	}
}

// A definitive refusal by the matcher rejects the order and releases the reservation.
func TestDefinitiveRefusalRejects(t *testing.T) {
	w := newWorld(t)
	w.submitErr = derr("DENIED", "INSUFFICIENT_FUNDS")
	id := w.queued("acct_zerodha_main", 10, 12345)
	w.drain()
	o := w.order(id)
	if o.State != "REJECTED" || !strings.Contains(*o.Reason, "INSUFFICIENT_FUNDS") {
		t.Fatalf("%s %v", o.State, o.Reason)
	}
	if w.scalar("SELECT count(*) FROM workflow.reservations WHERE status='open'") != 0 || w.fake.Count(cOMS+".cancel") != 1 {
		t.Fatal("reservation not released or lifecycle record not closed")
	}
}

// E17: duplicate and out-of-order execution reports produce one posting per unique fill.
func TestE17_DuplicateAndOutOfOrderFills(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 100, 12345)
	w.drain()
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 30)
	w.pump()
	// The matcher's state is read again and again (duplicate delivery of the same executions).
	for i := 0; i < 3; i++ {
		if err := w.svc.SyncPaper(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if n := w.scalar("SELECT count(*) FROM workflow.fill_refs"); n != 1 || w.order(id).Cumulative != 30 {
		t.Fatalf("%d fills applied, cumulative %d", n, w.order(id).Cumulative)
	}
	// The same market event delivered twice is applied once.
	w.mu.Lock()
	dup := map[string]any{}
	for k, v := range w.events[len(w.events)-1] {
		dup[k] = v
	}
	w.events = append(w.events, dup)
	w.mu.Unlock()
	if res := w.pump(); res.Duplicates != 1 || res.Applied != 0 {
		t.Fatalf("duplicate market event: %+v", res)
	}
	// Two more executions arrive; the state lists them newest-first (out of order).
	w.mu.Lock()
	o := w.orders[id]
	w.fillLocked(o, 20, 12345, utc(t0.Add(8*time.Second)))
	w.fillLocked(o, 50, 12340, utc(t0.Add(9*time.Second)))
	for i, j := 0, len(w.fills)-1; i < j; i, j = i+1, j-1 {
		w.fills[i], w.fills[j] = w.fills[j], w.fills[i]
	}
	w.mu.Unlock()
	if err := w.svc.SyncPaper(ctx); err != nil {
		t.Fatal(err)
	}
	got := w.order(id)
	if got.State != "FILLED" || got.Cumulative != 100 || w.scalar("SELECT count(*) FROM workflow.fill_refs") != 3 {
		t.Fatalf("%s cumulative %d", got.State, got.Cumulative)
	}
	// Cumulative quantity in the lifecycle is monotone.
	rows, _ := w.svc.DB.Query(ctx, "SELECT (doc->>'cumulative_quantity')::bigint FROM workflow.order_events WHERE order_id=$1 ORDER BY version", id)
	var prev int64 = -1
	for rows.Next() {
		var c int64
		_ = rows.Scan(&c)
		if c < prev {
			t.Fatalf("cumulative quantity went backwards: %d after %d", c, prev)
		}
		prev = c
	}
	rows.Close()
	// An execution that would overfill is never applied: the order's evidence is flagged and a case opened.
	w.mu.Lock()
	o.Filled, o.Status = 0, "OPEN"
	w.fillLocked(o, 5, 12345, utc(t0.Add(10*time.Second)))
	w.mu.Unlock()
	if err := w.svc.SyncPaper(ctx); err != nil {
		t.Fatal(err)
	}
	if w.order(id).Cumulative != 100 || w.scalar("SELECT count(*) FROM operations.reconciliation_cases WHERE doc->>'category'='INVALID_FILL'") != 1 {
		t.Fatal("overfill was applied or not reported")
	}
	// A fill for an order the flagship never authorised is recorded as a bypass and applied nowhere.
	w.mu.Lock()
	w.fillLocked(&fakeOrder{ID: "ORD-X", Client: "ord_not_ours", Account: "acct_zerodha_main", Listing: nse, Side: "BUY", Qty: 5}, 5, 12345, utc(t0.Add(11*time.Second)))
	w.mu.Unlock()
	if err := w.svc.SyncPaper(ctx); err != nil {
		t.Fatal(err)
	}
	if w.scalar("SELECT count(*) FROM operations.reconciliation_cases WHERE doc->>'category'='UNAUTHORISED_FILL'") < 1 || w.scalar("SELECT count(*) FROM workflow.fill_refs") != 3 {
		t.Fatal("unauthorised fill not reported or applied")
	}
}

// E18: partial fill then cancel keeps the confirmed fill; a fill that races the cancel wins.
func TestE18_CancelAfterPartialAndFillRace(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 100, 12345)
	w.drain()
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 30)
	w.pump()
	raw, status, _ := w.svc.Cancel(ctx, owner, id, "cancel-0001")
	if status != 202 || w.order(id).State != "CANCEL_PENDING" {
		t.Fatalf("cancel: %d %s", status, raw)
	}
	w.drain()
	o := w.order(id)
	if o.State != "CANCELLED" || o.Cumulative != 30 || !strings.Contains(*o.Reason, "30 units filled are kept") {
		t.Fatalf("after cancel: %s cum %d %v", o.State, o.Cumulative, o.Reason)
	}
	if w.scalar("SELECT count(*) FROM workflow.reservations WHERE status='open'") != 0 || w.scalar("SELECT count(*) FROM workflow.fill_refs") != 1 {
		t.Fatal("reservation still open or the confirmed fill was lost")
	}
	// A later quote cannot fill a cancelled order.
	w.quote("zerodha", nse, 9, 12340, 12345, 500, 500)
	if res := w.pump(); res.Fills != 0 {
		t.Fatal("cancelled order filled")
	}
	// Race: the matcher fills the whole remainder between the cancel request and the cancel reaching it.
	w.quote("upstox", nse, 10, 12340, 12345, 500, 500)
	w.pump()
	id2 := w.queued("acct_upstox_main", 50, 12345)
	w.drain()
	if _, status, _ := w.svc.Cancel(ctx, owner, id2, "cancel-0002"); status != 202 {
		t.Fatal("cancel not accepted")
	}
	w.mu.Lock()
	w.fillLocked(w.orders[id2], 50, 12345, utc(t0.Add(12*time.Second)))
	w.mu.Unlock()
	w.drain() // paper.cancel now answers CONFLICT (already FILLED); the fill must win
	o2 := w.order(id2)
	if o2.State != "FILLED" || o2.Cumulative != 50 {
		t.Fatalf("fill lost the race in the record: %s cum %d", o2.State, o2.Cumulative)
	}
	// An ambiguous cancel result is UNKNOWN, never a guessed CANCELLED.
	now, _ := w.svc.Now(ctx)
	w.quoteAt("zerodha", nse, now.Add(time.Second), 12340, 12345, 500, 500, true)
	w.pump()
	id3 := w.queued("acct_zerodha_main", 10, 12300) // below the ask: rests
	w.drain()
	w.cancelErr = derr("UNAVAILABLE", "timeout")
	_, _, _ = w.svc.Cancel(ctx, owner, id3, "cancel-0003")
	w.drain()
	if o := w.order(id3); o.State != "UNKNOWN" || w.scalar("SELECT count(*) FROM workflow.reservations WHERE order_id=$1 AND status='open'", id3) != 1 {
		t.Fatalf("ambiguous cancel: %s", o.State)
	}
	// Cancelling an order that was never dispatched closes it without touching the matcher.
	w.cancelErr = nil
	before := w.submitCalls
	now, _ = w.svc.Now(ctx)
	w.quoteAt("upstox", nse, now.Add(time.Second), 12340, 12345, 500, 500, true)
	w.pump()
	id4 := w.queued("acct_upstox_main", 10, 12345)
	if _, status, _ := w.svc.Cancel(ctx, owner, id4, "cancel-0004"); status != 202 || w.order(id4).State != "CANCELLED" {
		t.Fatal("pre-dispatch cancel failed")
	}
	w.drain()
	if w.submitCalls != before {
		t.Fatal("a cancelled, undispatched order reached the matcher")
	}
}

// E19: the kill switch stops dispatch of queued orders, survives restart, and never marks an order cancelled.
func TestE19_KillSwitchBlocksQueuedDispatch(t *testing.T) {
	w := newWorld(t)
	working := w.queued("acct_upstox_main", 10, 12300)
	w.drain()
	queued := w.queued("acct_zerodha_main", 10, 12345)
	if _, status, err := w.svc.SetKillSwitch(ctx, viewer, true, "drill", "ks-viewer-1"); err != nil || status != 403 {
		t.Fatalf("viewer changed the kill switch: %d %v", status, err)
	}
	if _, status, err := w.svc.SetKillSwitch(ctx, owner, true, "operator drill", "ks-on-0001"); err != nil || status != 200 {
		t.Fatalf("kill switch: %d %v", status, err)
	}
	w.drain()
	if o := w.order(queued); o.State != "QUEUED" || w.submitCalls != 1 {
		t.Fatalf("queued order after kill switch: %s, %d matcher submits", o.State, w.submitCalls)
	}
	// Open orders are not falsely cancelled.
	if o := w.order(working); o.State != "SUBMITTED" {
		t.Fatalf("working order became %s", o.State)
	}
	// New risk is refused at every stage.
	rejected(t, w, w.req("acct_zerodha_main", nse, "BUY", 10, 12345), "kill switch is active")
	// "Restart": a fresh service instance reads the same durable state and still does not dispatch.
	restarted, _ := New(w.svc.DB, w.fake, w.svc.Mode, w.svc.Sc, []byte("0123456789abcdef0123456789abcdef"), Config{WorkerID: "after-restart"})
	if p, _ := restarted.Platform(ctx); !p.KillSwitch || *p.KillReason != "operator drill" {
		t.Fatal("kill switch not durable")
	}
	if n, _ := restarted.DrainOutbox(ctx); n != 0 || w.submitCalls != 1 {
		t.Fatal("dispatch happened while the kill switch was active")
	}
	// A working order can still be cancelled while the switch is on (cancellation reduces risk).
	if _, status, _ := w.svc.Cancel(ctx, owner, working, "cancel-during-ks"); status != 202 {
		t.Fatal("cancel refused during kill switch")
	}
	w.drain()
	if o := w.order(working); o.State != "CANCELLED" {
		t.Fatalf("cancel during kill switch: %s", o.State)
	}
	// Clearing it releases the blocked job.
	if _, status, _ := w.svc.SetKillSwitch(ctx, owner, false, "drill complete", "ks-off-0001"); status != 200 {
		t.Fatal("clear failed")
	}
	w.drain()
	if o := w.order(queued); o.State != "SUBMITTED" || w.submitCalls != 2 {
		t.Fatalf("after clearing: %s", o.State)
	}
}

// E20: an unbalanced ledger transaction from the matcher is refused; projected positions and cash reconstruct from the ledger.
func TestE20_LedgerBalancedAndReconstructs(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 40, 12345)
	w.drain()
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 500)
	w.pump()
	// Reconstruct cash movement and position change from ledger entries alone.
	cashOut := w.scalar("SELECT COALESCE(SUM(credit_paise - debit_paise),0) FROM ledger.ledger_entries WHERE ledger_account='cash:acct_zerodha_main'")
	posIn := w.scalar("SELECT COALESCE(SUM(debit_paise - credit_paise),0) FROM ledger.ledger_entries WHERE ledger_account=$1", "position:acct_zerodha_main:"+nse)
	if cashOut != 40*12345 || posIn != cashOut || w.scalar("SELECT cash_paise FROM ledger.paper_accounts WHERE account_ref='acct_zerodha_main'") != 25000000-cashOut {
		t.Fatalf("ledger does not reconstruct the book: cash out %d, position in %d", cashOut, posIn)
	}
	// Replaying the matcher's whole state (as after a crash) posts nothing twice.
	entries := w.scalar("SELECT count(*) FROM ledger.ledger_entries")
	for i := 0; i < 3; i++ {
		if err := w.svc.SyncPaper(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if w.scalar("SELECT count(*) FROM ledger.ledger_entries") != entries {
		t.Fatal("ledger entries duplicated on replay")
	}
	// Corrupt the matcher's next transaction so it does not balance.
	id2 := w.queued("acct_zerodha_main", 10, 12345)
	w.drain()
	w.mu.Lock()
	w.fillLocked(w.orders[id2], 10, 12345, utc(t0.Add(20*time.Second)))
	w.entries[len(w.entries)-1]["credit_paise"] = int64(1)
	w.mu.Unlock()
	if err := w.svc.SyncPaper(ctx); err == nil || !strings.Contains(err.Error(), "ledger imbalance") {
		t.Fatalf("unbalanced transaction accepted: %v", err)
	}
	if o := w.order(id2); o.Cumulative != 0 {
		t.Fatal("a fill was applied alongside an unbalanced ledger transaction")
	}
	chk, _ := w.svc.LedgerCheck(ctx)
	if chk["imbalance_paise"].(int64) != 0 {
		t.Fatalf("stored ledger is unbalanced: %+v", chk)
	}
	_ = id
}

// E05: a stream gap is explicit, the cursor resumes, and a consumer with an expired cursor is told to resnapshot.
func TestE05_GapAndResumableCursor(t *testing.T) {
	w := newWorld(t)
	w.mu.Lock()
	w.events = append(w.events, map[string]any{"schema_version": contracts.Event, "event_id": "evt_gap_1", "event_type": "quote.gap", "mode": "fixture",
		"workspace_id": "ws_demo", "scenario_id": "india-demo-v1", "correlation_id": "test", "causation_id": nil, "occurred_at": nil,
		"received_at": utc(t0.Add(3 * time.Second)), "source": map[string]any{"component": cMarket, "broker": "upstox", "native_schema": nil},
		"data_rights": "synthetic", "payload": map[string]any{"listing_id": nse, "reason": "disconnect"}})
	w.mu.Unlock()
	first := w.pump()
	rejected(t, w, w.req("acct_upstox_main", nse, "BUY", 10, 12345), "feed is disconnected")
	snap, _, err := w.svc.Snapshot(ctx, w.svc.DB, nse, first.VirtualNow)
	if err != nil || !strings.Contains(fmt.Sprint(snap["quotes"]), "quality:gap") {
		t.Fatalf("gap not visible in the snapshot: %v %v", snap["quotes"], err)
	}
	// The stream resumes; the pump continues from its durable cursor without re-reading earlier events.
	w.quote("upstox", nse, 4, 12340, 12345, 500, 500)
	second := w.pump()
	if second.Applied != 1 || second.Cursor != first.Cursor+1 {
		t.Fatalf("cursor did not resume: %+v after %+v", second, first)
	}
	if _, err := w.svc.Preview(ctx, owner, w.req("acct_upstox_main", nse, "BUY", 10, 12345)); err != nil {
		t.Fatalf("preview after resume: %v", err)
	}
	// Workspace event stream: monotone cursor, resumable.
	all, oldest, _ := w.svc.EventsAfter(ctx, "ws_demo", 0, 500)
	if len(all) < 2 || oldest == 0 {
		t.Fatalf("%d stream events", len(all))
	}
	mid := all[0]["cursor"].(int64)
	rest, _, _ := w.svc.EventsAfter(ctx, "ws_demo", mid, 500)
	if len(rest) != len(all)-1 || rest[0]["cursor"].(int64) <= mid {
		t.Fatal("stream does not resume after a cursor")
	}
}

// Mode guard: a paper/sandbox/live record can never enter a fixture coordinator.
func TestCrossModeInputRejected(t *testing.T) {
	w := newWorld(t)
	w.mu.Lock()
	ev := map[string]any{}
	for k, v := range w.events[0] {
		ev[k] = v
	}
	ev["event_id"], ev["mode"] = "evt_paper_1", "paper"
	w.events = append(w.events, ev)
	w.mu.Unlock()
	if _, err := w.svc.Advance(ctx, 100, nil); err == nil || !strings.Contains(err.Error(), "record mode does not match") {
		t.Fatalf("paper-mode event accepted by a fixture coordinator: %v", err)
	}
	if _, err := New(w.svc.DB, w.fake, "live_read_only", w.svc.Sc, []byte("0123456789abcdef0123456789abcdef"), Config{}); err == nil {
		t.Fatal("coordinator started in live_read_only")
	}
}

// Concurrent readers of the matcher's state (quote path, cancel path, background sync) apply it exactly once.
func TestConcurrentMatcherSyncAppliesOnce(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 100, 12345)
	w.drain()
	w.mu.Lock()
	w.fillLocked(w.orders[id], 40, 12345, utc(t0.Add(5*time.Second)))
	w.fillLocked(w.orders[id], 60, 12340, utc(t0.Add(6*time.Second)))
	w.mu.Unlock()
	var wg sync.WaitGroup
	errs := make([]error, 12)
	for i := range errs {
		wg.Add(1)
		go func(i int) { defer wg.Done(); errs[i] = w.svc.SyncPaper(ctx) }(i)
	}
	wg.Wait()
	for _, err := range errs {
		if err != nil {
			t.Fatalf("concurrent sync failed: %v", err)
		}
	}
	if o := w.order(id); o.State != "FILLED" || w.scalar("SELECT count(*) FROM workflow.fill_refs") != 2 || w.scalar("SELECT count(*) FROM ledger.ledger_transactions") != 2 {
		t.Fatalf("state %s", o.State)
	}
}

// A matcher outage does not stop the market feed; executions it made are applied once it is readable again.
func TestMarketFeedSurvivesMatcherOutage(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 20, 12345)
	w.drain()
	w.quoteErr, w.paperDown = derr("UNAVAILABLE", "matcher down"), true
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 500)
	res := w.pump() // must not fail
	if res.Applied != 1 || res.Fills != 0 || w.order(id).State != "SUBMITTED" {
		t.Fatalf("pump during outage: %+v, order %s", res, w.order(id).State)
	}
	if n := w.scalar("SELECT count(*) FROM reference.quotes WHERE listing_id=$1 AND broker='zerodha' AND ask_paise=12345", nse); n != 1 {
		t.Fatal("read model did not advance during the outage")
	}
	// The matcher did in fact fill while it was unreachable from here.
	w.mu.Lock()
	w.fillLocked(w.orders[id], 20, 12345, utc(t0.Add(5*time.Second)))
	w.quoteErr, w.paperDown = nil, false
	w.mu.Unlock()
	if err := w.svc.SyncPaper(ctx); err != nil {
		t.Fatal(err)
	}
	if o := w.order(id); o.State != "FILLED" || o.Cumulative != 20 {
		t.Fatalf("fill made during the outage was not applied: %s", o.State)
	}
}

// E32: the shared rate gate enforces its windows per account and across the owner's accounts (no broker-switch evasion),
// and concurrent place and cancel requests leave a consistent book.
func TestE32_SharedRateGateAndConcurrentCancelPlace(t *testing.T) {
	w := newWorld(t)
	w.svc.Sc.Policy.Risk.MaxOpenOrdersPerAccount = 100
	w.svc.Sc.Policy.RateLimits.OrdersPerSecond, w.svc.Sc.Policy.RateLimits.OrdersPerMinute = 3, 6
	submitOne := func(account string, qty int64) (int, string, string) {
		pr := w.propose(account, qty, 12300)
		raw, status, err := w.svc.Submit(ctx, owner, pr.ProposalID, w.approve(pr), "rate-"+pr.ProposalID)
		if err != nil {
			t.Fatal(err)
		}
		var s struct {
			Order *Order `json:"order"`
		}
		_ = json.Unmarshal(raw, &s)
		id := ""
		if s.Order != nil {
			id = s.Order.OrderID
		}
		return status, bodyCode(raw), id
	}
	// Three orders in the same scenario second on one account are accepted; the fourth is rate limited.
	var ids []string
	for i := int64(1); i <= 3; i++ {
		status, code, id := submitOne("acct_zerodha_main", i)
		if status != 202 {
			t.Fatalf("order %d: %d %s", i, status, code)
		}
		ids = append(ids, id)
	}
	if status, code, _ := submitOne("acct_zerodha_main", 4); status != 429 || code != "RATE_LIMITED" {
		t.Fatalf("fourth order in one second: %d %s", status, code)
	}
	// Switching to the owner's other broker account in the same second does not help.
	if status, code, _ := submitOne("acct_upstox_main", 5); status != 429 || code != "RATE_LIMITED" {
		t.Fatalf("broker switch evaded the rate gate: %d %s", status, code)
	}
	// A rate-limited submit consumed nothing: no order, no reservation, approval still unused.
	if n := w.scalar("SELECT count(*) FROM workflow.orders"); n != 3 {
		t.Fatalf("%d orders", n)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.approvals WHERE consumed_at IS NULL"); n != 2 {
		t.Fatalf("%d unconsumed approvals; a denied submit must not consume one", n)
	}
	// The next scenario second opens the per-second window; the per-minute window (6) then closes after three more.
	now, _ := w.svc.Now(ctx)
	for _, b := range []string{"zerodha", "upstox"} {
		w.quoteAt(b, nse, now.Add(1500*time.Millisecond), 12340, 12345, 500, 500, true)
	}
	w.pump()
	for i, acct := range []string{"acct_upstox_main", "acct_zerodha_main", "acct_upstox_main"} {
		if status, code, _ := submitOne(acct, int64(10+i)); status != 202 {
			t.Fatalf("order after the window moved: %d %s", status, code)
		}
	}
	now, _ = w.svc.Now(ctx)
	for _, b := range []string{"zerodha", "upstox"} {
		w.quoteAt(b, nse, now.Add(1500*time.Millisecond), 12340, 12345, 500, 500, true)
	}
	w.pump()
	if status, code, _ := submitOne("acct_zerodha_main", 20); status != 429 || code != "RATE_LIMITED" {
		t.Fatalf("seventh order within a minute: %d %s", status, code)
	}
	// Concurrent cancel and dispatch of the same queued orders: each ends in exactly one consistent terminal or working state.
	var wg sync.WaitGroup
	for _, id := range ids {
		wg.Add(2)
		go func(id string) { defer wg.Done(); _, _, _ = w.svc.Cancel(ctx, owner, id, "race-cancel-"+id) }(id)
		go func() { defer wg.Done(); _, _ = w.svc.DrainOutbox(ctx) }()
	}
	wg.Wait()
	w.drain()
	for _, id := range ids {
		o := w.order(id)
		open := w.scalar("SELECT count(*) FROM workflow.reservations WHERE order_id=$1 AND status='open'", id)
		held := 0
		w.mu.Lock()
		if po, ok := w.orders[id]; ok && po.Status == "OPEN" {
			held = 1
		}
		w.mu.Unlock()
		switch o.State {
		case "CANCELLED":
			if open != 0 || held != 0 {
				t.Fatalf("%s cancelled but reservation open=%d, matcher still working=%d", id, open, held)
			}
		case "SUBMITTED":
			if open != 1 || held != 1 {
				t.Fatalf("%s working but reservation open=%d, matcher holds=%d", id, open, held)
			}
		default:
			t.Fatalf("%s ended in %s", id, o.State)
		}
	}
}

// With no working order, events are applied in chunks. A redelivered event inside a chunk is applied once, the last
// quote wins, the cursor counts every delivered event, and an `until` boundary inside a chunk is respected.
func TestMarketChunkAppliesEachEventOnce(t *testing.T) {
	w := newWorld(t)
	before := w.pump()
	for i := 0; i < 120; i++ {
		w.quote("zerodha", nse, 10+i, int64(12300+5*(i%7)), int64(12305+5*(i%7)), 500, 500)
	}
	w.mu.Lock()
	dup := map[string]any{}
	for k, v := range w.events[len(w.events)-1] {
		dup[k] = v
	}
	w.events = append(w.events, dup, dup)
	last := w.events[len(w.events)-1]
	w.mu.Unlock()
	res, err := w.svc.Advance(ctx, 500, nil)
	if err != nil {
		t.Fatal(err)
	}
	if res.Applied != 120 || res.Duplicates != 2 || res.Cursor != before.Cursor+122 {
		t.Fatalf("chunked apply: %+v (cursor before %d)", res, before.Cursor)
	}
	qs, err := w.svc.Quotes(ctx, w.svc.DB, nse)
	if err != nil {
		t.Fatal(err)
	}
	q, ok := quoteFor(qs, "zerodha")
	if !ok || q.EventID != last["event_id"] || *q.BidPaise != int64(12300+5*(119%7)) {
		t.Fatalf("read model does not hold the last quote: %+v", q)
	}
	// until falls between two events of the next chunk: only the earlier one is applied and the clock stops at until.
	w.quote("zerodha", nse, 200, 12400, 12405, 500, 500)
	w.quote("zerodha", nse, 210, 12410, 12415, 500, 500)
	until := t0.Add(205 * time.Second)
	res, err = w.svc.Advance(ctx, 500, &until)
	if err != nil || res.Applied != 1 || !res.VirtualNow.Equal(until) {
		t.Fatalf("until inside a chunk: %+v %v", res, err)
	}
	res, err = w.svc.Advance(ctx, 500, nil)
	if err != nil || res.Applied != 1 {
		t.Fatalf("resume after until: %+v %v", res, err)
	}
}

// Amendment is cancel-and-replace: a working order cannot be replaced, a closed one can be replaced once for its
// unfilled remainder with separately approved terms, and a stale order version is refused.
func TestAmendIsCancelAndReplaceWithNewApproval(t *testing.T) {
	w := newWorld(t)
	id := w.queued("acct_zerodha_main", 100, 12345)
	w.drain()
	w.quote("zerodha", nse, 5, 12340, 12345, 500, 30)
	w.pump() // 30 of 100 filled
	working := w.order(id)
	if _, err := w.svc.Replace(ctx, owner, id, ReplaceRequest{ExpectedVersion: working.Version, LimitPaise: 12350}); apiCode(err) != "ORDER_NOT_TERMINAL" {
		t.Fatalf("a working order was replaceable: %v", err)
	}
	if _, status, _ := w.svc.Cancel(ctx, owner, id, "cancel-amend-1"); status != 202 {
		t.Fatal("cancel not accepted")
	}
	w.drain()
	closed := w.order(id)
	if closed.State != "CANCELLED" || closed.Remaining != 70 {
		t.Fatalf("order after cancel: %s remaining %d", closed.State, closed.Remaining)
	}
	// The version seen before the cancel is stale now.
	if _, err := w.svc.Replace(ctx, owner, id, ReplaceRequest{ExpectedVersion: working.Version, LimitPaise: 12350}); apiCode(err) != "VERSION_CONFLICT" {
		t.Fatalf("stale version accepted: %v", err)
	}
	w.quote("zerodha", nse, 8, 12345, 12350, 500, 500)
	w.pump()
	pr, err := w.svc.Replace(ctx, owner, id, ReplaceRequest{ExpectedVersion: closed.Version, LimitPaise: 12350})
	if err != nil {
		t.Fatalf("replace: %v", err)
	}
	var doc struct {
		Terms Terms `json:"terms"`
	}
	_ = json.Unmarshal(pr.Doc, &doc)
	if pr.Status != "AWAITING_APPROVAL" || pr.ReplacesOrderID == nil || *pr.ReplacesOrderID != id || doc.Terms.Quantity != 70 || doc.Terms.LimitPaise != 12350 || doc.Terms.Side != "BUY" {
		t.Fatalf("replacement proposal: %s %+v", pr.Status, doc.Terms)
	}
	// Nothing was reserved or queued by proposing: the changed terms still need their own approval.
	if n := w.scalar("SELECT count(*) FROM workflow.orders"); n != 1 {
		t.Fatalf("%d orders before the replacement is approved", n)
	}
	if n := w.scalar("SELECT count(*) FROM workflow.reservations WHERE status='open'"); n != 0 {
		t.Fatalf("%d open reservations before approval", n)
	}
	// One live replacement per order.
	if _, err := w.svc.Replace(ctx, owner, id, ReplaceRequest{ExpectedVersion: closed.Version, LimitPaise: 12355}); apiCode(err) != "REPLACEMENT_EXISTS" {
		t.Fatalf("second live replacement: %v", err)
	}
	// The old order's approval cannot be used for the new terms.
	if _, status, raw := w.submit(pr, closed.ApprovalID, "amend-old-approval"); status == 202 {
		t.Fatalf("old approval submitted the replacement: %s", raw)
	}
	newID, status, raw := w.submit(pr, w.approve(pr), "amend-submit-1")
	if status != 202 {
		t.Fatalf("replacement submit: %d %s", status, raw)
	}
	w.drain()
	w.quote("zerodha", nse, 12, 12345, 12350, 500, 500)
	w.pump()
	if o := w.order(newID); o.State != "FILLED" || o.Cumulative != 70 {
		t.Fatalf("replacement order: %s cum %d", o.State, o.Cumulative)
	}
	if o := w.order(id); o.State != "CANCELLED" || o.Cumulative != 30 {
		t.Fatalf("original order changed: %s cum %d", o.State, o.Cumulative)
	}
	// A completely filled order has nothing to replace; a viewer cannot replace at all.
	if _, err := w.svc.Replace(ctx, owner, newID, ReplaceRequest{ExpectedVersion: w.order(newID).Version, LimitPaise: 12350}); apiCode(err) != "NOTHING_TO_REPLACE" {
		t.Fatalf("filled order replaceable: %v", err)
	}
	if _, err := w.svc.Replace(ctx, Principal{UserID: "usr_viewer", WorkspaceID: "ws_demo", Roles: []string{"viewer"}}, id, ReplaceRequest{ExpectedVersion: closed.Version, LimitPaise: 12350}); apiCode(err) != "FORBIDDEN" {
		t.Fatalf("viewer replaced an order: %v", err)
	}
}

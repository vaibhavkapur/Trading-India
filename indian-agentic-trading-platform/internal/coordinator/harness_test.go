package coordinator

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/scenario"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/store"
)

// The harness runs the real coordinator against a real PostgreSQL database
// with scripted adapters. The scripted paper matcher is deliberately NOT
// idempotent and can be told to lose acknowledgements, so the coordinator's
// own guarantees are what the tests exercise. The real components are covered
// by the adapter integration tests and the end-to-end suite.

const (
	nse = "fixture:NSE:CASH:EQ:FIXCO"
	bse = "fixture:BSE:CASH:A:FIXCO"
)

var (
	owner    = Principal{UserID: "usr_demo", WorkspaceID: "ws_demo", Roles: []string{"owner", "operator"}}
	viewer   = Principal{UserID: "usr_viewer", WorkspaceID: "ws_demo", Roles: []string{"viewer"}}
	outsider = Principal{UserID: "usr_other", WorkspaceID: "ws_other", Roles: []string{"owner"}}
	t0       = time.Date(2026, 11, 27, 3, 45, 0, 0, time.UTC)
)

type fakeOrder struct {
	ID, Client, Account, Listing, Side string
	Qty, Limit, Filled                 int64
	Status                             string
}

type world struct {
	t      *testing.T
	svc    *Service
	fake   *adapter.Fake
	mu     sync.Mutex
	events []map[string]any
	// paper matcher
	orders      map[string]*fakeOrder // by client id
	fills       []map[string]any
	entries     []map[string]any
	cash        map[string]int64
	positions   map[string]int64
	nextExec    int
	submitErr   error // returned by paper.submit
	loseAck     bool  // paper.submit records the order, then reports a timeout
	quoteErr    error
	cancelErr   error
	paperDown   bool
	submitCalls int
	// decisions
	compliance  string
	riskStatus  string
	riskBreach  bool
	routeOK     bool
	gateDenies  bool
	omsEvidence []map[string]any
}

func newWorld(t *testing.T) *world {
	t.Helper()
	pool := store.TestDB(t)
	sc, err := scenario.Load("../..", "india-demo-v1")
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Seed(context.Background(), pool, mode.Fixture, sc); err != nil {
		t.Fatal(err)
	}
	w := &world{t: t, orders: map[string]*fakeOrder{}, cash: map[string]int64{}, positions: map[string]int64{},
		compliance: "ALLOW", riskStatus: "COMPLETE", routeOK: true}
	for _, a := range sc.Accounts.Accounts {
		if a.PaperExecution {
			w.cash[a.AccountRef] = a.OpeningCashPaise // like the real matcher: cash only, no opening positions
		}
	}
	w.fake = &adapter.Fake{Handlers: map[string]func(json.RawMessage) (any, error){}}
	svc, err := New(pool, w.fake, mode.Fixture, sc, []byte("0123456789abcdef0123456789abcdef"), Config{WorkerID: "test-worker"})
	if err != nil {
		t.Fatal(err)
	}
	w.svc = svc
	w.install()
	// Broker-read snapshots for the two read-only accounts, as the MCP gateway adapter would have stored them.
	for _, a := range sc.Accounts.Accounts {
		if a.PaperExecution || a.WorkspaceID != "ws_demo" || a.AccountRef == "acct_groww_closed" {
			continue
		}
		doc := map[string]any{"schema_version": contracts.PortfolioSnapshot, "snapshot_id": "pfs_" + a.AccountRef[5:], "mode": "fixture",
			"workspace_id": a.WorkspaceID, "account_ref": a.AccountRef, "broker": a.Broker, "as_of": utc(t0),
			"cash": map[string]any{"available_paise": a.OpeningCashPaise, "reserved_paise": 0}, "holdings": []any{}, "positions": []any{},
			"coverage": map[string]any{"complete": true, "missing": []string{}},
			"source":   map[string]any{"component": cMCP, "broker": a.Broker, "native_schema": "response/v1"}, "data_rights": "synthetic"}
		if err := contracts.ValidateValue(contracts.PortfolioSnapshot, doc); err != nil {
			t.Fatal(err)
		}
		if _, err := pool.Exec(context.Background(), "INSERT INTO analytics.portfolio_snapshots (snapshot_id, workspace_id, account_ref, doc, as_of) VALUES ($1,$2,$3,$4,$5)",
			doc["snapshot_id"], a.WorkspaceID, a.AccountRef, doc, t0); err != nil {
			t.Fatal(err)
		}
	}
	// Opening quotes from all four sources for both FIXCO listings and the other held names, one second into the session.
	for _, b := range []string{"zerodha", "upstox", "groww", "dhan"} {
		w.quote(b, nse, 1, 12340, 12345, 500, 500)
		w.quote(b, bse, 1, 12340, 12350, 500, 500)
		w.quote(b, "fixture:NSE:CASH:EQ:DEMOBANK", 1, 84200, 84205, 100, 100)
		w.quote(b, "fixture:NSE:CASH:EQ:DEMOSTEEL", 1, 15600, 15605, 100, 100)
	}
	w.pump()
	return w
}

func derr(code, msg string) error {
	return &adapter.Error{Component: "fake", Op: "op", Code: code, Message: msg}
}

func decode(raw json.RawMessage) map[string]any {
	var m map[string]any
	d := json.NewDecoder(bytesReader(raw))
	d.UseNumber()
	_ = d.Decode(&m)
	return m
}

func i64(v any) int64 {
	n, _ := v.(json.Number).Int64()
	return n
}

func (w *world) install() {
	h := w.fake.Handlers
	h[cInstrument+".resolve"] = func(raw json.RawMessage) (any, error) {
		req := decode(raw)
		mk := func(l, ex string, tick, lot int64) map[string]any {
			return map[string]any{"instrument": map[string]any{"listing_id": l, "isin": "INE000F01003", "exchange": ex, "symbol": "FIXCO", "tick_paise": tick, "lot_size": lot}}
		}
		switch {
		case req["listing_id"] == nse || (req["symbol"] == "FIXCO" && req["exchange"] == "NSE"):
			return mk(nse, "NSE", 5, 1), nil
		case req["listing_id"] == bse || (req["symbol"] == "FIXCO" && req["exchange"] == "BSE"):
			return mk(bse, "BSE", 10, 5), nil
		case req["symbol"] == "FIXCO":
			native, _ := json.Marshal(map[string]any{"candidates": []any{mk(nse, "NSE", 5, 1)["instrument"], mk(bse, "BSE", 10, 5)["instrument"]}})
			return nil, &adapter.Error{Component: cInstrument, Op: "resolve", Code: "AMBIGUOUS", Message: "2 listings", Native: native}
		case req["listing_id"] == "fixture:NSE:CASH:EQ:DEMOBANK":
			return map[string]any{"instrument": map[string]any{"listing_id": req["listing_id"], "isin": "INE0DMB01017", "exchange": "NSE", "symbol": "DEMOBANK", "tick_paise": 5, "lot_size": 1}}, nil
		}
		return nil, derr("NOT_FOUND", "no active listing matches")
	}
	h[cMarket+".events"] = func(raw json.RawMessage) (any, error) {
		req := decode(raw)
		w.mu.Lock()
		defer w.mu.Unlock()
		after, limit := int(i64(req["after"])), int(i64(req["limit"]))
		end := after + limit
		if end > len(w.events) {
			end = len(w.events)
		}
		out := []any{}
		for _, e := range w.events[after:end] {
			out = append(out, e)
		}
		return map[string]any{"events": out, "next": end, "end": end == len(w.events)}, nil
	}
	h[cFees+".estimate"] = func(raw json.RawMessage) (any, error) {
		req := decode(raw)
		notional := i64(req["quantity"]) * i64(req["price_paise"])
		stt := notional / 1000 // 0.1 %, enough to make the reserve non-trivial
		return map[string]any{"total_paise": stt, "components": []any{map[string]any{"name": "stt", "amount_micro_inr": fmt.Sprintf("%d.%02d00", stt/100, stt%100)}},
			"schedule_id": "fee-fake"}, nil
	}
	h[cRouter+".route"] = func(raw json.RawMessage) (any, error) {
		req := decode(raw)
		ranked := []any{}
		for _, s := range req["snapshots"].([]any) {
			l := s.(map[string]any)["listing_id"].(string)
			ex := "NSE"
			if l == bse {
				ex = "BSE"
			}
			for _, b := range []string{"zerodha", "upstox"} {
				reasons := []any{}
				if !w.routeOK {
					reasons = []any{map[string]any{"code": "HEALTH_DEGRADED", "origin": "native", "message": "broker health degraded"}}
				}
				ranked = append(ranked, map[string]any{"broker": b, "exchange": ex, "listing_id": l, "eligible": w.routeOK, "reasons": reasons})
			}
		}
		return map[string]any{"status": "ROUTED", "selected": nil, "ranked": ranked}, nil
	}
	h[cRisk+".assess"] = func(json.RawMessage) (any, error) {
		res := map[string]any{"status": w.riskStatus, "new_breaches": []any{}, "post": map[string]any{"limits": []any{}},
			"coverage": map[string]any{"complete": w.riskStatus == "COMPLETE", "missing": []string{}}}
		if w.riskStatus != "COMPLETE" {
			res["post"] = map[string]any{"limits": []any{map[string]any{"name": "underlying_share", "state": "INDETERMINATE"}}}
			res["coverage"] = map[string]any{"complete": false, "missing": []string{"acct_dhan_main positions"}}
		}
		if w.riskBreach {
			res["new_breaches"] = []any{map[string]any{"name": "sector_concentration"}}
		}
		return res, nil
	}
	h[cCompliance+".evaluate"] = func(json.RawMessage) (any, error) {
		res := map[string]any{"decision": w.compliance, "reasons": []any{}, "policy_version_id": "pol-test"}
		if w.compliance != "ALLOW" {
			res["reasons"] = []any{map[string]any{"code": "ERR_RATE_LIMIT", "message": "window exhausted"}}
		}
		return res, nil
	}
	h[cCompliance+".kill_switch"] = func(raw json.RawMessage) (any, error) {
		return map[string]any{"active": decode(raw)["active"]}, nil
	}
	h[cAgent+".gate_propose"] = func(raw json.RawMessage) (any, error) {
		if w.gateDenies {
			return nil, derr("DENIED", "gate policy")
		}
		return map[string]any{"native_proposal_id": "gp_" + decode(raw)["canonical_terms_hash"].(string)[7:19], "native_terms_hash": "nh", "native_status": "PROPOSED", "decision": "ALLOW", "violations": []any{}}, nil
	}
	h[cAgent+".gate_approve"] = func(json.RawMessage) (any, error) {
		return map[string]any{"approval_id": "ga_1", "decision": "approve"}, nil
	}
	h[cTerminal+".preview"] = func(raw json.RawMessage) (any, error) {
		tk := decode(raw)["ticket"].(map[string]any)
		return map[string]any{"eligible": true, "charges_paise": i64(tk["quantity"]) * i64(tk["limit_paise"]) / 1000, "checks": []any{}}, nil
	}
	h[cAuth+".revoke"] = func(json.RawMessage) (any, error) { return map[string]any{"revoked": true}, nil }
	h[cOMS+".place"] = func(json.RawMessage) (any, error) {
		return map[string]any{"order": map[string]any{}, "event": map[string]any{"state": "SUBMITTED", "native_state": "OPEN"}}, nil
	}
	h[cOMS+".evidence"] = func(raw json.RawMessage) (any, error) {
		w.mu.Lock()
		w.omsEvidence = append(w.omsEvidence, decode(raw))
		w.mu.Unlock()
		return map[string]any{"event": map[string]any{}, "reconciliation_reason": nil}, nil
	}
	h[cOMS+".cancel"] = func(json.RawMessage) (any, error) { return map[string]any{}, nil }
	h[cOMS+".get_order"] = func(json.RawMessage) (any, error) { return map[string]any{"event": map[string]any{"version": 3}}, nil }
	h[cGateway+".dispatch"] = func(raw json.RawMessage) (any, error) {
		return map[string]any{"order_id": "gw_" + decode(raw)["client_id"].(string), "broker_order_id": "sim-1", "state": "ACCEPTED"}, nil
	}
	h[cGateway+".report"] = func(json.RawMessage) (any, error) { return map[string]any{"accepted": true}, nil }
	h[cGateway+".cancel"] = func(json.RawMessage) (any, error) { return map[string]any{}, nil }

	h[cPaper+".submit"] = func(raw json.RawMessage) (any, error) {
		w.mu.Lock()
		defer w.mu.Unlock()
		w.submitCalls++
		if w.paperDown {
			return nil, derr("UNAVAILABLE", "matcher down")
		}
		if w.submitErr != nil {
			return nil, w.submitErr
		}
		req := decode(raw)
		client := req["client_order_id"].(string)
		// Not idempotent, like the real component: a second submit of the same client id is a second order.
		id := fmt.Sprintf("ORD-%d", len(w.orders)+1)
		key := client
		if _, dup := w.orders[client]; dup {
			key = client + "#dup"
		}
		w.orders[key] = &fakeOrder{ID: id, Client: client, Account: req["account_ref"].(string), Listing: req["listing_id"].(string),
			Side: req["side"].(string), Qty: i64(req["quantity"]), Limit: i64(req["limit_paise"]), Status: "OPEN"}
		if w.loseAck {
			return nil, derr("UNAVAILABLE", "timeout waiting for the matcher's acknowledgement")
		}
		return map[string]any{"paper_order_id": id, "status": "OPEN"}, nil
	}
	h[cPaper+".quote"] = func(raw json.RawMessage) (any, error) {
		w.mu.Lock()
		defer w.mu.Unlock()
		if w.quoteErr != nil {
			return nil, w.quoteErr
		}
		req := decode(raw)
		out := []any{}
		for _, o := range w.orders {
			if o.Status != "OPEN" || o.Listing != req["listing_id"] {
				continue
			}
			if f := w.match(o, i64(req["bid_paise"]), i64(req["ask_paise"]), i64(req["bid_qty"]), i64(req["ask_qty"]), req["as_of"].(string)); f != nil {
				out = append(out, f)
			}
		}
		return map[string]any{"fills": out, "stale": false}, nil
	}
	h[cPaper+".cancel"] = func(raw json.RawMessage) (any, error) {
		w.mu.Lock()
		defer w.mu.Unlock()
		if w.cancelErr != nil {
			return nil, w.cancelErr
		}
		for _, o := range w.orders {
			if o.ID == decode(raw)["paper_order_id"] {
				if o.Status != "OPEN" {
					return nil, derr("CONFLICT", "order is "+o.Status)
				}
				o.Status = "CANCELLED"
				return map[string]any{"status": "CANCELLED", "remaining_quantity": o.Qty - o.Filled}, nil
			}
		}
		return nil, derr("NOT_FOUND", "no such paper order")
	}
	h[cPaper+".state"] = func(json.RawMessage) (any, error) {
		w.mu.Lock()
		defer w.mu.Unlock()
		if w.paperDown {
			return nil, derr("UNAVAILABLE", "matcher down")
		}
		accounts, positions, orders := []any{}, []any{}, []any{}
		for a, c := range w.cash {
			accounts = append(accounts, map[string]any{"account_ref": a, "cash_paise": c, "reserved_paise": 0})
		}
		for k, q := range w.positions {
			var a, l string
			for i := range k {
				if k[i] == '|' {
					a, l = k[:i], k[i+1:]
				}
			}
			positions = append(positions, map[string]any{"account_ref": a, "listing_id": l, "quantity": q})
		}
		for _, o := range w.orders {
			orders = append(orders, map[string]any{"client_order_id": o.Client, "paper_order_id": o.ID, "status": o.Status, "filled_quantity": o.Filled})
		}
		fills := append([]map[string]any(nil), w.fills...)
		entries := append([]map[string]any(nil), w.entries...)
		return map[string]any{"accounts": accounts, "positions": positions, "ledger_entries": entries, "orders": orders, "fills": fills}, nil
	}
}

// match fills an order against one quote: buy at the ask, sell at the bid, up to the displayed size.
func (w *world) match(o *fakeOrder, bid, ask, bidQty, askQty int64, at string) map[string]any {
	price, size := ask, askQty
	if o.Side == "SELL" {
		price, size = bid, bidQty
	}
	if (o.Side == "BUY" && price > o.Limit) || (o.Side == "SELL" && price < o.Limit) || size <= 0 {
		return nil
	}
	qty := o.Qty - o.Filled
	if qty > size {
		qty = size
	}
	return w.fillLocked(o, qty, price, at)
}

func (w *world) fillLocked(o *fakeOrder, qty, price int64, at string) map[string]any {
	w.nextExec++
	exec := fmt.Sprintf("FILL-%04d", w.nextExec)
	o.Filled += qty
	if o.Filled == o.Qty {
		o.Status = "FILLED"
	}
	amount := qty * price
	cashAcct, posAcct := "cash:"+o.Account, "position:"+o.Account+":"+o.Listing
	debit, credit := posAcct, cashAcct
	if o.Side == "BUY" {
		w.cash[o.Account] -= amount
		w.positions[o.Account+"|"+o.Listing] += qty
	} else {
		w.cash[o.Account] += amount
		w.positions[o.Account+"|"+o.Listing] -= qty
		debit, credit = cashAcct, posAcct
	}
	for i, side := range []string{debit, credit} {
		e := map[string]any{"schema_version": contracts.LedgerEntry, "entry_id": fmt.Sprintf("%s-%d", exec, i), "transaction_id": "TX-" + exec,
			"mode": "fixture", "ledger_account": side, "currency": "INR", "debit_paise": int64(0), "credit_paise": int64(0),
			"event_lineage": []any{map[string]any{"kind": "fill", "id": exec, "hash": nil}}, "posted_at": at}
		if i == 0 {
			e["debit_paise"] = amount
		} else {
			e["credit_paise"] = amount
		}
		w.entries = append(w.entries, e)
	}
	f := map[string]any{"execution_id": exec, "client_order_id": o.Client, "paper_order_id": o.ID, "listing_id": o.Listing,
		"account_ref": o.Account, "side": o.Side, "quantity": qty, "price_paise": price, "executed_at": at}
	w.fills = append(w.fills, f)
	return f
}

// quote appends a quote event at T0+sec for one broker source.
func (w *world) quote(broker, listing string, sec int, bid, ask, bidQty, askQty int64) {
	w.quoteAt(broker, listing, t0.Add(time.Duration(sec)*time.Second), bid, ask, bidQty, askQty, true)
}

func (w *world) quoteAt(broker, listing string, at time.Time, bid, ask, bidQty, askQty int64, withAsk bool) string {
	w.mu.Lock()
	defer w.mu.Unlock()
	id := fmt.Sprintf("evt_test_%06d", len(w.events)+1)
	payload := map[string]any{"listing_id": listing, "bid_paise": bid, "ask_paise": ask, "bid_qty": bidQty, "ask_qty": askQty, "last_paise": bid, "exchange_sequence": nil}
	if !withAsk {
		payload["ask_paise"], payload["ask_qty"] = nil, nil
	}
	w.events = append(w.events, map[string]any{"schema_version": contracts.Event, "event_id": id, "event_type": "quote.observed", "mode": "fixture",
		"workspace_id": "ws_demo", "scenario_id": "india-demo-v1", "correlation_id": "test", "causation_id": nil,
		"occurred_at": utc(at), "received_at": utc(at.Add(35 * time.Millisecond)),
		"source": map[string]any{"component": cMarket, "broker": broker, "native_schema": "mda.market_event/v1"}, "data_rights": "synthetic", "payload": payload})
	return id
}

func (w *world) pump() AdvanceResult {
	w.t.Helper()
	res, err := w.svc.Advance(context.Background(), 10000, nil)
	if err != nil {
		w.t.Fatalf("advance: %v", err)
	}
	return res
}

func (w *world) req(account, listing, side string, qty, limit int64) PreviewRequest {
	return PreviewRequest{AccountRef: account, ListingID: listing, Side: side, Quantity: qty, OrderType: "LIMIT", Product: "DELIVERY", TIF: "DAY", LimitPaise: limit}
}

func (w *world) propose(account string, qty, limit int64) *Proposal {
	w.t.Helper()
	pr, err := w.svc.Preview(context.Background(), owner, w.req(account, nse, "BUY", qty, limit))
	if err != nil {
		doc := ""
		if pr != nil {
			doc = string(pr.Doc)
			if i := strings.Index(doc, "rejection_reasons"); i >= 0 {
				doc = doc[i:]
			}
		}
		w.t.Fatalf("preview: %v %.600s", err, doc)
	}
	return pr
}

func (w *world) approve(pr *Proposal) string {
	w.t.Helper()
	raw, status, err := w.svc.Approve(context.Background(), owner, pr.ProposalID, *pr.TermsHash, "approve-"+pr.ProposalID)
	if err != nil || status != 200 {
		w.t.Fatalf("approve: status %d err %v body %s", status, err, raw)
	}
	var a Approval
	_ = json.Unmarshal(raw, &a)
	return a.ApprovalID
}

func (w *world) submit(pr *Proposal, approvalID, key string) (string, int, json.RawMessage) {
	w.t.Helper()
	raw, status, err := w.svc.Submit(context.Background(), owner, pr.ProposalID, approvalID, key)
	if err != nil {
		w.t.Fatalf("submit: %v", err)
	}
	var s struct {
		Order *Order `json:"order"`
	}
	_ = json.Unmarshal(raw, &s)
	id := ""
	if s.Order != nil {
		id = s.Order.OrderID
	}
	return id, status, raw
}

// queued takes an order from preview to the durable queue.
func (w *world) queued(account string, qty, limit int64) string {
	w.t.Helper()
	pr := w.propose(account, qty, limit)
	id, status, raw := w.submit(pr, w.approve(pr), "order-"+pr.ProposalID)
	if status != 202 {
		w.t.Fatalf("submit status %d: %s", status, raw)
	}
	return id
}

func (w *world) drain() {
	w.t.Helper()
	if _, err := w.svc.DrainOutbox(context.Background()); err != nil {
		w.t.Fatalf("outbox: %v", err)
	}
}

func (w *world) order(id string) *Order {
	w.t.Helper()
	o, err := scanOrder(w.svc.DB.QueryRow(context.Background(), "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", id))
	if err != nil {
		w.t.Fatal(err)
	}
	return o
}

func (w *world) scalar(sql string, args ...any) int64 {
	w.t.Helper()
	var n int64
	if err := w.svc.DB.QueryRow(context.Background(), sql, args...).Scan(&n); err != nil {
		w.t.Fatal(err)
	}
	return n
}

func apiCode(err error) string {
	if ae, ok := err.(*APIError); ok {
		return ae.Code
	}
	return ""
}

func bodyCode(raw json.RawMessage) string {
	var b struct {
		Error *APIError `json:"error"`
	}
	_ = json.Unmarshal(raw, &b)
	if b.Error == nil {
		return ""
	}
	return b.Error.Code
}

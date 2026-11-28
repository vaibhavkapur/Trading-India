package venue_test

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/approval"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/venue"
)

type world struct {
	t     *testing.T
	clk   *clock.Fixture
	v     *venue.Venue
	signs *approval.Service
	n     int
}

func newWorld(t *testing.T, dir string) *world {
	t.Helper()
	clk := clock.NewFixture(testkit.Base, false)
	bundle, fees := testkit.Bundle(t), testkit.Fees(t)
	v, err := venue.New(venue.Config{
		Clock: clk, FixturesDir: dir, TradingDate: bundle.TradingDate,
		Charges: func(at time.Time, exchange, product, side string, turnover int64) *int64 {
			if est := fees.Estimate(bundle.TradingDate(at), exchange, product, side, turnover); est != nil {
				return &est.TotalPaise
			}
			return nil
		},
	})
	if err != nil {
		t.Fatalf("venue: %v", err)
	}
	signs, err := approval.NewService(testkit.Secret)
	if err != nil {
		t.Fatal(err)
	}
	return &world{t: t, clk: clk, v: v, signs: signs}
}

// permit goes through the real approval path: there is no other way to get one.
func (w *world) permit(key, side string, qty, limit int64) (approval.ExecutionPermit, venue.OrderRequest) {
	w.t.Helper()
	w.n++
	rec, _ := w.v.Instrument(key)
	q, _ := w.v.Quote(key)
	p := testkit.Proposal(testkit.Spec{ID: "prop-" + string(rune('a'+w.n)), Instrument: rec.Instrument, Quote: q,
		Side: side, Product: "CNC", Quantity: qty, LimitPaise: limit, Now: w.clk.Now()})
	approvalID := "apr_" + string(rune('a'+w.n))
	a, token, err := w.signs.Issue(&p, approvalID, "demo-user", contract.DecisionApprove, w.clk.Now(), time.Minute)
	if err != nil {
		w.t.Fatal(err)
	}
	clientID := "ATP-" + approvalID
	permit, e := w.signs.Redeem(token, &a, &p, w.clk.Now(), "exe_1", clientID)
	if e != nil {
		w.t.Fatal(e)
	}
	return permit, venue.OrderRequest{ClientOrderID: clientID, TermsHash: p.TermsHash, InstrumentKey: key,
		Side: side, Product: "CNC", OrderType: "LIMIT", Quantity: qty, LimitPricePaise: &limit}
}

func (w *world) place(key, side string, qty, limit int64) venue.Order {
	w.t.Helper()
	permit, req := w.permit(key, side, qty, limit)
	o, err := w.v.PlaceOrder(permit, req)
	if err != nil {
		w.t.Fatalf("place: %v", err)
	}
	return o
}

func TestOrderWriteRequiresAPermitForTheseExactTerms(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	permit, req := w.permit("NSE:MERUBANK", "BUY", 10, 245050)

	if _, err := w.v.PlaceOrder(approval.ExecutionPermit{}, req); !errors.Is(err, venue.ErrPermit) {
		t.Fatalf("a zero permit placed an order: %v", err)
	}
	otherTerms := req
	otherTerms.TermsHash = contract.Digest([]byte("other terms"))
	if _, err := w.v.PlaceOrder(permit, otherTerms); !errors.Is(err, venue.ErrPermit) {
		t.Fatalf("a permit was accepted for different terms: %v", err)
	}
	otherID := req
	otherID.ClientOrderID = "ATP-something-else"
	if _, err := w.v.PlaceOrder(permit, otherID); !errors.Is(err, venue.ErrPermit) {
		t.Fatalf("a permit was accepted for a second order identity: %v", err)
	}
	if orders, _ := w.v.Orders(); len(orders) != 0 {
		t.Fatal("a refused write created an order")
	}

	first, err := w.v.PlaceOrder(permit, req)
	if err != nil || first.Status != contract.StatusComplete {
		t.Fatalf("place: %v %+v", err, first)
	}
	// The write is idempotent on the client order ID.
	second, err := w.v.PlaceOrder(permit, req)
	if err != nil || second.VenueOrderID != first.VenueOrderID {
		t.Fatalf("repeat: %v", err)
	}
	if orders, _ := w.v.Orders(); len(orders) != 1 {
		t.Fatalf("%d orders after a repeated write", len(orders))
	}
	funds, _ := w.v.Funds()
	if funds.CashPaise != 50000000-2450500-2909 {
		t.Fatalf("cash moved twice: %d", funds.CashPaise)
	}
}

func TestLimitOrdersRestUntilTheMarketComesToThem(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	o := w.place("NSE:MERUBANK", "BUY", 10, 244000) // ask is 245050
	if o.Status != contract.StatusOpen || o.FilledQuantity != 0 || o.ChargesPaise != nil {
		t.Fatalf("resting order: %+v", o)
	}
	funds, _ := w.v.Funds()
	if funds.BlockedPaise != 10*244000 || funds.AvailablePaise != 50000000-10*244000 || funds.CashPaise != 50000000 {
		t.Fatalf("funds %+v", funds)
	}
	if err := w.v.SetFaults(venue.Faults{PriceShiftBps: -100}); err != nil {
		t.Fatal(err)
	}
	q, _ := w.v.Quote("NSE:MERUBANK")
	filled, found, err := w.v.OrderByClientID(o.ClientOrderID)
	if err != nil || !found || filled.Status != contract.StatusComplete {
		t.Fatalf("after the market moved: %v %+v", err, filled)
	}
	// It fills at the ask, which is better than the limit, never worse.
	if *filled.AvgFillPricePaise != q.AskPaise || q.AskPaise > 244000 {
		t.Fatalf("filled at %d with ask %d", *filled.AvgFillPricePaise, q.AskPaise)
	}
	if q.AskPaise%5 != 0 {
		t.Fatalf("shifted price %d is off the tick", q.AskPaise)
	}
}

func TestSellReducesHoldingsAndCreditsCashNetOfCharges(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	o := w.place("NSE:MERUBANK", "SELL", 15, 245000)
	if o.Status != contract.StatusComplete || o.ChargesPaise == nil {
		t.Fatalf("%+v", o)
	}
	funds, _ := w.v.Funds()
	if funds.CashPaise != 50000000+15*245000-*o.ChargesPaise {
		t.Fatalf("cash %d", funds.CashPaise)
	}
	pf, _ := w.v.PortfolioFor(o.ISIN)
	if pf.HeldQuantity != 25 {
		t.Fatalf("held %d", pf.HeldQuantity)
	}
	positions, _ := w.v.Positions()
	if len(positions) != 1 || positions[0].NetQuantity != -15 || positions[0].SellQuantity != 15 {
		t.Fatalf("positions %+v", positions)
	}
}

func TestVenueRejectsWhatItCanSeeIsWrong(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	for name, tc := range map[string]struct {
		key, side  string
		qty, limit int64
		reason     string
	}{
		"more than cash": {"NSE:MERUBANK", "BUY", 300, 245050, "INSUFFICIENT_FUNDS"},
		"more than held": {"NSE:MERUBANK", "SELL", 41, 245000, "INSUFFICIENT_HOLDINGS"},
		"not tradable":   {"NSE:GANGAFIN", "BUY", 1, 10000, "INSTRUMENT_NOT_TRADABLE"},
		"derivative":     {"NFO:MERUBANK26DECFUT", "BUY", 550, 246560, "SEGMENT_UNSUPPORTED"},
	} {
		o := w.place(tc.key, tc.side, tc.qty, tc.limit)
		if o.Status != contract.StatusRejected || o.RejectReason != tc.reason || o.FilledQuantity != 0 {
			t.Errorf("%s: %+v", name, o)
		}
	}
	funds, _ := w.v.Funds()
	if funds.CashPaise != 50000000 || funds.BlockedPaise != 0 {
		t.Fatalf("rejected orders moved money: %+v", funds)
	}
	if w.v.DayNotional("2026-11-27") != 0 {
		t.Fatal("rejected orders must not count towards the daily total")
	}
	if w.v.OrdersSince(testkit.Base.Add(-time.Second)) != 4 {
		t.Fatal("rejected orders still count towards the order rate")
	}
}

func TestSubmitFaults(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	for fault, wantErr := range map[string]error{
		venue.FaultUnavailable:         venue.ErrUnavailable,
		venue.FaultTimeoutBeforeAccept: venue.ErrAmbiguous,
		venue.FaultTimeoutAfterAccept:  venue.ErrAmbiguous,
	} {
		if err := w.v.SetFaults(venue.Faults{SubmitFault: fault}); err != nil {
			t.Fatal(err)
		}
		permit, req := w.permit("NSE:MERUSTEEL", "BUY", 1, 14235)
		_, err := w.v.PlaceOrder(permit, req)
		if !errors.Is(err, wantErr) {
			t.Fatalf("%s: %v", fault, err)
		}
		_, found, _ := w.v.OrderByClientID(req.ClientOrderID)
		if want := fault == venue.FaultTimeoutAfterAccept; found != want {
			t.Fatalf("%s: order exists=%v, want %v", fault, found, want)
		}
	}
	if err := w.v.SetFaults(venue.Faults{StatusUnavailable: true}); err != nil {
		t.Fatal(err)
	}
	if _, _, err := w.v.OrderByClientID("ATP-x"); !errors.Is(err, venue.ErrUnavailable) {
		t.Fatalf("status fault: %v", err)
	}
	for _, bad := range []venue.Faults{{SubmitFault: "NOPE"}, {PriceShiftBps: 5000}, {MaxFillPerMatch: -1}} {
		if err := w.v.SetFaults(bad); err == nil {
			t.Errorf("%+v should be refused", bad)
		}
	}
}

func TestQuoteTimestampsAreDistinctAndFreezeAges(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	q, err := w.v.Quote("NSE:MERUBANK")
	if err != nil {
		t.Fatal(err)
	}
	if !q.Synthetic || q.Source != "fixture:synthetic-quotes" {
		t.Fatalf("quote provenance: %+v", q)
	}
	if got := testkit.Base.Sub(q.ExchangeTS); got != 400*time.Millisecond {
		t.Fatalf("exchange timestamp is %s behind", got)
	}
	if got := q.ReceivedAt.Sub(q.ExchangeTS); got != 120*time.Millisecond {
		t.Fatalf("receive lag %s", got)
	}
	_ = w.v.SetFaults(venue.Faults{FreezeQuotes: true})
	w.clk.Advance(30 * time.Second)
	frozen, _ := w.v.Quote("NSE:MERUBANK")
	if !frozen.ExchangeTS.Equal(q.ExchangeTS) {
		t.Fatal("a frozen feed must keep its old timestamp")
	}
	_ = w.v.SetFaults(venue.Faults{})
	live, _ := w.v.Quote("NSE:MERUBANK")
	if got := w.clk.Now().Sub(live.ExchangeTS); got != 400*time.Millisecond {
		t.Fatalf("after unfreezing the quote is %s old", got)
	}
	if _, err := w.v.Quote("NSE:GANGAFIN"); !errors.Is(err, venue.ErrNotFound) {
		t.Fatalf("missing quote: %v", err)
	}
	if _, err := w.v.Quote("NSE:NOSUCH"); !errors.Is(err, venue.ErrNotFound) {
		t.Fatalf("unknown instrument: %v", err)
	}
	_ = w.v.SetFaults(venue.Faults{QuotesUnavailable: true})
	if _, err := w.v.Quote("NSE:MERUBANK"); !errors.Is(err, venue.ErrUnavailable) {
		t.Fatalf("feed down: %v", err)
	}
}

func TestSearchRanksExactMatchesFirstAndNeverGuesses(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	keys := func(rs []venue.SearchResult) string {
		var out []string
		for _, r := range rs {
			out = append(out, r.InstrumentKey+"/"+r.MatchType)
		}
		return strings.Join(out, " ")
	}
	for query, want := range map[string]string{
		"NSE:MERUBANK": "NSE:MERUBANK/EXACT_KEY",
		"merubank":     "BSE:MERUBANK/EXACT_SYMBOL NSE:MERUBANK/EXACT_SYMBOL NFO:MERUBANK26DECFUT/SYMBOL_PREFIX",
		"MERU":         "BSE:MERUBANK/SYMBOL_PREFIX BSE:MERUSTEEL/SYMBOL_PREFIX NFO:MERUBANK26DECFUT/SYMBOL_PREFIX NSE:MERUBANK/SYMBOL_PREFIX NSE:MERUMOTORS/SYMBOL_PREFIX NSE:MERUPOWER/SYMBOL_PREFIX NSE:MERUSTEEL/SYMBOL_PREFIX",
		"infotech":     "NSE:NILAINFO/NAME",
		"zzz":          "",
		"":             "",
	} {
		if got := keys(w.v.Search(query, "")); got != want {
			t.Errorf("search %q:\n got %s\nwant %s", query, got, want)
		}
	}
	if got := keys(w.v.Search("MERUBANK", "nse")); got != "NSE:MERUBANK/EXACT_SYMBOL" {
		t.Errorf("exchange filter: %s", got)
	}
}

func TestSnapshotRestoreRoundTrip(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	w.place("NSE:MERUBANK", "BUY", 10, 245050)
	w.place("NSE:MERUSTEEL", "BUY", 5, 14000) // rests
	snap := w.v.Snapshot()

	other := newWorld(t, testkit.FixturesDir())
	other.n = w.n // keep client order IDs distinct from the restored ones
	other.v.Restore(snap)
	a, _ := w.v.Orders()
	b, _ := other.v.Orders()
	if len(b) != 2 || b[0].VenueOrderID != a[0].VenueOrderID || b[1].Status != contract.StatusOpen {
		t.Fatalf("orders not restored: %+v", b)
	}
	fa, _ := w.v.Funds()
	fb, _ := other.v.Funds()
	if fa != fb {
		t.Fatalf("funds %+v vs %+v", fa, fb)
	}
	next := other.place("NSE:MERUMOTORS", "BUY", 1, 98745)
	if next.VenueOrderID != "PV00000003" {
		t.Fatalf("order sequence was not restored: %s", next.VenueOrderID)
	}
	if err := other.v.Reset(); err != nil {
		t.Fatal(err)
	}
	if orders, _ := other.v.Orders(); len(orders) != 0 {
		t.Fatal("reset kept orders")
	}
}

func TestFixturesMustBeMarkedSynthetic(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{"instruments.json", "quotes.json", "portfolio.json"} {
		raw, err := os.ReadFile(filepath.Join(testkit.FixturesDir(), name))
		if err != nil {
			t.Fatal(err)
		}
		if name == "portfolio.json" {
			raw = []byte(strings.Replace(string(raw), `"synthetic": true`, `"synthetic": false`, 1))
		}
		if err := os.WriteFile(filepath.Join(dir, name), raw, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	clk := clock.NewFixture(testkit.Base, false)
	_, err := venue.New(venue.Config{Clock: clk, FixturesDir: dir,
		TradingDate: func(time.Time) string { return "2026-11-27" },
		Charges:     func(time.Time, string, string, string, int64) *int64 { return nil }})
	if err == nil || !strings.Contains(err.Error(), "synthetic") {
		t.Fatalf("a portfolio not marked synthetic must be refused: %v", err)
	}
}

func TestFixturesCarryNoRealIdentifiers(t *testing.T) {
	w := newWorld(t, testkit.FixturesDir())
	for _, r := range w.v.Search("M", "") {
		_ = r
	}
	for _, key := range []string{"NSE:MERUBANK", "NSE:NILAINFO", "NSE:PROMPTINJ"} {
		rec, ok := w.v.Instrument(key)
		if !ok {
			t.Fatalf("%s missing", key)
		}
		// Synthetic ISINs use the reserved-looking issuer code 0SYN.
		if rec.ISIN == nil || !strings.HasPrefix(*rec.ISIN, "INE0SYN") {
			t.Fatalf("%s has ISIN %v, which is not in the synthetic range", key, rec.ISIN)
		}
	}
	if w.v.AccountID() != "PAPER-0001" {
		t.Fatalf("account %s", w.v.AccountID())
	}
}

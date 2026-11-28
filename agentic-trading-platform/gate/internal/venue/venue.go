// Package venue is the fixture stand-in for the services this project will
// later reach through adapters: an instrument master, a market-data feed, a
// broker portfolio and a paper order book.
//
// Reads are exposed over HTTP as read-only tools. Order placement is not: the
// only write path is PlaceOrder, which is callable in-process and demands a
// permit that only a redeemed human approval can produce.
package venue

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/approval"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

var (
	// ErrNotFound means the venue definitely has no such record.
	ErrNotFound = errors.New("not found")
	// ErrUnavailable means the request definitely did not take effect.
	ErrUnavailable = errors.New("source unavailable")
	// ErrAmbiguous means an order write may or may not have landed.
	ErrAmbiguous = errors.New("order outcome unknown")
	// ErrPermit means PlaceOrder was called without a valid, matching permit.
	ErrPermit = errors.New("a valid execution permit for these exact terms is required")
)

// Submit faults.
const (
	FaultNone                = ""
	FaultReject              = "REJECT"
	FaultUnavailable         = "UNAVAILABLE"
	FaultTimeoutBeforeAccept = "TIMEOUT_BEFORE_ACCEPT"
	FaultTimeoutAfterAccept  = "TIMEOUT_AFTER_ACCEPT"
)

// Search match types, strongest first.
const (
	MatchExactKey    = "EXACT_KEY"
	MatchExactSymbol = "EXACT_SYMBOL"
	MatchPrefix      = "SYMBOL_PREFIX"
	MatchName        = "NAME"
)

// InstrumentRecord is an instrument master entry.
type InstrumentRecord struct {
	contract.Instrument
	Tradable  bool   `json:"tradable"`
	ScripCode string `json:"scrip_code,omitempty"`
}

// SearchResult is an instrument plus how it matched the query.
type SearchResult struct {
	InstrumentRecord
	MatchType string `json:"match_type"`
}

type quoteFixture struct {
	InstrumentKey     string `json:"instrument_key"`
	BidPaise          int64  `json:"bid_paise"`
	AskPaise          int64  `json:"ask_paise"`
	LTPPaise          int64  `json:"ltp_paise"`
	PrevClosePaise    int64  `json:"prev_close_paise"`
	LowerCircuitPaise int64  `json:"lower_circuit_paise"`
	UpperCircuitPaise int64  `json:"upper_circuit_paise"`
}

// Holding is a demat holding, keyed by ISIN because holdings are not
// exchange-specific.
type Holding struct {
	ISIN          string `json:"isin"`
	Quantity      int64  `json:"quantity"`
	AvgPricePaise int64  `json:"avg_price_paise"`
}

// Funds is the cash view of the paper account.
type Funds struct {
	CashPaise      int64 `json:"cash_paise"`
	BlockedPaise   int64 `json:"blocked_paise"` // reserved by working buy orders
	AvailablePaise int64 `json:"available_paise"`
}

// Position is the net quantity traded today in one instrument.
type Position struct {
	InstrumentKey string `json:"instrument_key"`
	Product       string `json:"product"`
	NetQuantity   int64  `json:"net_quantity"`
	BuyQuantity   int64  `json:"buy_quantity"`
	SellQuantity  int64  `json:"sell_quantity"`
}

// Order is a paper order as the venue holds it.
type Order struct {
	ClientOrderID     string          `json:"client_order_id"`
	VenueOrderID      string          `json:"venue_order_id"`
	TermsHash         string          `json:"terms_hash"`
	InstrumentKey     string          `json:"instrument_key"`
	Exchange          string          `json:"exchange"`
	ISIN              *string         `json:"isin"`
	Side              string          `json:"side"`
	Product           string          `json:"product"`
	OrderType         string          `json:"order_type"`
	Quantity          int64           `json:"quantity"`
	LimitPricePaise   *int64          `json:"limit_price_paise"`
	Status            string          `json:"status"`
	FilledQuantity    int64           `json:"filled_quantity"`
	AvgFillPricePaise *int64          `json:"avg_fill_price_paise"`
	ChargesPaise      *int64          `json:"charges_paise"`
	Fills             []contract.Fill `json:"fills"`
	RejectReason      string          `json:"reject_reason,omitempty"`
	TradingDate       string          `json:"trading_date"`
	PlacedAt          time.Time       `json:"placed_at"`
	UpdatedAt         time.Time       `json:"updated_at"`
}

// OrderRequest is what the gate asks the venue to place.
type OrderRequest struct {
	ClientOrderID   string
	TermsHash       string
	InstrumentKey   string
	Side            string
	Product         string
	OrderType       string
	Quantity        int64
	LimitPricePaise *int64
}

// Faults are fixture-mode failure injections. They are held in memory only.
type Faults struct {
	QuotesUnavailable    bool   `json:"quotes_unavailable"`
	FreezeQuotes         bool   `json:"freeze_quotes"`
	PriceShiftBps        int64  `json:"price_shift_bps"`
	PortfolioUnavailable bool   `json:"portfolio_unavailable"`
	SubmitFault          string `json:"submit_fault"`
	StatusUnavailable    bool   `json:"status_unavailable"`
	MaxFillPerMatch      int64  `json:"max_fill_per_match"`
}

// State is the durable part of the venue.
type State struct {
	CashPaise int64     `json:"cash_paise"`
	Holdings  []Holding `json:"holdings"`
	Orders    []Order   `json:"orders"`
	OrderSeq  int64     `json:"order_seq"`
	FillSeq   int64     `json:"fill_seq"`
}

// Config wires the venue to its collaborators.
type Config struct {
	Clock       clock.Clock
	FixturesDir string
	// Charges estimates charges on a cumulative filled turnover, or returns
	// nil when they are unknown.
	Charges func(at time.Time, exchange, product, side string, turnoverPaise int64) *int64
	// TradingDate maps an instant to the local date that daily totals use.
	TradingDate func(time.Time) string
}

// Venue is safe for concurrent use.
type Venue struct {
	mu  sync.Mutex
	cfg Config

	instruments map[string]InstrumentRecord
	keys        []string
	quotes      map[string]quoteFixture
	quoteSource string
	quoteAge    time.Duration
	receiveLag  time.Duration

	accountID   string
	principalID string
	source      string

	cash     int64
	holdings map[string]*Holding
	orders   map[string]*Order
	orderIDs []string
	orderSeq int64
	fillSeq  int64

	faults   Faults
	frozenAt time.Time
}

func readJSON(path string, v any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if err := json.Unmarshal(raw, v); err != nil {
		return fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	return nil
}

// New loads the fixture world. It refuses fixtures that are not marked
// synthetic, so real data cannot be dropped in by accident.
func New(cfg Config) (*Venue, error) {
	if cfg.Clock == nil || cfg.TradingDate == nil || cfg.Charges == nil {
		return nil, errors.New("venue: clock, trading date and charges are required")
	}
	v := &Venue{cfg: cfg}
	if err := v.load(); err != nil {
		return nil, err
	}
	return v, nil
}

func (v *Venue) load() error {
	var inst struct {
		SchemaVersion string             `json:"schema_version"`
		Synthetic     bool               `json:"synthetic"`
		Instruments   []InstrumentRecord `json:"instruments"`
	}
	if err := readJSON(filepath.Join(v.cfg.FixturesDir, "instruments.json"), &inst); err != nil {
		return fmt.Errorf("load instruments: %w", err)
	}
	var qf struct {
		SchemaVersion string         `json:"schema_version"`
		Synthetic     bool           `json:"synthetic"`
		Source        string         `json:"source"`
		QuoteAgeMs    int64          `json:"quote_age_ms"`
		ReceiveLagMs  int64          `json:"receive_lag_ms"`
		Quotes        []quoteFixture `json:"quotes"`
	}
	if err := readJSON(filepath.Join(v.cfg.FixturesDir, "quotes.json"), &qf); err != nil {
		return fmt.Errorf("load quotes: %w", err)
	}
	var pf struct {
		SchemaVersion string    `json:"schema_version"`
		Synthetic     bool      `json:"synthetic"`
		Source        string    `json:"source"`
		AccountID     string    `json:"account_id"`
		PrincipalID   string    `json:"principal_id"`
		CashPaise     int64     `json:"cash_paise"`
		Holdings      []Holding `json:"holdings"`
	}
	if err := readJSON(filepath.Join(v.cfg.FixturesDir, "portfolio.json"), &pf); err != nil {
		return fmt.Errorf("load portfolio: %w", err)
	}
	for name, f := range map[string]struct {
		version   string
		synthetic bool
	}{
		"instruments.json": {inst.SchemaVersion, inst.Synthetic},
		"quotes.json":      {qf.SchemaVersion, qf.Synthetic},
		"portfolio.json":   {pf.SchemaVersion, pf.Synthetic},
	} {
		if f.version != contract.SchemaVersion {
			return fmt.Errorf("%s: schema_version %q is not supported", name, f.version)
		}
		if !f.synthetic {
			return fmt.Errorf("%s: fixtures must be marked synthetic", name)
		}
	}

	instruments := map[string]InstrumentRecord{}
	var keys []string
	for _, rec := range inst.Instruments {
		if rec.InstrumentKey != rec.Exchange+":"+rec.Symbol || rec.LotSize <= 0 || rec.TickSizePaise <= 0 {
			return fmt.Errorf("instruments.json: %q is malformed", rec.InstrumentKey)
		}
		if _, dup := instruments[rec.InstrumentKey]; dup {
			return fmt.Errorf("instruments.json: duplicate %q", rec.InstrumentKey)
		}
		instruments[rec.InstrumentKey] = rec
		keys = append(keys, rec.InstrumentKey)
	}
	sort.Strings(keys)

	quotes := map[string]quoteFixture{}
	for _, q := range qf.Quotes {
		rec, ok := instruments[q.InstrumentKey]
		if !ok {
			return fmt.Errorf("quotes.json: %q is not in the instrument master", q.InstrumentKey)
		}
		if q.BidPaise <= 0 || q.AskPaise < q.BidPaise || q.LTPPaise <= 0 ||
			q.LowerCircuitPaise <= 0 || q.UpperCircuitPaise < q.LowerCircuitPaise {
			return fmt.Errorf("quotes.json: %q has inconsistent prices", q.InstrumentKey)
		}
		for _, px := range []int64{q.BidPaise, q.AskPaise, q.LTPPaise} {
			if px%rec.TickSizePaise != 0 {
				return fmt.Errorf("quotes.json: %q has a price off its tick size", q.InstrumentKey)
			}
		}
		quotes[q.InstrumentKey] = q
	}
	if pf.AccountID == "" || pf.PrincipalID == "" || pf.CashPaise < 0 || qf.QuoteAgeMs < 0 || qf.ReceiveLagMs < 0 {
		return errors.New("fixtures: portfolio account or quote timing is malformed")
	}
	holdings := map[string]*Holding{}
	for _, h := range pf.Holdings {
		if h.ISIN == "" || h.Quantity < 0 {
			return errors.New("portfolio.json: holding is malformed")
		}
		copied := h
		holdings[h.ISIN] = &copied
	}

	v.instruments, v.keys, v.quotes = instruments, keys, quotes
	v.quoteSource = qf.Source
	v.quoteAge = time.Duration(qf.QuoteAgeMs) * time.Millisecond
	v.receiveLag = time.Duration(qf.ReceiveLagMs) * time.Millisecond
	v.accountID, v.principalID, v.source = pf.AccountID, pf.PrincipalID, pf.Source
	v.cash, v.holdings = pf.CashPaise, holdings
	v.orders, v.orderIDs, v.orderSeq, v.fillSeq = map[string]*Order{}, nil, 0, 0
	v.faults, v.frozenAt = Faults{}, time.Time{}
	return nil
}

// Reset reloads the fixtures, discarding orders, fills and faults.
func (v *Venue) Reset() error {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.load()
}

// AccountID is the single paper account this venue serves.
func (v *Venue) AccountID() string { return v.accountID }

// PrincipalID is the human who owns the paper account.
func (v *Venue) PrincipalID() string { return v.principalID }

// PortfolioSource names the portfolio fixture for read envelopes.
func (v *Venue) PortfolioSource() string { return v.source }

// QuoteSource names the quote fixture for read envelopes.
func (v *Venue) QuoteSource() string { return v.quoteSource }

// --- faults ---------------------------------------------------------------

// SetFaults replaces the active fault set after validating it.
func (v *Venue) SetFaults(f Faults) error {
	switch f.SubmitFault {
	case FaultNone, FaultReject, FaultUnavailable, FaultTimeoutBeforeAccept, FaultTimeoutAfterAccept:
	default:
		return fmt.Errorf("unknown submit_fault %q", f.SubmitFault)
	}
	if f.PriceShiftBps < -2000 || f.PriceShiftBps > 2000 {
		return errors.New("price_shift_bps must be within +/-2000")
	}
	if f.MaxFillPerMatch < 0 {
		return errors.New("max_fill_per_match must not be negative")
	}
	v.mu.Lock()
	defer v.mu.Unlock()
	switch {
	case f.FreezeQuotes && !v.faults.FreezeQuotes:
		v.frozenAt = v.cfg.Clock.Now()
	case !f.FreezeQuotes:
		v.frozenAt = time.Time{}
	}
	v.faults = f
	return nil
}

// Faults returns the active fault set.
func (v *Venue) Faults() Faults {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.faults
}

// --- instrument master ------------------------------------------------------

// Instrument returns one master record.
func (v *Venue) Instrument(key string) (InstrumentRecord, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	rec, ok := v.instruments[key]
	return rec, ok
}

// Search finds instruments by key, symbol or name. Results are ordered by
// match strength, then by key, so the output is deterministic. The caller,
// not the venue, decides whether a result set is unambiguous.
func (v *Venue) Search(query, exchange string) []SearchResult {
	q := strings.ToUpper(strings.TrimSpace(query))
	exchange = strings.ToUpper(strings.TrimSpace(exchange))
	out := []SearchResult{}
	if q == "" {
		return out
	}
	v.mu.Lock()
	defer v.mu.Unlock()
	rank := map[string]int{MatchExactKey: 0, MatchExactSymbol: 1, MatchPrefix: 2, MatchName: 3}
	for _, key := range v.keys {
		rec := v.instruments[key]
		if exchange != "" && rec.Exchange != exchange {
			continue
		}
		match := ""
		switch {
		case rec.InstrumentKey == q:
			match = MatchExactKey
		case rec.Symbol == q:
			match = MatchExactSymbol
		case strings.HasPrefix(rec.Symbol, q):
			match = MatchPrefix
		case strings.Contains(strings.ToUpper(rec.Name), q):
			match = MatchName
		}
		if match != "" {
			out = append(out, SearchResult{InstrumentRecord: rec, MatchType: match})
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		if rank[out[i].MatchType] != rank[out[j].MatchType] {
			return rank[out[i].MatchType] < rank[out[j].MatchType]
		}
		return out[i].InstrumentKey < out[j].InstrumentKey
	})
	if len(out) > 20 {
		out = out[:20]
	}
	return out
}

// --- market data --------------------------------------------------------------

// Quote returns the current top of book for key.
func (v *Venue) Quote(key string) (contract.Quote, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.quoteLocked(key)
}

func (v *Venue) quoteLocked(key string) (contract.Quote, error) {
	if v.faults.QuotesUnavailable {
		return contract.Quote{}, fmt.Errorf("quote feed is down: %w", ErrUnavailable)
	}
	rec, ok := v.instruments[key]
	if !ok {
		return contract.Quote{}, fmt.Errorf("instrument %s: %w", key, ErrNotFound)
	}
	base, ok := v.quotes[key]
	if !ok {
		return contract.Quote{}, fmt.Errorf("no quote for %s: %w", key, ErrNotFound)
	}
	// A healthy feed is stamped just behind the clock. A frozen feed keeps the
	// timestamp it had when it froze, so it ages as the clock moves on.
	at := v.cfg.Clock.Now()
	if v.faults.FreezeQuotes && !v.frozenAt.IsZero() {
		at = v.frozenAt
	}
	exchangeTS := at.Add(-v.quoteAge)
	shift := func(px int64) int64 {
		if v.faults.PriceShiftBps == 0 {
			return px
		}
		shifted := px * (10_000 + v.faults.PriceShiftBps) / 10_000
		shifted -= shifted % rec.TickSizePaise
		if shifted < rec.TickSizePaise {
			shifted = rec.TickSizePaise
		}
		return shifted
	}
	return contract.Quote{
		InstrumentKey:     key,
		BidPaise:          shift(base.BidPaise),
		AskPaise:          shift(base.AskPaise),
		LTPPaise:          shift(base.LTPPaise),
		PrevClosePaise:    base.PrevClosePaise,
		LowerCircuitPaise: base.LowerCircuitPaise,
		UpperCircuitPaise: base.UpperCircuitPaise,
		ExchangeTS:        exchangeTS,
		ReceivedAt:        exchangeTS.Add(v.receiveLag),
		Source:            v.quoteSource,
		Synthetic:         true,
	}, nil
}

// --- portfolio ------------------------------------------------------------------

func (v *Venue) blockedLocked() int64 {
	var blocked int64
	for _, id := range v.orderIDs {
		o := v.orders[id]
		if o.Side == contract.SideBuy && working(o.Status) && o.LimitPricePaise != nil {
			blocked += (o.Quantity - o.FilledQuantity) * *o.LimitPricePaise
		}
	}
	return blocked
}

func working(status string) bool {
	return status == contract.StatusOpen || status == contract.StatusPartiallyFilled
}

func (v *Venue) portfolioDown() error {
	if v.faults.PortfolioUnavailable {
		return fmt.Errorf("portfolio service is down: %w", ErrUnavailable)
	}
	return nil
}

// Funds returns the cash view.
func (v *Venue) Funds() (Funds, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if err := v.portfolioDown(); err != nil {
		return Funds{}, err
	}
	blocked := v.blockedLocked()
	return Funds{CashPaise: v.cash, BlockedPaise: blocked, AvailablePaise: v.cash - blocked}, nil
}

// Holdings returns non-zero holdings ordered by ISIN.
func (v *Venue) Holdings() ([]Holding, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if err := v.portfolioDown(); err != nil {
		return nil, err
	}
	return v.holdingsLocked(), nil
}

func (v *Venue) holdingsLocked() []Holding {
	out := []Holding{}
	for _, h := range v.holdings {
		if h.Quantity > 0 {
			out = append(out, *h)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ISIN < out[j].ISIN })
	return out
}

// Positions returns today's net traded quantity per instrument and product.
func (v *Venue) Positions() ([]Position, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if err := v.portfolioDown(); err != nil {
		return nil, err
	}
	today := v.cfg.TradingDate(v.cfg.Clock.Now())
	byKey := map[string]*Position{}
	var order []string
	for _, id := range v.orderIDs {
		o := v.orders[id]
		if o.TradingDate != today || o.FilledQuantity == 0 {
			continue
		}
		k := o.InstrumentKey + "|" + o.Product
		p, ok := byKey[k]
		if !ok {
			p = &Position{InstrumentKey: o.InstrumentKey, Product: o.Product}
			byKey[k] = p
			order = append(order, k)
		}
		if o.Side == contract.SideBuy {
			p.BuyQuantity += o.FilledQuantity
		} else {
			p.SellQuantity += o.FilledQuantity
		}
		p.NetQuantity = p.BuyQuantity - p.SellQuantity
	}
	sort.Strings(order)
	out := []Position{}
	for _, k := range order {
		out = append(out, *byKey[k])
	}
	return out, nil
}

// PortfolioFor returns the account state the policy needs for one ISIN.
func (v *Venue) PortfolioFor(isin *string) (contract.PortfolioSnapshot, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if err := v.portfolioDown(); err != nil {
		return contract.PortfolioSnapshot{}, err
	}
	snap := contract.PortfolioSnapshot{AvailableFundsPaise: v.cash - v.blockedLocked()}
	if isin == nil {
		return snap, nil
	}
	if h, ok := v.holdings[*isin]; ok {
		snap.HeldQuantity = h.Quantity
	}
	for _, id := range v.orderIDs {
		o := v.orders[id]
		if !working(o.Status) || o.ISIN == nil || *o.ISIN != *isin {
			continue
		}
		if o.Side == contract.SideBuy {
			snap.OpenBuyQuantity += o.Quantity - o.FilledQuantity
		} else {
			snap.OpenSellQuantity += o.Quantity - o.FilledQuantity
		}
	}
	return snap, nil
}

// --- order statistics for the policy -----------------------------------------------

// DayNotional sums the value of orders sent on a trading date, excluding
// orders the venue rejected.
func (v *Venue) DayNotional(date string) int64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	var total int64
	for _, id := range v.orderIDs {
		o := v.orders[id]
		if o.TradingDate == date && o.Status != contract.StatusRejected && o.LimitPricePaise != nil {
			total += o.Quantity * *o.LimitPricePaise
		}
	}
	return total
}

// OrdersSince counts every order sent strictly after t.
func (v *Venue) OrdersSince(t time.Time) int64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	var n int64
	for _, id := range v.orderIDs {
		if v.orders[id].PlacedAt.After(t) {
			n++
		}
	}
	return n
}

// --- orders ---------------------------------------------------------------------------

func cloneOrder(o *Order) Order {
	c := *o
	c.Fills = append([]contract.Fill{}, o.Fills...)
	return c
}

// PlaceOrder is the only order write in the system. It is idempotent on
// ClientOrderID: a repeat returns the existing order and creates nothing.
func (v *Venue) PlaceOrder(permit approval.ExecutionPermit, req OrderRequest) (Order, error) {
	if !permit.Valid() || permit.TermsHash() != req.TermsHash || permit.ClientOrderID() != req.ClientOrderID {
		return Order{}, ErrPermit
	}
	v.mu.Lock()
	defer v.mu.Unlock()
	if existing, ok := v.orders[req.ClientOrderID]; ok {
		return cloneOrder(existing), nil
	}
	switch v.faults.SubmitFault {
	case FaultUnavailable:
		return Order{}, fmt.Errorf("venue refused the connection: %w", ErrUnavailable)
	case FaultTimeoutBeforeAccept:
		return Order{}, fmt.Errorf("venue timed out: %w", ErrAmbiguous)
	}

	now := v.cfg.Clock.Now()
	rec, known := v.instruments[req.InstrumentKey]
	v.orderSeq++
	o := &Order{
		ClientOrderID:   req.ClientOrderID,
		VenueOrderID:    fmt.Sprintf("PV%08d", v.orderSeq),
		TermsHash:       req.TermsHash,
		InstrumentKey:   req.InstrumentKey,
		Exchange:        rec.Exchange,
		ISIN:            rec.ISIN,
		Side:            req.Side,
		Product:         req.Product,
		OrderType:       req.OrderType,
		Quantity:        req.Quantity,
		LimitPricePaise: req.LimitPricePaise,
		Status:          contract.StatusOpen,
		Fills:           []contract.Fill{},
		TradingDate:     v.cfg.TradingDate(now),
		PlacedAt:        now,
		UpdatedAt:       now,
	}

	// The venue re-checks what it can see for itself, as a real broker would.
	reject := ""
	switch {
	case !known:
		reject = "INSTRUMENT_UNKNOWN"
	case !rec.Tradable:
		reject = "INSTRUMENT_NOT_TRADABLE"
	case rec.ISIN == nil:
		reject = "SEGMENT_UNSUPPORTED"
	case req.OrderType != contract.OrderTypeLimit || req.LimitPricePaise == nil || *req.LimitPricePaise <= 0:
		reject = "ORDER_TYPE_UNSUPPORTED"
	case req.Quantity <= 0:
		reject = "INVALID_QUANTITY"
	case v.faults.SubmitFault == FaultReject:
		reject = "FIXTURE_REJECT"
	case req.Side == contract.SideBuy && req.Quantity**req.LimitPricePaise > v.cash-v.blockedLocked():
		reject = "INSUFFICIENT_FUNDS"
	case req.Side == contract.SideSell && req.Quantity > v.sellableLocked(*rec.ISIN):
		reject = "INSUFFICIENT_HOLDINGS"
	}
	if reject != "" {
		o.Status = contract.StatusRejected
		o.RejectReason = reject
	}
	v.orders[o.ClientOrderID] = o
	v.orderIDs = append(v.orderIDs, o.ClientOrderID)
	if reject == "" {
		v.matchLocked(o, now)
	}
	if v.faults.SubmitFault == FaultTimeoutAfterAccept {
		// The order landed but the acknowledgement was lost.
		return Order{}, fmt.Errorf("venue acknowledgement lost: %w", ErrAmbiguous)
	}
	return cloneOrder(o), nil
}

func (v *Venue) sellableLocked(isin string) int64 {
	var held int64
	if h, ok := v.holdings[isin]; ok {
		held = h.Quantity
	}
	for _, id := range v.orderIDs {
		o := v.orders[id]
		if o.Side == contract.SideSell && working(o.Status) && o.ISIN != nil && *o.ISIN == isin {
			held -= o.Quantity - o.FilledQuantity
		}
	}
	return held
}

// matchLocked fills a working limit order against the current quote: a buy
// fills at the ask when the ask is at or below the limit, a sell at the bid
// when the bid is at or above it. One call produces at most one fill.
func (v *Venue) matchLocked(o *Order, now time.Time) {
	if !working(o.Status) || o.LimitPricePaise == nil || o.ISIN == nil {
		return
	}
	q, err := v.quoteLocked(o.InstrumentKey)
	if err != nil {
		return
	}
	price := q.AskPaise
	crossed := price <= *o.LimitPricePaise
	if o.Side == contract.SideSell {
		price = q.BidPaise
		crossed = price >= *o.LimitPricePaise
	}
	if !crossed {
		return
	}
	qty := o.Quantity - o.FilledQuantity
	if v.faults.MaxFillPerMatch > 0 && qty > v.faults.MaxFillPerMatch {
		qty = v.faults.MaxFillPerMatch
	}

	prevTurnover := int64(0)
	for _, f := range o.Fills {
		prevTurnover += f.Quantity * f.PricePaise
	}
	turnover := prevTurnover + qty*price

	v.fillSeq++
	o.Fills = append(o.Fills, contract.Fill{
		FillID:     fmt.Sprintf("PF%08d", v.fillSeq),
		Quantity:   qty,
		PricePaise: price,
		ExchangeTS: q.ExchangeTS,
		ReceivedAt: now,
	})
	o.FilledQuantity += qty
	avg, _ := contract.MulDivHalfUp(turnover, 1, o.FilledQuantity)
	o.AvgFillPricePaise = &avg

	// Charges are computed on cumulative turnover and the difference applied,
	// so a fully filled order carries the same charge as the gate's estimate.
	var chargeDelta int64
	if total := v.cfg.Charges(now, o.Exchange, o.Product, o.Side, turnover); total != nil {
		prev := int64(0)
		if o.ChargesPaise != nil {
			prev = *o.ChargesPaise
		}
		chargeDelta = *total - prev
		o.ChargesPaise = total
	}

	h, ok := v.holdings[*o.ISIN]
	if !ok {
		h = &Holding{ISIN: *o.ISIN}
		v.holdings[*o.ISIN] = h
	}
	if o.Side == contract.SideBuy {
		v.cash -= qty*price + chargeDelta
		cost := h.Quantity*h.AvgPricePaise + qty*price
		h.Quantity += qty
		h.AvgPricePaise, _ = contract.MulDivHalfUp(cost, 1, h.Quantity)
	} else {
		v.cash += qty*price - chargeDelta
		h.Quantity -= qty
	}

	o.Status = contract.StatusPartiallyFilled
	if o.FilledQuantity == o.Quantity {
		o.Status = contract.StatusComplete
	}
	o.UpdatedAt = now
}

// OrderByClientID is the safe read used to track and reconcile an order. It
// also lets a working order fill if the market has come to it.
func (v *Venue) OrderByClientID(id string) (Order, bool, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.faults.StatusUnavailable {
		return Order{}, false, fmt.Errorf("order status is unavailable: %w", ErrUnavailable)
	}
	o, ok := v.orders[id]
	if !ok {
		return Order{}, false, nil
	}
	v.matchLocked(o, v.cfg.Clock.Now())
	return cloneOrder(o), true, nil
}

// Orders lists every paper order, oldest first.
func (v *Venue) Orders() ([]Order, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if err := v.portfolioDown(); err != nil {
		return nil, err
	}
	out := []Order{}
	for _, id := range v.orderIDs {
		out = append(out, cloneOrder(v.orders[id]))
	}
	return out, nil
}

// --- persistence ------------------------------------------------------------------------

// Snapshot returns the durable state.
func (v *Venue) Snapshot() State {
	v.mu.Lock()
	defer v.mu.Unlock()
	st := State{CashPaise: v.cash, Holdings: v.holdingsLocked(), Orders: []Order{}, OrderSeq: v.orderSeq, FillSeq: v.fillSeq}
	for _, id := range v.orderIDs {
		st.Orders = append(st.Orders, cloneOrder(v.orders[id]))
	}
	return st
}

// Restore replaces the durable state with a snapshot.
func (v *Venue) Restore(st State) {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.cash = st.CashPaise
	v.holdings = map[string]*Holding{}
	for _, h := range st.Holdings {
		copied := h
		v.holdings[h.ISIN] = &copied
	}
	v.orders, v.orderIDs = map[string]*Order{}, nil
	for _, o := range st.Orders {
		copied := cloneOrder(&o)
		v.orders[o.ClientOrderID] = &copied
		v.orderIDs = append(v.orderIDs, o.ClientOrderID)
	}
	v.orderSeq, v.fillSeq = st.OrderSeq, st.FillSeq
}

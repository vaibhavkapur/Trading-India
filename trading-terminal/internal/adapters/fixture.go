package adapters

import (
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"sync"

	"trading-india/trading-terminal/fixtures"
	"trading-india/trading-terminal/internal/domain"
)

type accountsFixture struct {
	SchemaVersion string           `json:"schema_version"`
	Accounts      []domain.Account `json:"accounts"`
}

type instrumentsFixture struct {
	SchemaVersion    string              `json:"schema_version"`
	MaxOrderQuantity int64               `json:"max_order_quantity"`
	Instruments      []domain.Instrument `json:"instruments"`
}

type watchlistFixtureEntry struct {
	WatchlistID   string   `json:"watchlist_id"`
	AccountID     string   `json:"account_id"`
	Name          string   `json:"name"`
	AsOf          string   `json:"as_of"`
	InstrumentIDs []string `json:"instrument_ids"`
}

type watchlistsFixture struct {
	SchemaVersion string                  `json:"schema_version"`
	Watchlists    []watchlistFixtureEntry `json:"watchlists"`
}

type quotesFixture struct {
	SchemaVersion string             `json:"schema_version"`
	Quotes        []domain.QuoteView `json:"quotes"`
}

type portfoliosFixture struct {
	SchemaVersion string                 `json:"schema_version"`
	Portfolios    []domain.PortfolioView `json:"portfolios"`
}

type holidaysFixture struct {
	SchemaVersion string   `json:"schema_version"`
	Holidays      []string `json:"holidays"`
}

// FixtureProvider is a 100% offline, deterministic provider backed by versioned synthetic fixtures.
type FixtureProvider struct {
	mu               sync.RWMutex
	accounts         map[string]domain.Account
	accountOrder     []string
	instruments      map[string]domain.Instrument
	instrumentOrder  []string
	maxOrderQuantity int64
	watchlists       map[string]watchlistFixtureEntry
	quotes           map[string]domain.QuoteView
	portfolios       map[string]domain.PortfolioView
	feeSchedule      domain.FeeSchedule
	holidays         map[string]bool
	sourceDown       bool
}

// NewFixtureProvider loads and validates the embedded v1 synthetic fixtures.
func NewFixtureProvider() (*FixtureProvider, error) {
	return NewFixtureProviderFromFS(fixtures.FS)
}

// NewFixtureProviderFromFS loads and validates synthetic fixtures from any fs.FS.
func NewFixtureProviderFromFS(fsys fs.FS) (*FixtureProvider, error) {
	fp := &FixtureProvider{
		accounts:    make(map[string]domain.Account),
		instruments: make(map[string]domain.Instrument),
		watchlists:  make(map[string]watchlistFixtureEntry),
		quotes:      make(map[string]domain.QuoteView),
		portfolios:  make(map[string]domain.PortfolioView),
		holidays:    make(map[string]bool),
	}

	var accs accountsFixture
	if err := readJSON(fsys, "v1/accounts.json", &accs); err != nil {
		return nil, err
	}
	if accs.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("accounts fixture schema version mismatch: %q", accs.SchemaVersion)
	}
	for _, a := range accs.Accounts {
		// Enforce portfolio-wide safety invariant even if a fixture is edited.
		a.LiveWriteAllowed = false
		fp.accounts[a.AccountID] = a
		fp.accountOrder = append(fp.accountOrder, a.AccountID)
	}

	var insts instrumentsFixture
	if err := readJSON(fsys, "v1/instruments.json", &insts); err != nil {
		return nil, err
	}
	if insts.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("instruments fixture schema version mismatch: %q", insts.SchemaVersion)
	}
	fp.maxOrderQuantity = insts.MaxOrderQuantity
	if fp.maxOrderQuantity <= 0 {
		fp.maxOrderQuantity = 1000
	}
	for _, inst := range insts.Instruments {
		fp.instruments[inst.InstrumentID] = inst
		fp.instrumentOrder = append(fp.instrumentOrder, inst.InstrumentID)
	}

	var wls watchlistsFixture
	if err := readJSON(fsys, "v1/watchlists.json", &wls); err != nil {
		return nil, err
	}
	if wls.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("watchlists fixture schema version mismatch: %q", wls.SchemaVersion)
	}
	for _, wl := range wls.Watchlists {
		fp.watchlists[wl.AccountID] = wl
	}

	var qf quotesFixture
	if err := readJSON(fsys, "v1/quotes.json", &qf); err != nil {
		return nil, err
	}
	if qf.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("quotes fixture schema version mismatch: %q", qf.SchemaVersion)
	}
	for _, q := range qf.Quotes {
		q.SchemaVersion = domain.SchemaVersionV1
		fp.quotes[q.InstrumentID] = q
	}

	var pf portfoliosFixture
	if err := readJSON(fsys, "v1/portfolios.json", &pf); err != nil {
		return nil, err
	}
	if pf.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("portfolios fixture schema version mismatch: %q", pf.SchemaVersion)
	}
	for _, p := range pf.Portfolios {
		p.SchemaVersion = domain.SchemaVersionV1
		fp.portfolios[p.AccountID] = p
	}

	var sched domain.FeeSchedule
	if err := readJSON(fsys, "v1/fee_schedule.json", &sched); err != nil {
		return nil, err
	}
	if sched.SchemaVersion != domain.SchemaVersionV1 {
		return nil, fmt.Errorf("fee schedule schema version mismatch: %q", sched.SchemaVersion)
	}
	fp.feeSchedule = sched

	var hol holidaysFixture
	if err := readJSON(fsys, "v1/holidays.json", &hol); err != nil {
		return nil, err
	}
	for _, d := range hol.Holidays {
		fp.holidays[d] = true
	}

	return fp, nil
}

func readJSON(fsys fs.FS, path string, dst interface{}) error {
	raw, err := fs.ReadFile(fsys, path)
	if err != nil {
		return fmt.Errorf("read fixture %s: %w", path, err)
	}
	if err := json.Unmarshal(raw, dst); err != nil {
		return fmt.Errorf("decode fixture %s: %w", path, err)
	}
	return nil
}

// SetSourceUnavailable toggles simulated upstream unavailability for failure-handling tests.
func (f *FixtureProvider) SetSourceUnavailable(down bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.sourceDown = down
}

// UpdateQuote updates a synthetic quote in memory (used for streaming ticks and staleness scenarios).
func (f *FixtureProvider) UpdateQuote(q domain.QuoteView) {
	f.mu.Lock()
	defer f.mu.Unlock()
	q.SchemaVersion = domain.SchemaVersionV1
	f.quotes[q.InstrumentID] = q
}

func (f *FixtureProvider) checkSourceLocked() error {
	if f.sourceDown {
		return domain.NewError(domain.ErrSourceUnavailable, "synthetic upstream provider temporarily unavailable")
	}
	return nil
}

func (f *FixtureProvider) ListAccounts(ctx context.Context) ([]domain.Account, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return nil, err
	}
	out := make([]domain.Account, 0, len(f.accountOrder))
	for _, id := range f.accountOrder {
		out = append(out, f.accounts[id])
	}
	return out, nil
}

func (f *FixtureProvider) GetAccount(ctx context.Context, accountID string) (domain.Account, error) {
	if err := ctx.Err(); err != nil {
		return domain.Account{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return domain.Account{}, err
	}
	a, ok := f.accounts[accountID]
	if !ok {
		return domain.Account{}, domain.NewFieldError(domain.ErrNotFound, "account_id", "unknown linked account")
	}
	return a, nil
}

func (f *FixtureProvider) ListInstruments(ctx context.Context) ([]domain.Instrument, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return nil, err
	}
	out := make([]domain.Instrument, 0, len(f.instrumentOrder))
	for _, id := range f.instrumentOrder {
		out = append(out, f.instruments[id])
	}
	return out, nil
}

func (f *FixtureProvider) GetInstrument(ctx context.Context, instrumentID string) (domain.Instrument, error) {
	if err := ctx.Err(); err != nil {
		return domain.Instrument{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return domain.Instrument{}, err
	}
	inst, ok := f.instruments[instrumentID]
	if !ok {
		return domain.Instrument{}, domain.NewFieldError(domain.ErrNotFound, "instrument_id", "unknown instrument")
	}
	return inst, nil
}

func (f *FixtureProvider) MaxOrderQuantity() int64 {
	f.mu.RLock()
	defer f.mu.RUnlock()
	return f.maxOrderQuantity
}

func (f *FixtureProvider) GetWatchlist(ctx context.Context, accountID string) (domain.Watchlist, error) {
	if err := ctx.Err(); err != nil {
		return domain.Watchlist{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return domain.Watchlist{}, err
	}
	wl, ok := f.watchlists[accountID]
	if !ok {
		return domain.Watchlist{}, domain.NewFieldError(domain.ErrNotFound, "account_id", "watchlist not found for account")
	}
	items := make([]domain.Instrument, 0, len(wl.InstrumentIDs))
	for _, iid := range wl.InstrumentIDs {
		if inst, ok := f.instruments[iid]; ok {
			items = append(items, inst)
		}
	}
	return domain.Watchlist{
		SchemaVersion: domain.SchemaVersionV1,
		WatchlistID:   wl.WatchlistID,
		AccountID:     wl.AccountID,
		Name:          wl.Name,
		AsOf:          wl.AsOf,
		Items:         items,
	}, nil
}

func (f *FixtureProvider) GetQuote(ctx context.Context, instrumentID string) (domain.QuoteView, error) {
	if err := ctx.Err(); err != nil {
		return domain.QuoteView{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return domain.QuoteView{}, err
	}
	q, ok := f.quotes[instrumentID]
	if !ok {
		return domain.QuoteView{}, domain.NewFieldError(domain.ErrNotFound, "instrument_id", "quote not available")
	}
	return cloneQuote(q), nil
}

func (f *FixtureProvider) ListQuotes(ctx context.Context, instrumentIDs []string) ([]domain.QuoteView, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return nil, err
	}
	out := make([]domain.QuoteView, 0, len(instrumentIDs))
	for _, id := range instrumentIDs {
		if q, ok := f.quotes[id]; ok {
			out = append(out, cloneQuote(q))
		}
	}
	return out, nil
}

func (f *FixtureProvider) GetPortfolio(ctx context.Context, accountID string) (domain.PortfolioView, error) {
	if err := ctx.Err(); err != nil {
		return domain.PortfolioView{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	if err := f.checkSourceLocked(); err != nil {
		return domain.PortfolioView{}, err
	}
	p, ok := f.portfolios[accountID]
	if !ok {
		return domain.PortfolioView{}, domain.NewFieldError(domain.ErrNotFound, "account_id", "portfolio not found for account")
	}
	// Deep copy slices so callers cannot mutate fixture state.
	cp := p
	cp.Holdings = append([]domain.Holding(nil), p.Holdings...)
	cp.Positions = append([]domain.Position(nil), p.Positions...)
	cp.Warnings = append([]string(nil), p.Warnings...)
	return cp, nil
}

func (f *FixtureProvider) FeeSchedule(ctx context.Context) (domain.FeeSchedule, error) {
	if err := ctx.Err(); err != nil {
		return domain.FeeSchedule{}, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	return f.feeSchedule, nil
}

func (f *FixtureProvider) Holidays(ctx context.Context) (map[string]bool, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	f.mu.RLock()
	defer f.mu.RUnlock()
	cp := make(map[string]bool, len(f.holidays))
	for k, v := range f.holidays {
		cp[k] = v
	}
	return cp, nil
}

func cloneQuote(q domain.QuoteView) domain.QuoteView {
	cp := q
	if q.LastTradedPricePaise != nil {
		cp.LastTradedPricePaise = domain.Int64Ptr(*q.LastTradedPricePaise)
	}
	if q.BidPaise != nil {
		cp.BidPaise = domain.Int64Ptr(*q.BidPaise)
	}
	if q.AskPaise != nil {
		cp.AskPaise = domain.Int64Ptr(*q.AskPaise)
	}
	if q.PrevClosePaise != nil {
		cp.PrevClosePaise = domain.Int64Ptr(*q.PrevClosePaise)
	}
	if q.Volume != nil {
		cp.Volume = domain.Int64Ptr(*q.Volume)
	}
	return cp
}

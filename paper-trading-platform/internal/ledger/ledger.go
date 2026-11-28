package ledger

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"sort"
	"sync"
	"time"

	"trading-india/paper-trading-platform/internal/domain"
)

const GenesisHash = "0000000000000000000000000000000000000000000000000000000000000000"

// Ledger account constants for balanced double-entry accounting.
const (
	AcctEquityCapital    = "EQUITY:CAPITAL"
	AcctAssetCash        = "ASSET:CASH"
	AcctAssetCashReserve = "ASSET:CASH_RESERVED"
	AcctExpenseCharges   = "EXPENSE:CHARGES"
	AcctIncomeRealized   = "INCOME:REALIZED_PNL"
	AcctAssetInventory   = "ASSET:INVENTORY:"
)

// accountState holds mutable state derived strictly from immutable ledger entries.
type accountState struct {
	account   domain.PaperAccount
	positions map[string]*domain.Position
	entries   []domain.LedgerEntry
	glBalance map[string]domain.Paise // trial balance across all double-entry GL accounts
}

// Ledger manages funded virtual accounts and an immutable double-entry hash-chained journal.
type Ledger struct {
	mu       sync.RWMutex
	accounts map[string]*accountState
}

// New creates an empty in-memory ledger.
func New() *Ledger {
	return &Ledger{
		accounts: make(map[string]*accountState),
	}
}

// CreateAccount creates and funds a new paper account via an immutable FUNDING journal entry.
func (l *Ledger) CreateAccount(id, name string, mode domain.TradingMode, initialCash domain.Paise, nowUTC time.Time) (domain.PaperAccount, domain.LedgerEntry, error) {
	if id == "" || name == "" {
		return domain.PaperAccount{}, domain.LedgerEntry{}, domain.NewError(domain.ErrCodeInvalidInput, "account id and name are required", nil)
	}
	if initialCash <= 0 {
		return domain.PaperAccount{}, domain.LedgerEntry{}, domain.NewError(domain.ErrCodeInvalidInput, "initial_cash_paise must be positive", map[string]string{"account_id": id})
	}
	if _, err := domain.ValidateMode(string(mode)); err != nil {
		return domain.PaperAccount{}, domain.LedgerEntry{}, err
	}
	nowUTC = nowUTC.UTC()

	l.mu.Lock()
	defer l.mu.Unlock()

	if _, exists := l.accounts[id]; exists {
		return domain.PaperAccount{}, domain.LedgerEntry{}, domain.NewError(domain.ErrCodeDuplicateID, "account already exists", map[string]string{"account_id": id})
	}

	st := &accountState{
		account: domain.PaperAccount{
			SchemaVersion:     domain.SchemaPaperAccount,
			ID:                id,
			Name:              name,
			Mode:              mode,
			BaseCurrency:      "INR",
			InitialCashPaise:  initialCash,
			CashPaise:         0,
			ReservedCashPaise: 0,
			BuyingPowerPaise:  0,
			LedgerSequence:    0,
			LedgerHash:        GenesisHash,
			CreatedAtUTC:      nowUTC,
			UpdatedAtUTC:      nowUTC,
		},
		positions: make(map[string]*domain.Position),
		entries:   make([]domain.LedgerEntry, 0, 16),
		glBalance: make(map[string]domain.Paise),
	}

	postings := []domain.LedgerPosting{
		{Account: AcctAssetCash, AmountPaise: initialCash},
		{Account: AcctEquityCapital, AmountPaise: -initialCash},
	}

	entry, err := l.appendLocked(st, domain.EntryFunding, "FUND-"+id, "", postings, initialCash, 0, nil, "Initial paper capital funding", nowUTC)
	if err != nil {
		return domain.PaperAccount{}, domain.LedgerEntry{}, err
	}
	st.account.CashPaise = initialCash
	st.account.BuyingPowerPaise = initialCash
	l.accounts[id] = st

	return cloneAccount(st.account), cloneEntry(entry), nil
}

// ReserveCash moves cash from ASSET:CASH to ASSET:CASH_RESERVED for an open BUY order.
func (l *Ledger) ReserveCash(accountID, orderID, instrumentID string, amount domain.Paise, nowUTC time.Time) (domain.LedgerEntry, error) {
	if amount <= 0 {
		return domain.LedgerEntry{}, domain.NewError(domain.ErrCodeInvalidInput, "reserve amount must be positive", nil)
	}
	l.mu.Lock()
	defer l.mu.Unlock()

	st, ok := l.accounts[accountID]
	if !ok {
		return domain.LedgerEntry{}, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	if st.account.CashPaise < amount {
		return domain.LedgerEntry{}, domain.NewError(
			domain.ErrCodeInsufficientBuyingPower,
			fmt.Sprintf("required %s INR exceeds available buying power %s INR", domain.FormatINR(amount), domain.FormatINR(st.account.CashPaise)),
			map[string]string{
				"account_id":     accountID,
				"required_paise": fmt.Sprintf("%d", amount),
				"buying_power":   fmt.Sprintf("%d", st.account.CashPaise),
			},
		)
	}

	postings := []domain.LedgerPosting{
		{Account: AcctAssetCashReserve, AmountPaise: amount},
		{Account: AcctAssetCash, AmountPaise: -amount},
	}
	entry, err := l.appendLocked(st, domain.EntryOrderReserve, orderID, instrumentID, postings, -amount, 0, nil, "Reserve cash for buy order", nowUTC)
	if err != nil {
		return domain.LedgerEntry{}, err
	}
	st.account.CashPaise -= amount
	st.account.ReservedCashPaise += amount
	st.account.BuyingPowerPaise = st.account.CashPaise
	return cloneEntry(entry), nil
}

// ReleaseCash releases reserved cash back to ASSET:CASH (on order cancel or excess reserve after fill).
func (l *Ledger) ReleaseCash(accountID, orderID, instrumentID string, amount domain.Paise, note string, nowUTC time.Time) (domain.LedgerEntry, error) {
	if amount <= 0 {
		return domain.LedgerEntry{}, domain.NewError(domain.ErrCodeInvalidInput, "release amount must be positive", nil)
	}
	l.mu.Lock()
	defer l.mu.Unlock()

	st, ok := l.accounts[accountID]
	if !ok {
		return domain.LedgerEntry{}, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	if st.account.ReservedCashPaise < amount {
		return domain.LedgerEntry{}, domain.NewError(domain.ErrCodeLedgerInvariant, "release exceeds reserved cash", map[string]string{"account_id": accountID})
	}

	postings := []domain.LedgerPosting{
		{Account: AcctAssetCash, AmountPaise: amount},
		{Account: AcctAssetCashReserve, AmountPaise: -amount},
	}
	entry, err := l.appendLocked(st, domain.EntryOrderRelease, orderID, instrumentID, postings, amount, 0, nil, note, nowUTC)
	if err != nil {
		return domain.LedgerEntry{}, err
	}
	st.account.ReservedCashPaise -= amount
	st.account.CashPaise += amount
	st.account.BuyingPowerPaise = st.account.CashPaise
	return cloneEntry(entry), nil
}

// ReserveSellPosition checks and reserves held shares for a CNC SELL order.
func (l *Ledger) ReserveSellPosition(accountID, instrumentID string, qty int64) error {
	if qty <= 0 {
		return domain.NewError(domain.ErrCodeInvalidInput, "sell quantity must be positive", nil)
	}
	l.mu.Lock()
	defer l.mu.Unlock()

	st, ok := l.accounts[accountID]
	if !ok {
		return domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	pos, exists := st.positions[instrumentID]
	avail := int64(0)
	if exists {
		avail = pos.Quantity - pos.ReservedSellQty
	}
	if avail < qty {
		return domain.NewError(
			domain.ErrCodeInsufficientPosition,
			fmt.Sprintf("available quantity %d is less than sell quantity %d for %s", avail, qty, instrumentID),
			map[string]string{"instrument_id": instrumentID},
		)
	}
	pos.ReservedSellQty += qty
	return nil
}

// ReleaseSellPosition releases reserved sell shares when a CNC sell order is cancelled.
func (l *Ledger) ReleaseSellPosition(accountID, instrumentID string, qty int64) {
	if qty <= 0 {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if st, ok := l.accounts[accountID]; ok {
		if pos, exists := st.positions[instrumentID]; exists {
			pos.ReservedSellQty -= qty
			if pos.ReservedSellQty < 0 {
				pos.ReservedSellQty = 0
			}
		}
	}
}

// ApplyFill atomically settles a simulated fill in the double-entry ledger, updating cash,
// reserved cash, inventory cost basis, charges, and realized P&L.
func (l *Ledger) ApplyFill(fill domain.SimFill, reserveConsumed domain.Paise) ([]domain.LedgerEntry, error) {
	l.mu.Lock()
	defer l.mu.Unlock()

	st, ok := l.accounts[fill.AccountID]
	if !ok {
		return nil, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": fill.AccountID})
	}

	invAcct := AcctAssetInventory + fill.InstrumentID
	pos := st.positions[fill.InstrumentID]
	if pos == nil {
		pos = &domain.Position{
			AccountID:    fill.AccountID,
			InstrumentID: fill.InstrumentID,
			UpdatedAtUTC: fill.ExecutedAtUTC.UTC(),
		}
		st.positions[fill.InstrumentID] = pos
	}

	var created []domain.LedgerEntry

	if fill.Side == domain.SideBuy {
		// Release the consumed portion of reserved cash if reserveConsumed > 0, then pay gross + charges.
		// Combine into balanced double-entry postings.
		totalCost := fill.GrossValuePaise + fill.Charges.TotalPaise
		fromReserve := reserveConsumed
		if fromReserve > st.account.ReservedCashPaise {
			fromReserve = st.account.ReservedCashPaise
		}
		cashDelta := fromReserve - totalCost // positive means excess reserve returned to cash; negative means extra cash used
		if st.account.CashPaise+cashDelta < 0 {
			return nil, domain.NewError(domain.ErrCodeInsufficientBuyingPower, "insufficient cash to settle buy fill including charges", map[string]string{"fill_id": fill.ID})
		}

		// Compute updated weighted average cost basis.
		oldCostBasis := pos.Quantity * pos.AvgCostPaise
		newQty := pos.Quantity + fill.Quantity
		newAvg := domain.Paise(0)
		if newQty > 0 {
			newAvg = (oldCostBasis + fill.GrossValuePaise + newQty/2) / newQty
		}

		// Double-entry journal:
		// DR ASSET:INVENTORY:<instr>  gross
		// DR EXPENSE:CHARGES          charges
		// CR ASSET:CASH_RESERVED      fromReserve (if > 0)
		// DR/CR ASSET:CASH            cashDelta (if != 0)
		postings := []domain.LedgerPosting{
			{Account: invAcct, AmountPaise: fill.GrossValuePaise},
		}
		if fill.Charges.TotalPaise > 0 {
			postings = append(postings, domain.LedgerPosting{Account: AcctExpenseCharges, AmountPaise: fill.Charges.TotalPaise})
		}
		if fromReserve > 0 {
			postings = append(postings, domain.LedgerPosting{Account: AcctAssetCashReserve, AmountPaise: -fromReserve})
		}
		if cashDelta != 0 {
			postings = append(postings, domain.LedgerPosting{Account: AcctAssetCash, AmountPaise: cashDelta})
		}

		e, err := l.appendLocked(st, domain.EntryFillCash, fill.ID, fill.InstrumentID, postings, cashDelta, fill.Quantity, domain.PtrPaise(newAvg), "Buy fill settlement", fill.ExecutedAtUTC)
		if err != nil {
			return nil, err
		}
		created = append(created, cloneEntry(e))

		st.account.ReservedCashPaise -= fromReserve
		st.account.CashPaise += cashDelta
		st.account.BuyingPowerPaise = st.account.CashPaise
		st.account.TotalChargesPaise += fill.Charges.TotalPaise
		pos.Quantity = newQty
		pos.AvgCostPaise = newAvg
		pos.UpdatedAtUTC = fill.ExecutedAtUTC.UTC()
	} else {
		// SELL fill: reduce position, book realized P&L against cost basis, credit cash net of charges.
		if fill.Product == domain.ProductCNC && pos.Quantity < fill.Quantity {
			return nil, domain.NewError(domain.ErrCodeInsufficientPosition, "position insufficient for CNC sell fill", map[string]string{"fill_id": fill.ID})
		}
		if pos.ReservedSellQty >= fill.Quantity {
			pos.ReservedSellQty -= fill.Quantity
		} else {
			pos.ReservedSellQty = 0
		}

		// Calculate cost basis relieved and realized P&L (gross realized P&L before charges; charges tracked in EXPENSE:CHARGES).
		costRelieved := fill.Quantity * pos.AvgCostPaise
		if pos.Quantity == 0 {
			costRelieved = fill.GrossValuePaise // MIS intraday short entry fallback
		}
		realizedGross := fill.GrossValuePaise - costRelieved
		netProceeds := fill.GrossValuePaise - fill.Charges.TotalPaise

		// Double-entry journal:
		// DR ASSET:CASH                netProceeds
		// DR EXPENSE:CHARGES           charges
		// CR ASSET:INVENTORY:<instr>   costRelieved
		// CR/DR INCOME:REALIZED_PNL    -realizedGross (credit if profit, debit if loss)
		postings := []domain.LedgerPosting{
			{Account: AcctAssetCash, AmountPaise: netProceeds},
		}
		if fill.Charges.TotalPaise > 0 {
			postings = append(postings, domain.LedgerPosting{Account: AcctExpenseCharges, AmountPaise: fill.Charges.TotalPaise})
		}
		if costRelieved != 0 {
			postings = append(postings, domain.LedgerPosting{Account: invAcct, AmountPaise: -costRelieved})
		}
		if realizedGross != 0 {
			postings = append(postings, domain.LedgerPosting{Account: AcctIncomeRealized, AmountPaise: -realizedGross})
		}

		newQty := pos.Quantity - fill.Quantity
		newAvg := pos.AvgCostPaise
		if newQty == 0 {
			newAvg = 0
		} else if pos.Quantity == 0 && newQty < 0 {
			newAvg = fill.PricePaise
		}

		e, err := l.appendLocked(st, domain.EntryFillCash, fill.ID, fill.InstrumentID, postings, netProceeds, -fill.Quantity, domain.PtrPaise(newAvg), "Sell fill settlement", fill.ExecutedAtUTC)
		if err != nil {
			return nil, err
		}
		created = append(created, cloneEntry(e))

		st.account.CashPaise += netProceeds
		st.account.BuyingPowerPaise = st.account.CashPaise
		st.account.TotalChargesPaise += fill.Charges.TotalPaise
		st.account.RealizedPnLPaise += realizedGross
		pos.Quantity = newQty
		pos.AvgCostPaise = newAvg
		pos.RealizedPnLPaise += realizedGross
		pos.UpdatedAtUTC = fill.ExecutedAtUTC.UTC()
	}

	return created, nil
}

// appendLocked validates double-entry balance, chains SHA-256 hashes, and appends the entry.
func (l *Ledger) appendLocked(
	st *accountState,
	entryType domain.EntryType,
	refID, instrumentID string,
	postings []domain.LedgerPosting,
	cashDelta domain.Paise,
	posDelta int64,
	avgPrice *domain.Paise,
	note string,
	tsUTC time.Time,
) (domain.LedgerEntry, error) {
	if err := ValidateBalancedPostings(postings); err != nil {
		return domain.LedgerEntry{}, err
	}
	tsUTC = tsUTC.UTC()
	seq := st.account.LedgerSequence + 1
	entry := domain.LedgerEntry{
		SchemaVersion:    domain.SchemaLedgerEntry,
		Sequence:         seq,
		ID:               fmt.Sprintf("LED-%s-%06d", st.account.ID, seq),
		AccountID:        st.account.ID,
		TimestampUTC:     tsUTC,
		EntryType:        entryType,
		RefID:            refID,
		InstrumentID:     instrumentID,
		Postings:         append([]domain.LedgerPosting(nil), postings...),
		CashDeltaPaise:   cashDelta,
		PositionQtyDelta: posDelta,
		AvgPricePaise:    avgPrice,
		Note:             note,
		PrevHash:         st.account.LedgerHash,
	}
	hash, err := ComputeEntryHash(entry)
	if err != nil {
		return domain.LedgerEntry{}, err
	}
	entry.EntryHash = hash

	for _, p := range postings {
		st.glBalance[p.Account] += p.AmountPaise
	}
	st.entries = append(st.entries, entry)
	st.account.LedgerSequence = seq
	st.account.LedgerHash = hash
	st.account.UpdatedAtUTC = tsUTC
	return entry, nil
}

// ValidateBalancedPostings guarantees double-entry conservation (sum of debits + credits == 0).
func ValidateBalancedPostings(postings []domain.LedgerPosting) error {
	if len(postings) == 0 {
		return domain.NewError(domain.ErrCodeLedgerInvariant, "ledger entry must contain at least one posting", nil)
	}
	var sum domain.Paise
	for _, p := range postings {
		if p.Account == "" {
			return domain.NewError(domain.ErrCodeLedgerInvariant, "posting account cannot be empty", nil)
		}
		sum += p.AmountPaise
	}
	if sum != 0 {
		return domain.NewError(domain.ErrCodeLedgerInvariant,
			fmt.Sprintf("unbalanced double-entry postings: net sum is %d paise (expected 0)", sum),
			map[string]string{"net_paise": fmt.Sprintf("%d", sum)})
	}
	return nil
}

// ComputeEntryHash computes a deterministic SHA-256 digest of a LedgerEntry (excluding EntryHash).
func ComputeEntryHash(e domain.LedgerEntry) (string, error) {
	payload := struct {
		SchemaVersion    string                 `json:"schema_version"`
		Sequence         int64                  `json:"sequence"`
		ID               string                 `json:"id"`
		AccountID        string                 `json:"account_id"`
		TimestampUTC     string                 `json:"timestamp_utc"`
		EntryType        domain.EntryType       `json:"entry_type"`
		RefID            string                 `json:"ref_id"`
		InstrumentID     string                 `json:"instrument_id,omitempty"`
		Postings         []domain.LedgerPosting `json:"postings"`
		CashDeltaPaise   domain.Paise           `json:"cash_delta_paise"`
		PositionQtyDelta int64                  `json:"position_qty_delta"`
		AvgPricePaise    *domain.Paise          `json:"avg_price_paise"`
		Note             string                 `json:"note,omitempty"`
		PrevHash         string                 `json:"prev_hash"`
	}{
		SchemaVersion:    e.SchemaVersion,
		Sequence:         e.Sequence,
		ID:               e.ID,
		AccountID:        e.AccountID,
		TimestampUTC:     e.TimestampUTC.UTC().Format(time.RFC3339Nano),
		EntryType:        e.EntryType,
		RefID:            e.RefID,
		InstrumentID:     e.InstrumentID,
		Postings:         e.Postings,
		CashDeltaPaise:   e.CashDeltaPaise,
		PositionQtyDelta: e.PositionQtyDelta,
		AvgPricePaise:    e.AvgPricePaise,
		Note:             e.Note,
		PrevHash:         e.PrevHash,
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// MarkToMarket returns a snapshot of the account and its positions valued against fresh mark quotes.
// Unknown or stale prices leave MarketPricePaise / UnrealizedPnLPaise as nil (never coerced to zero).
func (l *Ledger) SnapshotAccount(accountID string, markPrices map[string]domain.Quote) (domain.PaperAccount, []domain.Position, error) {
	l.mu.RLock()
	defer l.mu.RUnlock()

	st, ok := l.accounts[accountID]
	if !ok {
		return domain.PaperAccount{}, nil, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}

	acct := cloneAccount(st.account)
	positions := make([]domain.Position, 0, len(st.positions))

	var totalUnrealized domain.Paise
	var totalMarketVal domain.Paise
	allMarksKnown := true

	keys := make([]string, 0, len(st.positions))
	for k := range st.positions {
		keys = append(keys, k)
	}
	sort.Strings(keys)

	for _, instrID := range keys {
		p := *st.positions[instrID]
		if p.Quantity != 0 {
			if q, found := markPrices[instrID]; found {
				mark := markPriceFromQuote(q)
				if mark != nil {
					mv := p.Quantity * (*mark)
					upnl := p.Quantity * ((*mark) - p.AvgCostPaise)
					p.MarketPricePaise = domain.PtrPaise(*mark)
					p.MarketValuePaise = domain.PtrPaise(mv)
					p.UnrealizedPnLPaise = domain.PtrPaise(upnl)
					p.PriceObservedAtUTC = domain.PtrTime(q.ObservedAtUTC)
					totalMarketVal += mv
					totalUnrealized += upnl
				} else {
					allMarksKnown = false
				}
			} else {
				allMarksKnown = false
			}
		} else {
			p.MarketValuePaise = domain.PtrPaise(0)
			p.UnrealizedPnLPaise = domain.PtrPaise(0)
		}
		positions = append(positions, p)
	}

	if allMarksKnown {
		acct.UnrealizedPnLPaise = domain.PtrPaise(totalUnrealized)
		acct.EquityPaise = domain.PtrPaise(acct.CashPaise + acct.ReservedCashPaise + totalMarketVal)
	} else {
		acct.UnrealizedPnLPaise = nil
		acct.EquityPaise = nil
	}

	return acct, positions, nil
}

func markPriceFromQuote(q domain.Quote) *domain.Paise {
	if q.LastPaise != nil {
		return q.LastPaise
	}
	if q.BidPaise != nil && q.AskPaise != nil {
		mid := (*q.BidPaise + *q.AskPaise) / 2
		return &mid
	}
	return nil
}

// ListAccounts returns sorted account IDs.
func (l *Ledger) ListAccountIDs() []string {
	l.mu.RLock()
	defer l.mu.RUnlock()
	ids := make([]string, 0, len(l.accounts))
	for id := range l.accounts {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	return ids
}

// Entries returns an immutable copy of all ledger entries for an account.
func (l *Ledger) Entries(accountID string) ([]domain.LedgerEntry, error) {
	l.mu.RLock()
	defer l.mu.RUnlock()
	st, ok := l.accounts[accountID]
	if !ok {
		return nil, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	out := make([]domain.LedgerEntry, len(st.entries))
	for i, e := range st.entries {
		out[i] = cloneEntry(e)
	}
	return out, nil
}

// VerifyChain validates hash linkage, sequence monotonicity, and double-entry trial balance == 0.
func (l *Ledger) VerifyChain(accountID string) error {
	l.mu.RLock()
	defer l.mu.RUnlock()
	st, ok := l.accounts[accountID]
	if !ok {
		return domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	prev := GenesisHash
	var trialSum domain.Paise
	for i, e := range st.entries {
		if e.Sequence != int64(i+1) {
			return domain.NewError(domain.ErrCodeLedgerInvariant, "ledger sequence gap detected", map[string]string{"account_id": accountID})
		}
		if e.PrevHash != prev {
			return domain.NewError(domain.ErrCodeLedgerInvariant, "ledger prev_hash mismatch", map[string]string{"entry_id": e.ID})
		}
		if err := ValidateBalancedPostings(e.Postings); err != nil {
			return err
		}
		expected, err := ComputeEntryHash(e)
		if err != nil {
			return err
		}
		if e.EntryHash != expected {
			return domain.NewError(domain.ErrCodeLedgerInvariant, "ledger entry_hash tamper detected", map[string]string{"entry_id": e.ID})
		}
		for _, p := range e.Postings {
			trialSum += p.AmountPaise
		}
		prev = e.EntryHash
	}
	if prev != st.account.LedgerHash {
		return domain.NewError(domain.ErrCodeLedgerInvariant, "account head hash mismatch", map[string]string{"account_id": accountID})
	}
	if trialSum != 0 {
		return domain.NewError(domain.ErrCodeLedgerInvariant, "global trial balance non-zero", map[string]string{"account_id": accountID})
	}
	if st.glBalance[AcctAssetCash] != st.account.CashPaise {
		return domain.NewError(domain.ErrCodeLedgerInvariant, "GL cash mismatch with account cash", map[string]string{"account_id": accountID})
	}
	if st.glBalance[AcctAssetCashReserve] != st.account.ReservedCashPaise {
		return domain.NewError(domain.ErrCodeLedgerInvariant, "GL reserved cash mismatch with account reserved cash", map[string]string{"account_id": accountID})
	}
	return nil
}

// CombinedLedgerHash computes a deterministic SHA-256 hash across all accounts in sorted order.
func (l *Ledger) CombinedLedgerHash() string {
	l.mu.RLock()
	defer l.mu.RUnlock()
	ids := make([]string, 0, len(l.accounts))
	for id := range l.accounts {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	h := sha256.New()
	for _, id := range ids {
		st := l.accounts[id]
		h.Write([]byte(id))
		h.Write([]byte(":"))
		h.Write([]byte(st.account.LedgerHash))
		h.Write([]byte("\n"))
	}
	return hex.EncodeToString(h.Sum(nil))
}

// TrialBalance returns a copy of the double-entry GL balances for an account.
func (l *Ledger) TrialBalance(accountID string) (map[string]domain.Paise, error) {
	l.mu.RLock()
	defer l.mu.RUnlock()
	st, ok := l.accounts[accountID]
	if !ok {
		return nil, domain.NewError(domain.ErrCodeAccountNotFound, "account not found", map[string]string{"account_id": accountID})
	}
	out := make(map[string]domain.Paise, len(st.glBalance))
	for k, v := range st.glBalance {
		out[k] = v
	}
	return out, nil
}

func cloneAccount(a domain.PaperAccount) domain.PaperAccount {
	if a.UnrealizedPnLPaise != nil {
		v := *a.UnrealizedPnLPaise
		a.UnrealizedPnLPaise = &v
	}
	if a.EquityPaise != nil {
		v := *a.EquityPaise
		a.EquityPaise = &v
	}
	return a
}

func cloneEntry(e domain.LedgerEntry) domain.LedgerEntry {
	e.Postings = append([]domain.LedgerPosting(nil), e.Postings...)
	if e.AvgPricePaise != nil {
		v := *e.AvgPricePaise
		e.AvgPricePaise = &v
	}
	return e
}

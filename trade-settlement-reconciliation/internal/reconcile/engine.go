package reconcile

import (
	"fmt"
	"sort"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
)

// Config parameterizes a deterministic reconciliation run.
type Config struct {
	ExecutionMode        domain.ExecutionMode
	AsOfDate             string // YYYY-MM-DD in Asia/Kolkata
	Calendar             *calendar.SettlementCalendar
	FeeRoundingTolerance decimal.Decimal // e.g. 0.0500 INR for statutory rounding diffs
	PriceTolerance       decimal.Decimal // default 0.0000 INR (exact price)
	CorrelationID        string
	NowUTC               time.Time
}

// Engine executes exact & bounded reconciliation, settlement scheduling, and balance calculation.
// Engine is strictly read-only over historical inputs and never emits automatic balancing trades.
type Engine struct {
	cfg Config
}

// NewEngine validates Config and constructs an Engine.
func NewEngine(cfg Config) (*Engine, error) {
	if cfg.ExecutionMode == "" {
		cfg.ExecutionMode = domain.ModeFixture
	}
	if err := domain.ValidateExecutionMode(cfg.ExecutionMode); err != nil {
		return nil, err
	}
	if cfg.Calendar == nil {
		return nil, domain.NewFieldError(domain.ErrInvalidInput, "calendar", "settlement calendar is required")
	}
	if err := domain.ValidateISODate("as_of_date", cfg.AsOfDate); err != nil {
		return nil, err
	}
	if cfg.FeeRoundingTolerance.Sign() < 0 {
		return nil, domain.NewFieldError(domain.ErrInvalidInput, "fee_rounding_tolerance", "tolerance cannot be negative")
	}
	if cfg.PriceTolerance.Sign() < 0 {
		return nil, domain.NewFieldError(domain.ErrInvalidInput, "price_tolerance", "tolerance cannot be negative")
	}
	return &Engine{cfg: cfg}, nil
}

// RequestAutoBalancingTrade always fails closed: the reconciliation engine never auto-books
// balancing trades to hide breaks.
func (e *Engine) RequestAutoBalancingTrade(_ string) error {
	return domain.NewError(
		domain.ErrUnsafeWriteBlocked,
		"automatic balancing trades are prohibited; investigate and record immutable review evidence instead",
	)
}

type matchGroupKey struct {
	Broker    string
	Exchange  domain.Exchange
	Segment   domain.Segment
	Symbol    string
	Side      domain.Side
	TradeDate string
}

// Run executes full reconciliation across trades, contract note lines, and cash ledger entries.
func (e *Engine) Run(
	trades []domain.TradeRecord,
	contractLines []domain.ContractNoteLine,
	cashEntries []domain.CashLedgerEntry,
) (domain.ReconciliationRun, error) {
	started := time.Now().UTC()
	now := e.cfg.NowUTC
	if now.IsZero() {
		now = started
	}
	corrID := e.cfg.CorrelationID
	if corrID == "" {
		corrID = obs.NewCorrelationID("recon")
	}

	// Copy and sort inputs deterministically so results never depend on input iteration order.
	trds := append([]domain.TradeRecord(nil), trades...)
	cns := append([]domain.ContractNoteLine(nil), contractLines...)
	cash := append([]domain.CashLedgerEntry(nil), cashEntries...)

	sort.Slice(trds, func(i, j int) bool { return trds[i].TradeID < trds[j].TradeID })
	sort.Slice(cns, func(i, j int) bool { return cns[i].LineID < cns[j].LineID })
	sort.Slice(cash, func(i, j int) bool { return cash[i].EntryID < cash[j].EntryID })

	sourceHashSet := make(map[string]struct{})
	for _, t := range trds {
		if err := t.Validate(); err != nil {
			return domain.ReconciliationRun{}, err
		}
		sourceHashSet[t.SourceHash] = struct{}{}
	}
	for _, c := range cns {
		if err := c.Validate(); err != nil {
			return domain.ReconciliationRun{}, err
		}
		sourceHashSet[c.SourceHash] = struct{}{}
	}
	for _, eEntry := range cash {
		if err := eEntry.Validate(); err != nil {
			return domain.ReconciliationRun{}, err
		}
		sourceHashSet[eEntry.SourceHash] = struct{}{}
	}

	sourceHashes := make([]string, 0, len(sourceHashSet))
	for h := range sourceHashSet {
		sourceHashes = append(sourceHashes, h)
	}
	sort.Strings(sourceHashes)

	runID := domain.StableID("RUN", e.cfg.AsOfDate, e.cfg.Calendar.Version, strings.Join(sourceHashes, ","), fmt.Sprintf("%d-%d-%d", len(trds), len(cns), len(cash)))

	// Group trades and contract note lines by canonical instrument/date/side key.
	tradesByKey := make(map[matchGroupKey][]domain.TradeRecord)
	cnsByKey := make(map[matchGroupKey][]domain.ContractNoteLine)
	allKeysMap := make(map[matchGroupKey]struct{})

	for _, t := range trds {
		k := matchGroupKey{t.Broker, t.Exchange, t.Segment, t.Symbol, t.Side, t.TradeDate}
		tradesByKey[k] = append(tradesByKey[k], t)
		allKeysMap[k] = struct{}{}
	}
	for _, c := range cns {
		k := matchGroupKey{c.Broker, c.Exchange, c.Segment, c.Symbol, c.Side, c.TradeDate}
		cnsByKey[k] = append(cnsByKey[k], c)
		allKeysMap[k] = struct{}{}
	}

	keys := make([]matchGroupKey, 0, len(allKeysMap))
	for k := range allKeysMap {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool {
		a, b := keys[i], keys[j]
		if a.TradeDate != b.TradeDate {
			return a.TradeDate < b.TradeDate
		}
		if a.Broker != b.Broker {
			return a.Broker < b.Broker
		}
		if a.Symbol != b.Symbol {
			return a.Symbol < b.Symbol
		}
		if a.Segment != b.Segment {
			return a.Segment < b.Segment
		}
		return a.Side < b.Side
	})

	var matches []domain.MatchRecord
	var breaks []domain.ReconciliationBreak
	exactCount := 0
	partialCount := 0

	for _, k := range keys {
		tList := tradesByKey[k]
		cList := cnsByKey[k]
		matchedT := make([]bool, len(tList))
		matchedC := make([]bool, len(cList))

		// Pass 1: Exact 1-to-1 match on ExchangeOrderID (if present) + exact Qty + exact Price.
		for ti, t := range tList {
			if matchedT[ti] {
				continue
			}
			for ci, c := range cList {
				if matchedC[ci] {
					continue
				}
				orderMatch := t.ExchangeOrderID != "" && c.ExchangeOrderID != "" && t.ExchangeOrderID == c.ExchangeOrderID
				if orderMatch && t.Quantity == c.Quantity && t.Price.Equal(c.Price) {
					matchedT[ti] = true
					matchedC[ci] = true
					m, feeBreaks := e.evaluateMatchedPair(runID, corrID, now, []domain.TradeRecord{t}, []domain.ContractNoteLine{c}, "EXACT")
					matches = append(matches, m)
					breaks = append(breaks, feeBreaks...)
					exactCount++
					break
				}
			}
		}

		// Pass 2: Exact 1-to-1 match on Qty + Price (when ExchangeOrderID absent or non-overlapping).
		for ti, t := range tList {
			if matchedT[ti] {
				continue
			}
			for ci, c := range cList {
				if matchedC[ci] {
					continue
				}
				if t.Quantity == c.Quantity && t.Price.Equal(c.Price) {
					matchedT[ti] = true
					matchedC[ci] = true
					m, feeBreaks := e.evaluateMatchedPair(runID, corrID, now, []domain.TradeRecord{t}, []domain.ContractNoteLine{c}, "EXACT")
					matches = append(matches, m)
					breaks = append(breaks, feeBreaks...)
					exactCount++
					break
				}
			}
		}

		// Pass 3: Aggregated fills at identical Price (multiple broker fills matching one/many contract lines with equal total Qty).
		remTradesByPrice := make(map[int64][]int)
		remCNsByPrice := make(map[int64][]int)
		priceKeysMap := make(map[int64]struct{})
		for ti, t := range tList {
			if !matchedT[ti] {
				remTradesByPrice[t.Price.Scaled()] = append(remTradesByPrice[t.Price.Scaled()], ti)
				priceKeysMap[t.Price.Scaled()] = struct{}{}
			}
		}
		for ci, c := range cList {
			if !matchedC[ci] {
				remCNsByPrice[c.Price.Scaled()] = append(remCNsByPrice[c.Price.Scaled()], ci)
				priceKeysMap[c.Price.Scaled()] = struct{}{}
			}
		}

		priceKeys := make([]int64, 0, len(priceKeysMap))
		for pk := range priceKeysMap {
			priceKeys = append(priceKeys, pk)
		}
		sort.Slice(priceKeys, func(i, j int) bool { return priceKeys[i] < priceKeys[j] })

		for _, pk := range priceKeys {
			tIdxs := remTradesByPrice[pk]
			cIdxs := remCNsByPrice[pk]
			if len(tIdxs) == 0 || len(cIdxs) == 0 {
				continue
			}
			var subT []domain.TradeRecord
			var subC []domain.ContractNoteLine
			var sumTQty, sumCQty int64
			for _, ti := range tIdxs {
				matchedT[ti] = true
				subT = append(subT, tList[ti])
				sumTQty += tList[ti].Quantity
			}
			for _, ci := range cIdxs {
				matchedC[ci] = true
				subC = append(subC, cList[ci])
				sumCQty += cList[ci].Quantity
			}

			if sumTQty == sumCQty {
				m, feeBreaks := e.evaluateMatchedPair(runID, corrID, now, subT, subC, "AGGREGATED")
				matches = append(matches, m)
				breaks = append(breaks, feeBreaks...)
				exactCount++
			} else {
				// Partial quantity match: record matched portion AND emit explicit PARTIAL_MATCH break!
				m, feeBreaks := e.evaluateMatchedPair(runID, corrID, now, subT, subC, "PARTIAL")
				matches = append(matches, m)
				breaks = append(breaks, feeBreaks...)
				partialCount++

				expQ := sumTQty
				obsQ := sumCQty
				diffQty := sumCQty - sumTQty
				expGross := decimal.Zero()
				for _, t := range subT {
					expGross = expGross.Add(t.GrossAmount)
				}
				obsGross := decimal.Zero()
				for _, c := range subC {
					obsGross = obsGross.Add(c.GrossAmount)
				}
				breaks = append(breaks, domain.ReconciliationBreak{
					SchemaVersion:       domain.SchemaVersion,
					BreakID:             domain.StableID("BRK", runID, string(domain.BreakPartialMatch), k.Broker, k.Symbol, k.TradeDate, strings.Join(m.TradeRecordIDs, ",")),
					RunID:               runID,
					CorrelationID:       corrID,
					Category:            domain.BreakPartialMatch,
					Severity:            domain.SeverityHigh,
					Status:              domain.BreakOpen,
					Broker:              k.Broker,
					Exchange:            k.Exchange,
					Segment:             k.Segment,
					Symbol:              k.Symbol,
					ISIN:                firstISIN(subT, subC),
					TradeDate:           k.TradeDate,
					ExpectedValue:       decimal.Some(expGross),
					ObservedValue:       decimal.Some(obsGross),
					Variance:            decimal.Some(obsGross.Sub(expGross)),
					ToleranceApplied:    decimal.Some(decimal.Zero()),
					ExpectedQuantity:    &expQ,
					ObservedQuantity:    &obsQ,
					TradeRecordIDs:      m.TradeRecordIDs,
					ContractNoteLineIDs: m.ContractNoteLineIDs,
					SourceHashes:        collectHashes(subT, subC),
					Summary: fmt.Sprintf("Partial quantity match for %s %s (%s): trade qty=%d vs contract note qty=%d (diff=%+d %s)",
						k.Side, k.Symbol, k.TradeDate, sumTQty, sumCQty, diffQty, subT[0].InstrumentUnit),
					CreatedAtUTC: now,
				})
			}
		}

		// Pass 4: Remaining unmatched items with same Quantity but differing Price -> PRICE_MISMATCH.
		for ti, t := range tList {
			if matchedT[ti] {
				continue
			}
			for ci, c := range cList {
				if matchedC[ci] {
					continue
				}
				if t.Quantity == c.Quantity {
					matchedT[ti] = true
					matchedC[ci] = true
					priceDiff := c.Price.Sub(t.Price)
					sev := domain.SeverityHigh
					if priceDiff.Abs().Cmp(e.cfg.PriceTolerance) <= 0 {
						sev = domain.SeverityLow
					}
					expQ := t.Quantity
					obsQ := c.Quantity
					breaks = append(breaks, domain.ReconciliationBreak{
						SchemaVersion:       domain.SchemaVersion,
						BreakID:             domain.StableID("BRK", runID, string(domain.BreakPriceMismatch), t.TradeID, c.LineID),
						RunID:               runID,
						CorrelationID:       corrID,
						Category:            domain.BreakPriceMismatch,
						Severity:            sev,
						Status:              domain.BreakOpen,
						Broker:              k.Broker,
						Exchange:            k.Exchange,
						Segment:             k.Segment,
						Symbol:              k.Symbol,
						ISIN:                firstISIN([]domain.TradeRecord{t}, []domain.ContractNoteLine{c}),
						TradeDate:           k.TradeDate,
						ExpectedValue:       decimal.Some(t.Price),
						ObservedValue:       decimal.Some(c.Price),
						Variance:            decimal.Some(priceDiff),
						ToleranceApplied:    decimal.Some(e.cfg.PriceTolerance),
						ExpectedQuantity:    &expQ,
						ObservedQuantity:    &obsQ,
						TradeRecordIDs:      []string{t.TradeID},
						ContractNoteLineIDs: []string{c.LineID},
						SourceHashes:        collectHashes([]domain.TradeRecord{t}, []domain.ContractNoteLine{c}),
						Summary: fmt.Sprintf("Price mismatch for %s %s (%s): trade price=%s vs contract note price=%s (diff=%s INR)",
							t.Side, t.Symbol, t.TradeDate, t.Price.String(), c.Price.String(), priceDiff.String()),
						CreatedAtUTC: now,
					})
					break
				}
			}
		}

		// Pass 5: Explicitly surface any remaining unmatched trades or contract note lines.
		for ti, t := range tList {
			if matchedT[ti] {
				continue
			}
			expQ := t.Quantity
			obsQ := int64(0)
			breaks = append(breaks, domain.ReconciliationBreak{
				SchemaVersion:    domain.SchemaVersion,
				BreakID:          domain.StableID("BRK", runID, string(domain.BreakUnmatchedTrade), t.TradeID),
				RunID:            runID,
				CorrelationID:    corrID,
				Category:         domain.BreakUnmatchedTrade,
				Severity:         domain.SeverityHigh,
				Status:           domain.BreakOpen,
				Broker:           t.Broker,
				Exchange:         t.Exchange,
				Segment:          t.Segment,
				Symbol:           t.Symbol,
				ISIN:             t.ISIN,
				TradeDate:        t.TradeDate,
				ExpectedValue:    decimal.Some(t.GrossAmount),
				ObservedValue:    decimal.None(),
				Variance:         decimal.None(),
				ExpectedQuantity: &expQ,
				ObservedQuantity: &obsQ,
				TradeRecordIDs:   []string{t.TradeID},
				SourceHashes:     []string{t.SourceHash},
				Summary:          fmt.Sprintf("Unmatched broker trade %s (%s %d %s @ %s INR): no corresponding contract note line", t.TradeID, t.Side, t.Quantity, t.Symbol, t.Price.String2()),
				CreatedAtUTC:     now,
			})
		}

		for ci, c := range cList {
			if matchedC[ci] {
				continue
			}
			expQ := int64(0)
			obsQ := c.Quantity
			breaks = append(breaks, domain.ReconciliationBreak{
				SchemaVersion:       domain.SchemaVersion,
				BreakID:             domain.StableID("BRK", runID, string(domain.BreakUnmatchedContractNote), c.LineID),
				RunID:               runID,
				CorrelationID:       corrID,
				Category:            domain.BreakUnmatchedContractNote,
				Severity:            domain.SeverityHigh,
				Status:              domain.BreakOpen,
				Broker:              c.Broker,
				Exchange:            c.Exchange,
				Segment:             c.Segment,
				Symbol:              c.Symbol,
				ISIN:                c.ISIN,
				TradeDate:           c.TradeDate,
				ExpectedValue:       decimal.None(),
				ObservedValue:       decimal.Some(c.GrossAmount),
				Variance:            decimal.None(),
				ExpectedQuantity:    &expQ,
				ObservedQuantity:    &obsQ,
				ContractNoteLineIDs: []string{c.LineID},
				SourceHashes:        []string{c.SourceHash},
				Summary:             fmt.Sprintf("Unmatched contract note line %s (%s line %d: %s %d %s @ %s INR): missing from broker trade fills", c.LineID, c.ContractNoteNo, c.LineNo, c.Side, c.Quantity, c.Symbol, c.Price.String2()),
				CreatedAtUTC:        now,
			})
		}
	}

	// Pass 6: Settlement calendar date validation on contract note stated settlement dates + obligation generation.
	obligations, settleBreaks, err := e.buildSettlementObligations(runID, corrID, now, trds, cns, cash)
	if err != nil {
		return domain.ReconciliationRun{}, err
	}
	breaks = append(breaks, settleBreaks...)

	// Pass 7: Pending vs Settled cash balance summary per broker as of AsOfDate.
	balances := e.computeBalances(cash, obligations)

	// Sort breaks deterministically by Severity/Category/BreakID.
	sort.Slice(breaks, func(i, j int) bool {
		if breaks[i].TradeDate != breaks[j].TradeDate {
			return breaks[i].TradeDate < breaks[j].TradeDate
		}
		if breaks[i].Category != breaks[j].Category {
			return breaks[i].Category < breaks[j].Category
		}
		return breaks[i].BreakID < breaks[j].BreakID
	})

	byCat := make(map[domain.BreakCategory]int)
	for _, b := range breaks {
		byCat[b.Category]++
	}

	completed := time.Now().UTC()
	return domain.ReconciliationRun{
		SchemaVersion:        domain.SchemaVersion,
		RunID:                runID,
		CorrelationID:        corrID,
		ExecutionMode:        e.cfg.ExecutionMode,
		AsOfDate:             e.cfg.AsOfDate,
		CalendarVersion:      e.cfg.Calendar.Version,
		FeeRoundingTolerance: e.cfg.FeeRoundingTolerance,
		PriceTolerance:       e.cfg.PriceTolerance,
		StartedAtUTC:         started,
		CompletedAtUTC:       completed,
		DurationMS:           float64(completed.Sub(started).Microseconds()) / 1000.0,
		TradesEvaluated:      len(trds),
		ContractLinesEval:    len(cns),
		CashEntriesEval:      len(cash),
		ExactMatches:         exactCount,
		PartialMatches:       partialCount,
		TotalBreaks:          len(breaks),
		BreaksByCategory:     byCat,
		Matches:              matches,
		Breaks:               breaks,
		Obligations:          obligations,
		Balances:             balances,
		SourceHashes:         sourceHashes,
	}, nil
}

func (e *Engine) evaluateMatchedPair(
	runID, corrID string,
	now time.Time,
	trades []domain.TradeRecord,
	cns []domain.ContractNoteLine,
	matchType string,
) (domain.MatchRecord, []domain.ReconciliationBreak) {
	var tIDs, cIDs []string
	var tQty, cQty int64
	tFeeSum := decimal.Zero()
	tFeeKnown := false
	for _, t := range trades {
		tIDs = append(tIDs, t.TradeID)
		tQty += t.Quantity
		if t.TotalCharges.Set {
			tFeeSum = tFeeSum.Add(t.TotalCharges.Value)
			tFeeKnown = true
		}
	}
	cFeeSum := decimal.Zero()
	cFeeKnown := false
	for _, c := range cns {
		cIDs = append(cIDs, c.LineID)
		cQty += c.Quantity
		if c.TotalCharges.Set {
			cFeeSum = cFeeSum.Add(c.TotalCharges.Value)
			cFeeKnown = true
		}
	}

	matchedQty := tQty
	if cQty < matchedQty {
		matchedQty = cQty
	}

	var feeVar decimal.OptionalDecimal
	var feeBreaks []domain.ReconciliationBreak
	// Only classify fee rounding / fee mismatch breaks when quantities match;
	// on partial quantity matches, PARTIAL_MATCH is the root-cause break.
	if tFeeKnown && cFeeKnown && tQty == cQty {
		diff := cFeeSum.Sub(tFeeSum)
		feeVar = decimal.Some(diff)
		if !diff.IsZero() {
			if diff.Abs().Cmp(e.cfg.FeeRoundingTolerance) <= 0 {
				if matchType == "EXACT" {
					matchType = "BOUNDED_FEE_ROUNDING"
				}
				feeBreaks = append(feeBreaks, domain.ReconciliationBreak{
					SchemaVersion:       domain.SchemaVersion,
					BreakID:             domain.StableID("BRK", runID, string(domain.BreakFeeRoundingDiff), strings.Join(tIDs, ","), strings.Join(cIDs, ",")),
					RunID:               runID,
					CorrelationID:       corrID,
					Category:            domain.BreakFeeRoundingDiff,
					Severity:            domain.SeverityLow,
					Status:              domain.BreakOpen,
					Broker:              trades[0].Broker,
					Exchange:            trades[0].Exchange,
					Segment:             trades[0].Segment,
					Symbol:              trades[0].Symbol,
					ISIN:                firstISIN(trades, cns),
					TradeDate:           trades[0].TradeDate,
					ExpectedValue:       decimal.Some(tFeeSum),
					ObservedValue:       decimal.Some(cFeeSum),
					Variance:            decimal.Some(diff),
					ToleranceApplied:    decimal.Some(e.cfg.FeeRoundingTolerance),
					TradeRecordIDs:      tIDs,
					ContractNoteLineIDs: cIDs,
					SourceHashes:        collectHashes(trades, cns),
					Summary: fmt.Sprintf("Fee rounding difference classified within %s INR tolerance for %s (%s): trade fees=%s vs contract note fees=%s (diff=%s INR)",
						e.cfg.FeeRoundingTolerance.String(), trades[0].Symbol, trades[0].TradeDate, tFeeSum.String(), cFeeSum.String(), diff.String()),
					CreatedAtUTC: now,
				})
			} else {
				feeBreaks = append(feeBreaks, domain.ReconciliationBreak{
					SchemaVersion:       domain.SchemaVersion,
					BreakID:             domain.StableID("BRK", runID, string(domain.BreakFeeMismatch), strings.Join(tIDs, ","), strings.Join(cIDs, ",")),
					RunID:               runID,
					CorrelationID:       corrID,
					Category:            domain.BreakFeeMismatch,
					Severity:            domain.SeverityHigh,
					Status:              domain.BreakOpen,
					Broker:              trades[0].Broker,
					Exchange:            trades[0].Exchange,
					Segment:             trades[0].Segment,
					Symbol:              trades[0].Symbol,
					ISIN:                firstISIN(trades, cns),
					TradeDate:           trades[0].TradeDate,
					ExpectedValue:       decimal.Some(tFeeSum),
					ObservedValue:       decimal.Some(cFeeSum),
					Variance:            decimal.Some(diff),
					ToleranceApplied:    decimal.Some(e.cfg.FeeRoundingTolerance),
					TradeRecordIDs:      tIDs,
					ContractNoteLineIDs: cIDs,
					SourceHashes:        collectHashes(trades, cns),
					Summary: fmt.Sprintf("Fee mismatch exceeds %s INR tolerance for %s (%s): trade fees=%s vs contract note fees=%s (diff=%s INR)",
						e.cfg.FeeRoundingTolerance.String(), trades[0].Symbol, trades[0].TradeDate, tFeeSum.String(), cFeeSum.String(), diff.String()),
					CreatedAtUTC: now,
				})
			}
		}
	}

	m := domain.MatchRecord{
		MatchID:             domain.StableID("MCH", runID, strings.Join(tIDs, ","), strings.Join(cIDs, ",")),
		MatchType:           matchType,
		Broker:              trades[0].Broker,
		Exchange:            trades[0].Exchange,
		Segment:             trades[0].Segment,
		Symbol:              trades[0].Symbol,
		Side:                trades[0].Side,
		TradeDate:           trades[0].TradeDate,
		MatchedQuantity:     matchedQty,
		TradeQuantity:       tQty,
		ContractQuantity:    cQty,
		Price:               trades[0].Price,
		FeeVariance:         feeVar,
		TradeRecordIDs:      tIDs,
		ContractNoteLineIDs: cIDs,
	}
	return m, feeBreaks
}

type obligationGroupKey struct {
	Broker    string
	Exchange  domain.Exchange
	Segment   domain.Segment
	TradeDate string
	Symbol    string
	ISIN      string
	GrossSide domain.Side // Empty for netted segments (EQ/EQT0/FO), populated for T2T gross
}

func (e *Engine) buildSettlementObligations(
	runID, corrID string,
	now time.Time,
	trades []domain.TradeRecord,
	cns []domain.ContractNoteLine,
	cash []domain.CashLedgerEntry,
) ([]domain.SettlementObligation, []domain.ReconciliationBreak, error) {
	var breaks []domain.ReconciliationBreak

	// Index cash entries by ReferenceID (contract note no) for cash-settlement reconciliation.
	cashByRef := make(map[string][]domain.CashLedgerEntry)
	for _, ce := range cash {
		if ce.ReferenceID != "" {
			key := ce.Broker + "|" + ce.ReferenceID
			cashByRef[key] = append(cashByRef[key], ce)
		}
	}

	// Build obligations from contract note lines (authoritative exchange-settled obligations).
	groups := make(map[obligationGroupKey]*domain.SettlementObligation)
	cnSets := make(map[obligationGroupKey]map[string]struct{})
	groupKeys := make([]obligationGroupKey, 0)

	// Index trades by broker+symbol+tradeDate for linking trade IDs into obligations.
	tradeIDsBySymDate := make(map[string][]string)
	for _, t := range trades {
		k := fmt.Sprintf("%s|%s|%s|%s", t.Broker, t.Segment, t.TradeDate, t.Symbol)
		tradeIDsBySymDate[k] = append(tradeIDsBySymDate[k], t.TradeID)
	}

	for _, c := range cns {
		due, err := e.cfg.Calendar.ComputeDueDate(c.Segment, c.TradeDate)
		if err != nil {
			return nil, nil, err
		}

		// Verify contract note stated settlement date against calendar due date if present.
		if c.SettlementDate != "" && c.SettlementDate != due.DueDate {
			breaks = append(breaks, domain.ReconciliationBreak{
				SchemaVersion:       domain.SchemaVersion,
				BreakID:             domain.StableID("BRK", runID, string(domain.BreakSettlementDateDiff), c.LineID),
				RunID:               runID,
				CorrelationID:       corrID,
				Category:            domain.BreakSettlementDateDiff,
				Severity:            domain.SeverityMedium,
				Status:              domain.BreakOpen,
				Broker:              c.Broker,
				Exchange:            c.Exchange,
				Segment:             c.Segment,
				Symbol:              c.Symbol,
				ISIN:                c.ISIN,
				TradeDate:           c.TradeDate,
				ContractNoteLineIDs: []string{c.LineID},
				SourceHashes:        []string{c.SourceHash},
				Summary: fmt.Sprintf("Contract note %s states settlement date %s, but calendar %s computes %s for %s %s",
					c.ContractNoteNo, c.SettlementDate, due.CalendarVersion, due.DueDate, c.Segment, c.TradeDate),
				CreatedAtUTC: now,
			})
		}

		gk := obligationGroupKey{
			Broker:    c.Broker,
			Exchange:  c.Exchange,
			Segment:   c.Segment,
			TradeDate: c.TradeDate,
			Symbol:    c.Symbol,
			ISIN:      c.ISIN,
		}
		if due.GrossSettlement {
			gk.GrossSide = c.Side
		}

		ob, exists := groups[gk]
		if !exists {
			ob = &domain.SettlementObligation{
				SchemaVersion:   domain.SchemaVersion,
				ObligationID:    domain.StableID("OBL", gk.Broker, string(gk.Exchange), string(gk.Segment), gk.TradeDate, gk.Symbol, string(gk.GrossSide)),
				Broker:          c.Broker,
				Exchange:        c.Exchange,
				Segment:         c.Segment,
				SettlementCycle: due.CycleName,
				CalendarVersion: due.CalendarVersion,
				TradeDate:       c.TradeDate,
				NominalDueDate:  due.NominalDueDate,
				DueDate:         due.DueDate,
				HolidayShifts:   due.HolidayShifts,
				Symbol:          c.Symbol,
				ISIN:            c.ISIN,
				InstrumentUnit:  c.InstrumentUnit,
				Currency:        c.Currency,
				FundsObligation: decimal.Zero(),
				SettledAmount:   decimal.Zero(),
				PendingAmount:   decimal.Zero(),
				AsOfDate:        e.cfg.AsOfDate,
				LinkedTradeIDs:  tradeIDsBySymDate[fmt.Sprintf("%s|%s|%s|%s", c.Broker, c.Segment, c.TradeDate, c.Symbol)],
			}
			groups[gk] = ob
			cnSets[gk] = make(map[string]struct{})
			groupKeys = append(groupKeys, gk)
		}

		if c.Side == domain.SideBuy {
			ob.NetQuantity += c.Quantity
			ob.GrossBuyQuantity += c.Quantity
		} else {
			ob.NetQuantity -= c.Quantity
			ob.GrossSellQuantity += c.Quantity
		}

		var lineNet decimal.Decimal
		if c.NetAmount.Set {
			lineNet = c.NetAmount.Value
		} else {
			charges := decimal.Zero()
			if c.TotalCharges.Set {
				charges = c.TotalCharges.Value
			}
			if c.Side == domain.SideBuy {
				lineNet = c.GrossAmount.Add(charges).Neg()
			} else {
				lineNet = c.GrossAmount.Sub(charges)
			}
		}
		ob.FundsObligation = ob.FundsObligation.Add(lineNet)
		ob.LinkedContractLineIDs = append(ob.LinkedContractLineIDs, c.LineID)
		cnSets[gk][c.ContractNoteNo] = struct{}{}
	}

	sort.Slice(groupKeys, func(i, j int) bool {
		a, b := groupKeys[i], groupKeys[j]
		if a.TradeDate != b.TradeDate {
			return a.TradeDate < b.TradeDate
		}
		if a.Broker != b.Broker {
			return a.Broker < b.Broker
		}
		if a.Symbol != b.Symbol {
			return a.Symbol < b.Symbol
		}
		return a.GrossSide < b.GrossSide
	})

	// Also reconcile contract-note-level net cash obligation against CashLedgerEntry by ReferenceID.
	cnExpectedNet := make(map[string]decimal.Decimal)
	cnDueDate := make(map[string]string)
	cnTradeDate := make(map[string]string)
	cnLineIDs := make(map[string][]string)
	cnHashes := make(map[string][]string)
	cnKeys := make([]string, 0)

	for _, c := range cns {
		ck := c.Broker + "|" + c.ContractNoteNo
		if _, seen := cnExpectedNet[ck]; !seen {
			cnKeys = append(cnKeys, ck)
			due, _ := e.cfg.Calendar.ComputeDueDate(c.Segment, c.TradeDate)
			cnDueDate[ck] = due.DueDate
			cnTradeDate[ck] = c.TradeDate
		}
		var lineNet decimal.Decimal
		if c.NetAmount.Set {
			lineNet = c.NetAmount.Value
		} else {
			charges := decimal.Zero()
			if c.TotalCharges.Set {
				charges = c.TotalCharges.Value
			}
			if c.Side == domain.SideBuy {
				lineNet = c.GrossAmount.Add(charges).Neg()
			} else {
				lineNet = c.GrossAmount.Sub(charges)
			}
		}
		cnExpectedNet[ck] = cnExpectedNet[ck].Add(lineNet)
		cnLineIDs[ck] = append(cnLineIDs[ck], c.LineID)
		cnHashes[ck] = append(cnHashes[ck], c.SourceHash)
	}
	sort.Strings(cnKeys)

	cnSettledMap := make(map[string]bool)
	cnLedgerIDs := make(map[string][]string)
	for _, ck := range cnKeys {
		parts := strings.SplitN(ck, "|", 2)
		broker, cnNo := parts[0], parts[1]
		expected := cnExpectedNet[ck]
		dueDate := cnDueDate[ck]
		entries := cashByRef[ck]

		settledSum := decimal.Zero()
		allSum := decimal.Zero()
		var entryIDs []string
		var hashes []string
		hashes = append(hashes, uniqueStrings(cnHashes[ck])...)
		for _, ce := range entries {
			allSum = allSum.Add(ce.SignedAmount)
			if ce.ValueDate <= e.cfg.AsOfDate {
				settledSum = settledSum.Add(ce.SignedAmount)
			}
			entryIDs = append(entryIDs, ce.EntryID)
			hashes = append(hashes, ce.SourceHash)
		}
		cnLedgerIDs[ck] = entryIDs

		if len(entries) > 0 {
			diff := allSum.Sub(expected)
			if diff.Abs().Cmp(e.cfg.FeeRoundingTolerance) > 0 {
				breaks = append(breaks, domain.ReconciliationBreak{
					SchemaVersion:       domain.SchemaVersion,
					BreakID:             domain.StableID("BRK", runID, string(domain.BreakCashLedgerMismatch), broker, cnNo),
					RunID:               runID,
					CorrelationID:       corrID,
					Category:            domain.BreakCashLedgerMismatch,
					Severity:            domain.SeverityHigh,
					Status:              domain.BreakOpen,
					Broker:              broker,
					TradeDate:           cnTradeDate[ck],
					ExpectedValue:       decimal.Some(expected),
					ObservedValue:       decimal.Some(allSum),
					Variance:            decimal.Some(diff),
					ToleranceApplied:    decimal.Some(e.cfg.FeeRoundingTolerance),
					ContractNoteLineIDs: cnLineIDs[ck],
					CashLedgerEntryIDs:  entryIDs,
					SourceHashes:        uniqueStrings(hashes),
					Summary: fmt.Sprintf("Cash ledger posting for contract note %s does not match net obligation: expected=%s INR vs ledger=%s INR (diff=%s INR)",
						cnNo, expected.String(), allSum.String(), diff.String()),
					CreatedAtUTC: now,
				})
			} else if settledSum.Sub(expected).Abs().Cmp(e.cfg.FeeRoundingTolerance) <= 0 {
				cnSettledMap[ck] = true
			}
		} else if dueDate <= e.cfg.AsOfDate {
			breaks = append(breaks, domain.ReconciliationBreak{
				SchemaVersion:       domain.SchemaVersion,
				BreakID:             domain.StableID("BRK", runID, string(domain.BreakCashLedgerMismatch), broker, cnNo, "MISSING"),
				RunID:               runID,
				CorrelationID:       corrID,
				Category:            domain.BreakCashLedgerMismatch,
				Severity:            domain.SeverityHigh,
				Status:              domain.BreakOpen,
				Broker:              broker,
				TradeDate:           cnTradeDate[ck],
				ExpectedValue:       decimal.Some(expected),
				ObservedValue:       decimal.None(),
				Variance:            decimal.None(),
				ContractNoteLineIDs: cnLineIDs[ck],
				SourceHashes:        uniqueStrings(hashes),
				Summary:             fmt.Sprintf("Settlement due date %s reached (as_of=%s) for contract note %s, but no cash ledger settlement entry was posted", dueDate, e.cfg.AsOfDate, cnNo),
				CreatedAtUTC:        now,
			})
		}
	}

	obligations := make([]domain.SettlementObligation, 0, len(groupKeys))
	for _, gk := range groupKeys {
		ob := groups[gk]
		cnNos := make([]string, 0, len(cnSets[gk]))
		allSettled := len(cnSets[gk]) > 0
		anySettled := false
		var linkedCash []string
		for cnNo := range cnSets[gk] {
			cnNos = append(cnNos, cnNo)
			ck := ob.Broker + "|" + cnNo
			if cnSettledMap[ck] {
				anySettled = true
			} else {
				allSettled = false
			}
			linkedCash = append(linkedCash, cnLedgerIDs[ck]...)
		}
		sort.Strings(cnNos)
		ob.ContractNoteNos = cnNos
		ob.LinkedCashEntryIDs = uniqueStrings(linkedCash)

		switch {
		case allSettled:
			ob.Status = domain.ObligationSettled
			ob.SettledAmount = ob.FundsObligation
			ob.PendingAmount = decimal.Zero()
		case anySettled:
			ob.Status = domain.ObligationPartiallySettled
			ob.PendingAmount = ob.FundsObligation
		case ob.DueDate <= e.cfg.AsOfDate:
			ob.Status = domain.ObligationOverdue
			ob.PendingAmount = ob.FundsObligation
		default:
			ob.Status = domain.ObligationPending
			ob.PendingAmount = ob.FundsObligation
		}
		obligations = append(obligations, *ob)
	}

	return obligations, breaks, nil
}

func (e *Engine) computeBalances(cash []domain.CashLedgerEntry, obligations []domain.SettlementObligation) []domain.BalanceSummary {
	brokersMap := make(map[string]*domain.BalanceSummary)
	ensure := func(broker string) *domain.BalanceSummary {
		b, ok := brokersMap[broker]
		if !ok {
			b = &domain.BalanceSummary{
				Broker:              broker,
				Currency:            domain.CurrencyINR,
				AsOfDate:            e.cfg.AsOfDate,
				SettledCashBalance:  decimal.Zero(),
				PendingPayIn:        decimal.Zero(),
				PendingPayOut:       decimal.Zero(),
				NetProjectedBalance: decimal.Zero(),
			}
			brokersMap[broker] = b
		}
		return b
	}

	for _, ce := range cash {
		if ce.ValueDate <= e.cfg.AsOfDate {
			b := ensure(ce.Broker)
			b.SettledCashBalance = b.SettledCashBalance.Add(ce.SignedAmount)
			b.LedgerEntriesCounted++
		}
	}

	for _, ob := range obligations {
		b := ensure(ob.Broker)
		switch ob.Status {
		case domain.ObligationSettled:
			b.SettledObligations++
		case domain.ObligationOverdue:
			b.OverdueObligations++
			if ob.PendingAmount.Sign() < 0 {
				b.PendingPayIn = b.PendingPayIn.Add(ob.PendingAmount.Abs())
			} else if ob.PendingAmount.Sign() > 0 {
				b.PendingPayOut = b.PendingPayOut.Add(ob.PendingAmount)
			}
		default:
			b.PendingObligations++
			if ob.PendingAmount.Sign() < 0 {
				b.PendingPayIn = b.PendingPayIn.Add(ob.PendingAmount.Abs())
			} else if ob.PendingAmount.Sign() > 0 {
				b.PendingPayOut = b.PendingPayOut.Add(ob.PendingAmount)
			}
		}
	}

	brokerNames := make([]string, 0, len(brokersMap))
	for k := range brokersMap {
		brokerNames = append(brokerNames, k)
	}
	sort.Strings(brokerNames)

	out := make([]domain.BalanceSummary, 0, len(brokerNames))
	for _, name := range brokerNames {
		b := brokersMap[name]
		b.NetProjectedBalance = b.SettledCashBalance.Sub(b.PendingPayIn).Add(b.PendingPayOut)
		out = append(out, *b)
	}
	return out
}

func firstISIN(trades []domain.TradeRecord, cns []domain.ContractNoteLine) string {
	for _, t := range trades {
		if t.ISIN != "" {
			return t.ISIN
		}
	}
	for _, c := range cns {
		if c.ISIN != "" {
			return c.ISIN
		}
	}
	return ""
}

func collectHashes(trades []domain.TradeRecord, cns []domain.ContractNoteLine) []string {
	var raw []string
	for _, t := range trades {
		raw = append(raw, t.SourceHash)
	}
	for _, c := range cns {
		raw = append(raw, c.SourceHash)
	}
	return uniqueStrings(raw)
}

func uniqueStrings(in []string) []string {
	seen := make(map[string]struct{}, len(in))
	out := make([]string, 0, len(in))
	for _, s := range in {
		if s == "" {
			continue
		}
		if _, ok := seen[s]; !ok {
			seen[s] = struct{}{}
			out = append(out, s)
		}
	}
	sort.Strings(out)
	return out
}

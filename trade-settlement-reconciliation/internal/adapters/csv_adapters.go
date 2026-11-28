package adapters

import (
	"bytes"
	"encoding/csv"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
)

// ParseOptions controls adapter validation, execution mode, redaction, and timestamps.
type ParseOptions struct {
	FileName        string
	SourceName      string
	BrokerFallback  string
	ExecutionMode   domain.ExecutionMode
	StrictRedaction bool
	NowUTC          time.Time
}

func (o ParseOptions) now() time.Time {
	if o.NowUTC.IsZero() {
		return time.Now().UTC()
	}
	return o.NowUTC.UTC()
}

func (o ParseOptions) mode() domain.ExecutionMode {
	if o.ExecutionMode == "" {
		return domain.ModeFixture
	}
	return o.ExecutionMode
}

func checkRedaction(raw []byte, strict bool) error {
	if !strict {
		return nil
	}
	if bad, kind := obs.ContainsSensitivePII(string(raw)); bad {
		return domain.NewError(domain.ErrRedactionViolation, fmt.Sprintf("unredacted sensitive data detected (%s); redact before offline ingestion", kind))
	}
	return nil
}

func hashAccountRef(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return "ACCT_UNKNOWN"
	}
	if strings.HasPrefix(s, "SYNTH_") || strings.HasPrefix(s, "REDACTED_") {
		return s
	}
	return "REDACTED_" + domain.SHA256Hex([]byte(s))[:10]
}

func indexHeaders(header []string) map[string]int {
	idx := make(map[string]int, len(header))
	for i, h := range header {
		key := strings.ToLower(strings.TrimSpace(strings.TrimPrefix(h, "\uFEFF")))
		idx[key] = i
	}
	return idx
}

func col(row []string, idx map[string]int, names ...string) string {
	for _, n := range names {
		if i, ok := idx[n]; ok && i < len(row) {
			return strings.TrimSpace(row[i])
		}
	}
	return ""
}

func parseTimeUTC(raw, fallbackDate string, now time.Time) time.Time {
	s := strings.TrimSpace(raw)
	if s != "" {
		for _, layout := range []string{time.RFC3339Nano, time.RFC3339, "2006-01-02 15:04:05"} {
			if t, err := time.Parse(layout, s); err == nil {
				return t.UTC()
			}
		}
	}
	if fallbackDate != "" {
		if t, err := time.Parse("2006-01-02", fallbackDate); err == nil {
			// Default IST market close 15:30 IST = 10:00 UTC when trade time is omitted.
			return time.Date(t.Year(), t.Month(), t.Day(), 10, 0, 0, 0, time.UTC)
		}
	}
	return now
}

func parseFees(row []string, idx map[string]int) (domain.FeeBreakdown, error) {
	var fb domain.FeeBreakdown
	var err error
	if fb.Brokerage, err = decimal.ParseOptional(col(row, idx, "brokerage")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "brokerage", err.Error())
	}
	if fb.STT, err = decimal.ParseOptional(col(row, idx, "stt")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "stt", err.Error())
	}
	if fb.ExchangeTxnFee, err = decimal.ParseOptional(col(row, idx, "exchange_txn_fee", "exchange_txn_charge")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "exchange_txn_fee", err.Error())
	}
	if fb.SEBICharge, err = decimal.ParseOptional(col(row, idx, "sebi_charge", "sebi_fee")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "sebi_charge", err.Error())
	}
	if fb.StampDuty, err = decimal.ParseOptional(col(row, idx, "stamp_duty")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "stamp_duty", err.Error())
	}
	if fb.GST, err = decimal.ParseOptional(col(row, idx, "gst")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "gst", err.Error())
	}
	if fb.IPFT, err = decimal.ParseOptional(col(row, idx, "ipft")); err != nil {
		return fb, domain.NewFieldError(domain.ErrInvalidInput, "ipft", err.Error())
	}
	return fb, nil
}

// ParseTradesCSV parses a synthetic or broker-normalized trades CSV while retaining raw SHA-256 hash.
func ParseTradesCSV(raw []byte, opts ParseOptions) ([]domain.TradeRecord, domain.SourceArtifact, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "empty trades CSV input")
	}
	if err := domain.ValidateExecutionMode(opts.mode()); err != nil {
		return nil, domain.SourceArtifact{}, err
	}
	if err := checkRedaction(raw, opts.StrictRedaction); err != nil {
		return nil, domain.SourceArtifact{}, err
	}

	sourceHash := domain.SHA256Hex(raw)
	now := opts.now()
	r := csv.NewReader(bytes.NewReader(raw))
	r.FieldsPerRecord = -1

	header, err := r.Read()
	if err != nil {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("failed to read CSV header: %v", err))
	}
	idx := indexHeaders(header)
	required := []string{"symbol", "side", "quantity", "price", "trade_date"}
	for _, req := range required {
		if _, ok := idx[req]; !ok {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, req, fmt.Sprintf("missing required CSV column %q", req))
		}
	}

	var records []domain.TradeRecord
	var latestDate string
	var brokerSeen string
	rowNum := 1
	for {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("CSV parse error on row %d: %v", rowNum+1, err))
		}
		rowNum++
		if len(row) == 0 || (len(row) == 1 && strings.TrimSpace(row[0]) == "") {
			continue
		}

		qty, err := strconv.ParseInt(col(row, idx, "quantity"), 10, 64)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "quantity", fmt.Sprintf("row %d invalid quantity: %v", rowNum, err))
		}
		price, err := decimal.Parse(col(row, idx, "price"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "price", fmt.Sprintf("row %d invalid price: %v", rowNum, err))
		}
		gross, err := price.MulInt(qty)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gross_amount", err.Error())
		}
		if rawGross := col(row, idx, "gross_amount"); rawGross != "" {
			parsedGross, err := decimal.Parse(rawGross)
			if err != nil {
				return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gross_amount", fmt.Sprintf("row %d invalid gross_amount: %v", rowNum, err))
			}
			gross = parsedGross
		}

		fees, err := parseFees(row, idx)
		if err != nil {
			return nil, domain.SourceArtifact{}, err
		}
		totalCharges, err := decimal.ParseOptional(col(row, idx, "total_charges"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "total_charges", err.Error())
		}
		if !totalCharges.Set {
			totalCharges = fees.KnownTotal()
		}

		broker := col(row, idx, "broker")
		if broker == "" {
			broker = opts.BrokerFallback
		}
		if brokerSeen == "" {
			brokerSeen = broker
		}
		tradeDate := col(row, idx, "trade_date")
		if tradeDate > latestDate {
			latestDate = tradeDate
		}
		unit := domain.InstrumentUnit(strings.ToUpper(col(row, idx, "instrument_unit")))
		if unit == "" {
			unit = domain.UnitShares
		}
		currency := strings.ToUpper(col(row, idx, "currency"))
		if currency == "" {
			currency = domain.CurrencyINR
		}
		tradeID := col(row, idx, "trade_id")
		if tradeID == "" {
			tradeID = domain.StableID("TRD", broker, col(row, idx, "exchange"), col(row, idx, "symbol"), tradeDate, strconv.Itoa(rowNum), sourceHash[:12])
		}
		sourceName := opts.SourceName
		if sourceName == "" {
			sourceName = opts.FileName
		}

		rec := domain.TradeRecord{
			SchemaVersion:   domain.SchemaVersion,
			TradeID:         tradeID,
			OrderID:         col(row, idx, "order_id"),
			ExchangeOrderID: col(row, idx, "exchange_order_id"),
			Broker:          strings.ToUpper(broker),
			AccountRef:      hashAccountRef(col(row, idx, "account_ref", "client_id")),
			Exchange:        domain.Exchange(strings.ToUpper(col(row, idx, "exchange"))),
			Segment:         domain.Segment(strings.ToUpper(col(row, idx, "segment"))),
			Symbol:          strings.ToUpper(col(row, idx, "symbol")),
			ISIN:            strings.ToUpper(col(row, idx, "isin")),
			Side:            domain.Side(strings.ToUpper(col(row, idx, "side"))),
			Quantity:        qty,
			InstrumentUnit:  unit,
			Currency:        currency,
			Price:           price,
			GrossAmount:     gross,
			Fees:            fees,
			TotalCharges:    totalCharges,
			TradeDate:       tradeDate,
			EffectiveDate:   tradeDate,
			TradeTimeUTC:    parseTimeUTC(col(row, idx, "trade_time_utc"), tradeDate, now),
			ObservationTime: parseTimeUTC(col(row, idx, "observation_time_utc", "trade_time_utc"), tradeDate, now),
			IngestionTime:   now,
			Source:          sourceName,
			SourceHash:      sourceHash,
			ExecutionMode:   opts.mode(),
		}
		if err := rec.Validate(); err != nil {
			return nil, domain.SourceArtifact{}, err
		}
		records = append(records, rec)
	}
	if len(records) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "trades CSV contained zero data rows")
	}

	artifact := domain.SourceArtifact{
		SchemaVersion:     domain.SchemaVersion,
		SourceID:          domain.StableID("SRC", string(domain.SourceBrokerTradesCSV), sourceHash),
		SourceType:        domain.SourceBrokerTradesCSV,
		Broker:            strings.ToUpper(brokerSeen),
		FileName:          opts.FileName,
		ContentSHA256:     sourceHash,
		RecordCount:       len(records),
		EffectiveDate:     latestDate,
		ObservationTime:   now,
		FirstIngestedTime: now,
		ExecutionMode:     opts.mode(),
	}
	return records, artifact, nil
}

// ParseContractNotesCSV parses structured contract-note CSV line items.
func ParseContractNotesCSV(raw []byte, opts ParseOptions) ([]domain.ContractNoteLine, domain.SourceArtifact, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "empty contract note CSV input")
	}
	if err := domain.ValidateExecutionMode(opts.mode()); err != nil {
		return nil, domain.SourceArtifact{}, err
	}
	if err := checkRedaction(raw, opts.StrictRedaction); err != nil {
		return nil, domain.SourceArtifact{}, err
	}

	sourceHash := domain.SHA256Hex(raw)
	now := opts.now()
	r := csv.NewReader(bytes.NewReader(raw))
	r.FieldsPerRecord = -1

	header, err := r.Read()
	if err != nil {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("failed to read CSV header: %v", err))
	}
	idx := indexHeaders(header)
	for _, req := range []string{"contract_note_no", "symbol", "side", "quantity", "price", "trade_date"} {
		if _, ok := idx[req]; !ok {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, req, fmt.Sprintf("missing required CSV column %q", req))
		}
	}

	var lines []domain.ContractNoteLine
	var latestDate string
	var brokerSeen string
	rowNum := 1
	for {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("CSV parse error on row %d: %v", rowNum+1, err))
		}
		rowNum++
		if len(row) == 0 || (len(row) == 1 && strings.TrimSpace(row[0]) == "") {
			continue
		}

		qty, err := strconv.ParseInt(col(row, idx, "quantity"), 10, 64)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "quantity", fmt.Sprintf("row %d invalid quantity: %v", rowNum, err))
		}
		price, err := decimal.Parse(col(row, idx, "price"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "price", fmt.Sprintf("row %d invalid price: %v", rowNum, err))
		}
		gross, err := price.MulInt(qty)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gross_amount", err.Error())
		}
		if rawGross := col(row, idx, "gross_amount"); rawGross != "" {
			if gross, err = decimal.Parse(rawGross); err != nil {
				return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gross_amount", err.Error())
			}
		}

		fees, err := parseFees(row, idx)
		if err != nil {
			return nil, domain.SourceArtifact{}, err
		}
		totalCharges, err := decimal.ParseOptional(col(row, idx, "total_charges"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "total_charges", err.Error())
		}
		if !totalCharges.Set {
			totalCharges = fees.KnownTotal()
		}
		netAmt, err := decimal.ParseOptional(col(row, idx, "net_amount"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "net_amount", err.Error())
		}
		side := domain.Side(strings.ToUpper(col(row, idx, "side")))
		if !netAmt.Set && totalCharges.Set {
			if side == domain.SideBuy {
				netAmt = decimal.Some(gross.Add(totalCharges.Value).Neg())
			} else {
				netAmt = decimal.Some(gross.Sub(totalCharges.Value))
			}
		}

		lineNo := rowNum - 1
		if rawLineNo := col(row, idx, "line_no"); rawLineNo != "" {
			if parsed, err := strconv.Atoi(rawLineNo); err == nil {
				lineNo = parsed
			}
		}
		broker := col(row, idx, "broker")
		if broker == "" {
			broker = opts.BrokerFallback
		}
		if brokerSeen == "" {
			brokerSeen = broker
		}
		tradeDate := col(row, idx, "trade_date")
		if tradeDate > latestDate {
			latestDate = tradeDate
		}
		cnNo := col(row, idx, "contract_note_no")
		lineID := col(row, idx, "line_id")
		if lineID == "" {
			lineID = domain.StableID("CNL", broker, cnNo, strconv.Itoa(lineNo), col(row, idx, "symbol"))
		}
		unit := domain.InstrumentUnit(strings.ToUpper(col(row, idx, "instrument_unit")))
		if unit == "" {
			unit = domain.UnitShares
		}
		currency := strings.ToUpper(col(row, idx, "currency"))
		if currency == "" {
			currency = domain.CurrencyINR
		}
		sourceName := opts.SourceName
		if sourceName == "" {
			sourceName = opts.FileName
		}

		ln := domain.ContractNoteLine{
			SchemaVersion:   domain.SchemaVersion,
			LineID:          lineID,
			ContractNoteNo:  cnNo,
			LineNo:          lineNo,
			ExchangeOrderID: col(row, idx, "exchange_order_id"),
			ExchangeTradeID: col(row, idx, "exchange_trade_id"),
			Broker:          strings.ToUpper(broker),
			AccountRef:      hashAccountRef(col(row, idx, "account_ref", "client_id")),
			Exchange:        domain.Exchange(strings.ToUpper(col(row, idx, "exchange"))),
			Segment:         domain.Segment(strings.ToUpper(col(row, idx, "segment"))),
			Symbol:          strings.ToUpper(col(row, idx, "symbol")),
			ISIN:            strings.ToUpper(col(row, idx, "isin")),
			Side:            side,
			Quantity:        qty,
			InstrumentUnit:  unit,
			Currency:        currency,
			Price:           price,
			GrossAmount:     gross,
			Fees:            fees,
			TotalCharges:    totalCharges,
			NetAmount:       netAmt,
			TradeDate:       tradeDate,
			SettlementNo:    col(row, idx, "settlement_no"),
			SettlementDate:  col(row, idx, "settlement_date"),
			EffectiveDate:   tradeDate,
			ObservationTime: parseTimeUTC(col(row, idx, "observation_time_utc"), tradeDate, now),
			IngestionTime:   now,
			Source:          sourceName,
			SourceHash:      sourceHash,
			ExecutionMode:   opts.mode(),
		}
		if err := ln.Validate(); err != nil {
			return nil, domain.SourceArtifact{}, err
		}
		lines = append(lines, ln)
	}
	if len(lines) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "contract note CSV contained zero rows")
	}

	artifact := domain.SourceArtifact{
		SchemaVersion:     domain.SchemaVersion,
		SourceID:          domain.StableID("SRC", string(domain.SourceContractNoteCSV), sourceHash),
		SourceType:        domain.SourceContractNoteCSV,
		Broker:            strings.ToUpper(brokerSeen),
		FileName:          opts.FileName,
		ContentSHA256:     sourceHash,
		RecordCount:       len(lines),
		EffectiveDate:     latestDate,
		ObservationTime:   now,
		FirstIngestedTime: now,
		ExecutionMode:     opts.mode(),
	}
	return lines, artifact, nil
}

// ParseCashLedgerCSV parses normalized broker cash/funds ledger entries from CSV.
func ParseCashLedgerCSV(raw []byte, opts ParseOptions) ([]domain.CashLedgerEntry, domain.SourceArtifact, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "empty cash ledger CSV input")
	}
	if err := domain.ValidateExecutionMode(opts.mode()); err != nil {
		return nil, domain.SourceArtifact{}, err
	}
	if err := checkRedaction(raw, opts.StrictRedaction); err != nil {
		return nil, domain.SourceArtifact{}, err
	}

	sourceHash := domain.SHA256Hex(raw)
	now := opts.now()
	r := csv.NewReader(bytes.NewReader(raw))
	r.FieldsPerRecord = -1

	header, err := r.Read()
	if err != nil {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("failed to read CSV header: %v", err))
	}
	idx := indexHeaders(header)
	for _, req := range []string{"posting_date", "value_date", "category"} {
		if _, ok := idx[req]; !ok {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, req, fmt.Sprintf("missing required CSV column %q", req))
		}
	}

	var entries []domain.CashLedgerEntry
	var latestDate string
	var brokerSeen string
	rowNum := 1
	for {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("CSV parse error on row %d: %v", rowNum+1, err))
		}
		rowNum++
		if len(row) == 0 || (len(row) == 1 && strings.TrimSpace(row[0]) == "") {
			continue
		}

		debit, err := decimal.ParseOptional(col(row, idx, "debit"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "debit", err.Error())
		}
		credit, err := decimal.ParseOptional(col(row, idx, "credit"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "credit", err.Error())
		}
		runningBal, err := decimal.ParseOptional(col(row, idx, "running_balance"))
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "running_balance", err.Error())
		}

		signed := decimal.Zero()
		if credit.Set {
			signed = signed.Add(credit.Value)
		}
		if debit.Set {
			signed = signed.Sub(debit.Value)
		}

		broker := col(row, idx, "broker")
		if broker == "" {
			broker = opts.BrokerFallback
		}
		if brokerSeen == "" {
			brokerSeen = broker
		}
		postingDate := col(row, idx, "posting_date")
		valueDate := col(row, idx, "value_date")
		if valueDate > latestDate {
			latestDate = valueDate
		}
		entryID := col(row, idx, "entry_id")
		if entryID == "" {
			entryID = domain.StableID("CSH", broker, postingDate, valueDate, col(row, idx, "reference_id"), strconv.Itoa(rowNum))
		}
		currency := strings.ToUpper(col(row, idx, "currency"))
		if currency == "" {
			currency = domain.CurrencyINR
		}
		sourceName := opts.SourceName
		if sourceName == "" {
			sourceName = opts.FileName
		}

		entry := domain.CashLedgerEntry{
			SchemaVersion:   domain.SchemaVersion,
			EntryID:         entryID,
			Broker:          strings.ToUpper(broker),
			AccountRef:      hashAccountRef(col(row, idx, "account_ref", "client_id")),
			PostingDate:     postingDate,
			ValueDate:       valueDate,
			EffectiveDate:   valueDate,
			Category:        domain.LedgerCategory(strings.ToUpper(col(row, idx, "category"))),
			Currency:        currency,
			Debit:           debit,
			Credit:          credit,
			SignedAmount:    signed,
			RunningBalance:  runningBal,
			ReferenceID:     col(row, idx, "reference_id"),
			Description:     col(row, idx, "description"),
			ObservationTime: parseTimeUTC(col(row, idx, "observation_time_utc"), postingDate, now),
			IngestionTime:   now,
			Source:          sourceName,
			SourceHash:      sourceHash,
			ExecutionMode:   opts.mode(),
		}
		if err := entry.Validate(); err != nil {
			return nil, domain.SourceArtifact{}, err
		}
		entries = append(entries, entry)
	}
	if len(entries) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "cash ledger CSV contained zero rows")
	}

	artifact := domain.SourceArtifact{
		SchemaVersion:     domain.SchemaVersion,
		SourceID:          domain.StableID("SRC", string(domain.SourceCashLedgerCSV), sourceHash),
		SourceType:        domain.SourceCashLedgerCSV,
		Broker:            strings.ToUpper(brokerSeen),
		FileName:          opts.FileName,
		ContentSHA256:     sourceHash,
		RecordCount:       len(entries),
		EffectiveDate:     latestDate,
		ObservationTime:   now,
		FirstIngestedTime: now,
		ExecutionMode:     opts.mode(),
	}
	return entries, artifact, nil
}

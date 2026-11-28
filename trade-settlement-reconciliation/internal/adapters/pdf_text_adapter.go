package adapters

import (
	"bufio"
	"bytes"
	"fmt"
	"strconv"
	"strings"

	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
)

// ParseContractNotePDFText parses structured text extracted from Indian broker PDF contract notes.
// Expected format (e.g. output from pdftotext / PDF extraction pipeline):
//
//	CONTRACT_NOTE_NO: CN-2026-1123-001
//	BROKER: ZERODHA
//	ACCOUNT_REF: SYNTH_ACCT_01
//	TRADE_DATE: 2026-11-23
//	SETTLEMENT_NO: 2026221
//	SETTLEMENT_DATE: 2026-11-25
//	--- LINES ---
//	LINE | EXCHANGE | SEGMENT | SYMBOL | ISIN | SIDE | QTY | PRICE | EXCHANGE_ORDER_ID | BROKERAGE | STT | EXCH_TXN | SEBI | STAMP | GST | TOTAL_CHARGES
//	1 | NSE | EQ | RELIANCE | INE002A01018 | BUY | 50 | 2850.00 | EXORD-1001 | 20.00 | 142.50 | 4.63 | 0.14 | 21.38 | 4.46 | 193.11
//	--- END ---
func ParseContractNotePDFText(raw []byte, opts ParseOptions) ([]domain.ContractNoteLine, domain.SourceArtifact, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "empty PDF-text contract note")
	}
	if err := domain.ValidateExecutionMode(opts.mode()); err != nil {
		return nil, domain.SourceArtifact{}, err
	}
	if err := checkRedaction(raw, opts.StrictRedaction); err != nil {
		return nil, domain.SourceArtifact{}, err
	}

	sourceHash := domain.SHA256Hex(raw)
	now := opts.now()
	meta := make(map[string]string)
	inLines := false
	headerSkipped := false

	var lines []domain.ContractNoteLine
	scanner := bufio.NewScanner(bytes.NewReader(raw))
	lineIdx := 0
	for scanner.Scan() {
		lineIdx++
		text := strings.TrimSpace(scanner.Text())
		if text == "" || strings.HasPrefix(text, "#") {
			continue
		}
		if text == "--- LINES ---" {
			inLines = true
			continue
		}
		if text == "--- END ---" {
			break
		}
		if !inLines {
			parts := strings.SplitN(text, ":", 2)
			if len(parts) == 2 {
				meta[strings.ToUpper(strings.TrimSpace(parts[0]))] = strings.TrimSpace(parts[1])
			}
			continue
		}
		if !headerSkipped && strings.HasPrefix(strings.ToUpper(text), "LINE") {
			headerSkipped = true
			continue
		}

		cols := strings.Split(text, "|")
		if len(cols) < 16 {
			return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("PDF-text line %d expected 16 pipe-delimited fields, got %d", lineIdx, len(cols)))
		}
		for i := range cols {
			cols[i] = strings.TrimSpace(cols[i])
		}

		lineNo, err := strconv.Atoi(cols[0])
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "line_no", fmt.Sprintf("line %d invalid line_no: %v", lineIdx, err))
		}
		qty, err := strconv.ParseInt(cols[6], 10, 64)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "quantity", fmt.Sprintf("line %d invalid quantity: %v", lineIdx, err))
		}
		price, err := decimal.Parse(cols[7])
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "price", fmt.Sprintf("line %d invalid price: %v", lineIdx, err))
		}
		gross, err := price.MulInt(qty)
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gross_amount", err.Error())
		}

		var fb domain.FeeBreakdown
		if fb.Brokerage, err = decimal.ParseOptional(cols[9]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "brokerage", err.Error())
		}
		if fb.STT, err = decimal.ParseOptional(cols[10]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "stt", err.Error())
		}
		if fb.ExchangeTxnFee, err = decimal.ParseOptional(cols[11]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "exchange_txn_fee", err.Error())
		}
		if fb.SEBICharge, err = decimal.ParseOptional(cols[12]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "sebi_charge", err.Error())
		}
		if fb.StampDuty, err = decimal.ParseOptional(cols[13]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "stamp_duty", err.Error())
		}
		if fb.GST, err = decimal.ParseOptional(cols[14]); err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "gst", err.Error())
		}
		totalCharges, err := decimal.ParseOptional(cols[15])
		if err != nil {
			return nil, domain.SourceArtifact{}, domain.NewFieldError(domain.ErrInvalidInput, "total_charges", err.Error())
		}
		if !totalCharges.Set {
			totalCharges = fb.KnownTotal()
		}

		cnNo := meta["CONTRACT_NOTE_NO"]
		broker := meta["BROKER"]
		if broker == "" {
			broker = opts.BrokerFallback
		}
		tradeDate := meta["TRADE_DATE"]
		side := domain.Side(strings.ToUpper(cols[5]))
		var netAmt decimal.OptionalDecimal
		if totalCharges.Set {
			if side == domain.SideBuy {
				netAmt = decimal.Some(gross.Add(totalCharges.Value).Neg())
			} else {
				netAmt = decimal.Some(gross.Sub(totalCharges.Value))
			}
		}

		sourceName := opts.SourceName
		if sourceName == "" {
			sourceName = opts.FileName
		}
		ln := domain.ContractNoteLine{
			SchemaVersion:   domain.SchemaVersion,
			LineID:          domain.StableID("CNPDF", broker, cnNo, strconv.Itoa(lineNo), cols[3]),
			ContractNoteNo:  cnNo,
			LineNo:          lineNo,
			ExchangeOrderID: cols[8],
			Broker:          strings.ToUpper(broker),
			AccountRef:      hashAccountRef(meta["ACCOUNT_REF"]),
			Exchange:        domain.Exchange(strings.ToUpper(cols[1])),
			Segment:         domain.Segment(strings.ToUpper(cols[2])),
			Symbol:          strings.ToUpper(cols[3]),
			ISIN:            strings.ToUpper(cols[4]),
			Side:            side,
			Quantity:        qty,
			InstrumentUnit:  domain.UnitShares,
			Currency:        domain.CurrencyINR,
			Price:           price,
			GrossAmount:     gross,
			Fees:            fb,
			TotalCharges:    totalCharges,
			NetAmount:       netAmt,
			TradeDate:       tradeDate,
			SettlementNo:    meta["SETTLEMENT_NO"],
			SettlementDate:  meta["SETTLEMENT_DATE"],
			EffectiveDate:   tradeDate,
			ObservationTime: parseTimeUTC("", tradeDate, now),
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
	if err := scanner.Err(); err != nil {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, err.Error())
	}
	if len(lines) == 0 {
		return nil, domain.SourceArtifact{}, domain.NewError(domain.ErrInvalidInput, "PDF-text contract note contained zero trade lines")
	}

	artifact := domain.SourceArtifact{
		SchemaVersion:     domain.SchemaVersion,
		SourceID:          domain.StableID("SRC", string(domain.SourceContractNotePDFText), sourceHash),
		SourceType:        domain.SourceContractNotePDFText,
		Broker:            strings.ToUpper(meta["BROKER"]),
		FileName:          opts.FileName,
		ContentSHA256:     sourceHash,
		RecordCount:       len(lines),
		EffectiveDate:     meta["TRADE_DATE"],
		ObservationTime:   now,
		FirstIngestedTime: now,
		ExecutionMode:     opts.mode(),
	}
	return lines, artifact, nil
}

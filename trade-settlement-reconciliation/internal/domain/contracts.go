package domain

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"regexp"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/decimal"
)

// SchemaVersion is the explicit contract schema version enforced at ingestion and API boundaries.
const SchemaVersion = "v1.0.0"

// CurrencyINR is the primary modelled currency.
const CurrencyINR = "INR"

// ExecutionMode defines the operating mode per the shared engineering contract.
type ExecutionMode string

const (
	ModeFixture      ExecutionMode = "fixture"
	ModePaper        ExecutionMode = "paper"
	ModeSandbox      ExecutionMode = "sandbox"
	ModeLiveReadOnly ExecutionMode = "live_read_only"
)

// ValidateExecutionMode verifies that the mode is supported (no live execution mode allowed).
func ValidateExecutionMode(m ExecutionMode) error {
	switch m {
	case ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly:
		return nil
	default:
		return NewFieldError(ErrPermissionDenied, "execution_mode", fmt.Sprintf("unsupported or disallowed execution mode %q (live execution is prohibited)", m))
	}
}

// Exchange represents supported Indian stock exchanges.
type Exchange string

const (
	ExchangeNSE Exchange = "NSE"
	ExchangeBSE Exchange = "BSE"
)

// Segment represents market segments covered by settlement rules.
type Segment string

const (
	SegmentEQ   Segment = "EQ"   // Cash equity normal rolling (T+1)
	SegmentEQT0 Segment = "EQT0" // Optional T+0 cash equity cycle
	SegmentT2T  Segment = "T2T"  // Trade-to-Trade gross delivery (T+1, no netting)
	SegmentFO   Segment = "FO"   // Equity Derivatives (F&O, T+1 cash)
)

// Side represents BUY or SELL.
type Side string

const (
	SideBuy  Side = "BUY"
	SideSell Side = "SELL"
)

// InstrumentUnit preserves instrument quantity units explicitly.
type InstrumentUnit string

const (
	UnitShares InstrumentUnit = "SHARES"
	UnitLots   InstrumentUnit = "LOTS"
	UnitUnits  InstrumentUnit = "UNITS"
)

var (
	dateRe = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)
	isinRe = regexp.MustCompile(`^IN[A-Z0-9]{10}$`)
)

// SHA256Hex returns the lowercase hex SHA-256 digest of data.
func SHA256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// StableID derives a deterministic prefixed ID from canonical components.
func StableID(prefix string, parts ...string) string {
	h := sha256.New()
	for i, p := range parts {
		if i > 0 {
			h.Write([]byte("|"))
		}
		h.Write([]byte(strings.TrimSpace(p)))
	}
	return fmt.Sprintf("%s_%s", prefix, hex.EncodeToString(h.Sum(nil))[:16])
}

// ValidateISODate verifies YYYY-MM-DD calendar date format.
func ValidateISODate(field, s string) error {
	if !dateRe.MatchString(s) {
		return NewFieldError(ErrInvalidInput, field, fmt.Sprintf("invalid ISO date %q (expected YYYY-MM-DD)", s))
	}
	if _, err := time.Parse("2006-01-02", s); err != nil {
		return NewFieldError(ErrInvalidInput, field, fmt.Sprintf("invalid calendar date %q", s))
	}
	return nil
}

// FeeBreakdown holds itemized Indian statutory & brokerage charges as OptionalDecimal
// so missing/unreported fees are preserved as unknown rather than coerced to zero.
type FeeBreakdown struct {
	Brokerage      decimal.OptionalDecimal `json:"brokerage"`
	STT            decimal.OptionalDecimal `json:"stt"`
	ExchangeTxnFee decimal.OptionalDecimal `json:"exchange_txn_fee"`
	SEBICharge     decimal.OptionalDecimal `json:"sebi_charge"`
	StampDuty      decimal.OptionalDecimal `json:"stamp_duty"`
	GST            decimal.OptionalDecimal `json:"gst"`
	IPFT           decimal.OptionalDecimal `json:"ipft"`
}

// KnownTotal sums all known (Set) fee components and reports whether any fee component was present.
func (f FeeBreakdown) KnownTotal() decimal.OptionalDecimal {
	items := []decimal.OptionalDecimal{
		f.Brokerage, f.STT, f.ExchangeTxnFee, f.SEBICharge, f.StampDuty, f.GST, f.IPFT,
	}
	sum := decimal.Zero()
	anySet := false
	for _, it := range items {
		if it.Set {
			sum = sum.Add(it.Value)
			anySet = true
		}
	}
	if !anySet {
		return decimal.None()
	}
	return decimal.Some(sum)
}

// SourceType identifies the statement / adapter source category.
type SourceType string

const (
	SourceBrokerTradesCSV      SourceType = "BROKER_TRADES_CSV"
	SourceContractNoteCSV      SourceType = "CONTRACT_NOTE_CSV"
	SourceContractNotePDFText  SourceType = "CONTRACT_NOTE_PDF_TEXT"
	SourceCashLedgerCSV        SourceType = "CASH_LEDGER_CSV"
	SourceRedactedStatementCSV SourceType = "REDACTED_STATEMENT_CSV"
)

// SourceArtifact tracks every ingested statement file and its SHA-256 hash for idempotency.
type SourceArtifact struct {
	SchemaVersion     string        `json:"schema_version"`
	SourceID          string        `json:"source_id"`
	SourceType        SourceType    `json:"source_type"`
	Broker            string        `json:"broker"`
	FileName          string        `json:"file_name"`
	ContentSHA256     string        `json:"content_sha256"`
	RecordCount       int           `json:"record_count"`
	EffectiveDate     string        `json:"effective_date"`
	ObservationTime   time.Time     `json:"observation_time_utc"`
	FirstIngestedTime time.Time     `json:"first_ingested_time_utc"`
	ExecutionMode     ExecutionMode `json:"execution_mode"`
}

// TradeRecord represents a normalized own-broker or OMS execution fill.
type TradeRecord struct {
	SchemaVersion   string                  `json:"schema_version"`
	TradeID         string                  `json:"trade_id"`
	OrderID         string                  `json:"order_id"`
	ExchangeOrderID string                  `json:"exchange_order_id,omitempty"`
	Broker          string                  `json:"broker"`
	AccountRef      string                  `json:"account_ref"`
	Exchange        Exchange                `json:"exchange"`
	Segment         Segment                 `json:"segment"`
	Symbol          string                  `json:"symbol"`
	ISIN            string                  `json:"isin,omitempty"`
	Side            Side                    `json:"side"`
	Quantity        int64                   `json:"quantity"`
	InstrumentUnit  InstrumentUnit          `json:"instrument_unit"`
	Currency        string                  `json:"currency"`
	Price           decimal.Decimal         `json:"price"`
	GrossAmount     decimal.Decimal         `json:"gross_amount"`
	Fees            FeeBreakdown            `json:"fees"`
	TotalCharges    decimal.OptionalDecimal `json:"total_charges"`
	TradeDate       string                  `json:"trade_date"` // YYYY-MM-DD in Asia/Kolkata
	EffectiveDate   string                  `json:"effective_date"`
	TradeTimeUTC    time.Time               `json:"trade_time_utc"`
	ObservationTime time.Time               `json:"observation_time_utc"`
	IngestionTime   time.Time               `json:"ingestion_time_utc"`
	Source          string                  `json:"source"`
	SourceHash      string                  `json:"source_hash"`
	ExecutionMode   ExecutionMode           `json:"execution_mode"`
}

// Validate enforces TradeRecord contract invariants at ingestion boundaries.
func (t TradeRecord) Validate() error {
	if t.SchemaVersion != SchemaVersion {
		return NewFieldError(ErrInvalidInput, "schema_version", fmt.Sprintf("expected %s, got %q", SchemaVersion, t.SchemaVersion))
	}
	if err := ValidateExecutionMode(t.ExecutionMode); err != nil {
		return err
	}
	if strings.TrimSpace(t.TradeID) == "" {
		return NewFieldError(ErrInvalidInput, "trade_id", "trade_id is required")
	}
	if strings.TrimSpace(t.Broker) == "" {
		return NewFieldError(ErrInvalidInput, "broker", "broker is required")
	}
	if t.Exchange != ExchangeNSE && t.Exchange != ExchangeBSE {
		return NewFieldError(ErrInvalidInput, "exchange", fmt.Sprintf("unsupported exchange %q", t.Exchange))
	}
	if t.Segment != SegmentEQ && t.Segment != SegmentEQT0 && t.Segment != SegmentT2T && t.Segment != SegmentFO {
		return NewFieldError(ErrUnsupportedCapability, "segment", fmt.Sprintf("unsupported segment %q", t.Segment))
	}
	if strings.TrimSpace(t.Symbol) == "" {
		return NewFieldError(ErrInvalidInput, "symbol", "symbol is required")
	}
	if t.ISIN != "" && !isinRe.MatchString(t.ISIN) {
		return NewFieldError(ErrInvalidInput, "isin", fmt.Sprintf("invalid Indian ISIN %q", t.ISIN))
	}
	if t.Side != SideBuy && t.Side != SideSell {
		return NewFieldError(ErrInvalidInput, "side", fmt.Sprintf("invalid side %q", t.Side))
	}
	if t.Quantity <= 0 {
		return NewFieldError(ErrInvalidInput, "quantity", "quantity must be strictly positive")
	}
	if t.Price.Sign() <= 0 {
		return NewFieldError(ErrInvalidInput, "price", "price must be strictly positive")
	}
	if t.Currency != CurrencyINR {
		return NewFieldError(ErrUnsupportedCapability, "currency", fmt.Sprintf("unsupported currency %q (only INR supported)", t.Currency))
	}
	if t.InstrumentUnit == "" {
		return NewFieldError(ErrInvalidInput, "instrument_unit", "instrument_unit must be preserved")
	}
	if err := ValidateISODate("trade_date", t.TradeDate); err != nil {
		return err
	}
	if strings.TrimSpace(t.SourceHash) == "" {
		return NewFieldError(ErrInvalidInput, "source_hash", "source_hash is required")
	}
	return nil
}

// ContractNoteLine represents an exchange/broker contract note line item from CSV or PDF text.
type ContractNoteLine struct {
	SchemaVersion   string                  `json:"schema_version"`
	LineID          string                  `json:"line_id"`
	ContractNoteNo  string                  `json:"contract_note_no"`
	LineNo          int                     `json:"line_no"`
	ExchangeOrderID string                  `json:"exchange_order_id,omitempty"`
	ExchangeTradeID string                  `json:"exchange_trade_id,omitempty"`
	Broker          string                  `json:"broker"`
	AccountRef      string                  `json:"account_ref"`
	Exchange        Exchange                `json:"exchange"`
	Segment         Segment                 `json:"segment"`
	Symbol          string                  `json:"symbol"`
	ISIN            string                  `json:"isin,omitempty"`
	Side            Side                    `json:"side"`
	Quantity        int64                   `json:"quantity"`
	InstrumentUnit  InstrumentUnit          `json:"instrument_unit"`
	Currency        string                  `json:"currency"`
	Price           decimal.Decimal         `json:"price"`
	GrossAmount     decimal.Decimal         `json:"gross_amount"`
	Fees            FeeBreakdown            `json:"fees"`
	TotalCharges    decimal.OptionalDecimal `json:"total_charges"`
	NetAmount       decimal.OptionalDecimal `json:"net_amount"`
	TradeDate       string                  `json:"trade_date"`
	SettlementNo    string                  `json:"settlement_no,omitempty"`
	SettlementDate  string                  `json:"settlement_date,omitempty"` // Stated on note if present
	EffectiveDate   string                  `json:"effective_date"`
	ObservationTime time.Time               `json:"observation_time_utc"`
	IngestionTime   time.Time               `json:"ingestion_time_utc"`
	Source          string                  `json:"source"`
	SourceHash      string                  `json:"source_hash"`
	ExecutionMode   ExecutionMode           `json:"execution_mode"`
}

// Validate enforces ContractNoteLine invariants.
func (c ContractNoteLine) Validate() error {
	if c.SchemaVersion != SchemaVersion {
		return NewFieldError(ErrInvalidInput, "schema_version", fmt.Sprintf("expected %s, got %q", SchemaVersion, c.SchemaVersion))
	}
	if err := ValidateExecutionMode(c.ExecutionMode); err != nil {
		return err
	}
	if strings.TrimSpace(c.LineID) == "" || strings.TrimSpace(c.ContractNoteNo) == "" {
		return NewFieldError(ErrInvalidInput, "contract_note_no", "line_id and contract_note_no are required")
	}
	if c.LineNo <= 0 {
		return NewFieldError(ErrInvalidInput, "line_no", "line_no must be >= 1")
	}
	if c.Exchange != ExchangeNSE && c.Exchange != ExchangeBSE {
		return NewFieldError(ErrInvalidInput, "exchange", fmt.Sprintf("unsupported exchange %q", c.Exchange))
	}
	if c.Segment != SegmentEQ && c.Segment != SegmentEQT0 && c.Segment != SegmentT2T && c.Segment != SegmentFO {
		return NewFieldError(ErrUnsupportedCapability, "segment", fmt.Sprintf("unsupported segment %q", c.Segment))
	}
	if c.Side != SideBuy && c.Side != SideSell {
		return NewFieldError(ErrInvalidInput, "side", fmt.Sprintf("invalid side %q", c.Side))
	}
	if c.Quantity <= 0 || c.Price.Sign() <= 0 {
		return NewFieldError(ErrInvalidInput, "quantity", "quantity and price must be strictly positive")
	}
	if c.Currency != CurrencyINR {
		return NewFieldError(ErrUnsupportedCapability, "currency", fmt.Sprintf("unsupported currency %q", c.Currency))
	}
	if err := ValidateISODate("trade_date", c.TradeDate); err != nil {
		return err
	}
	if c.SettlementDate != "" {
		if err := ValidateISODate("settlement_date", c.SettlementDate); err != nil {
			return err
		}
	}
	if strings.TrimSpace(c.SourceHash) == "" {
		return NewFieldError(ErrInvalidInput, "source_hash", "source_hash is required")
	}
	return nil
}

// LedgerCategory classifies cash ledger postings.
type LedgerCategory string

const (
	LedgerTradeDebit     LedgerCategory = "TRADE_DEBIT"
	LedgerTradeCredit    LedgerCategory = "TRADE_CREDIT"
	LedgerCharges        LedgerCategory = "CHARGES"
	LedgerPayIn          LedgerCategory = "PAYIN"
	LedgerPayOut         LedgerCategory = "PAYOUT"
	LedgerDPCharges      LedgerCategory = "DP_CHARGES"
	LedgerTaxAdjustment  LedgerCategory = "TAX_ADJUSTMENT"
	LedgerOpeningBalance LedgerCategory = "OPENING_BALANCE"
)

// CashLedgerEntry represents a normalized broker funds/cash ledger posting.
type CashLedgerEntry struct {
	SchemaVersion   string                  `json:"schema_version"`
	EntryID         string                  `json:"entry_id"`
	Broker          string                  `json:"broker"`
	AccountRef      string                  `json:"account_ref"`
	PostingDate     string                  `json:"posting_date"` // YYYY-MM-DD IST
	ValueDate       string                  `json:"value_date"`   // YYYY-MM-DD IST (settlement value date)
	EffectiveDate   string                  `json:"effective_date"`
	Category        LedgerCategory          `json:"category"`
	Currency        string                  `json:"currency"`
	Debit           decimal.OptionalDecimal `json:"debit"`
	Credit          decimal.OptionalDecimal `json:"credit"`
	SignedAmount    decimal.Decimal         `json:"signed_amount"` // Credit - Debit
	RunningBalance  decimal.OptionalDecimal `json:"running_balance"`
	ReferenceID     string                  `json:"reference_id,omitempty"` // Contract note or voucher ref
	Description     string                  `json:"description"`
	ObservationTime time.Time               `json:"observation_time_utc"`
	IngestionTime   time.Time               `json:"ingestion_time_utc"`
	Source          string                  `json:"source"`
	SourceHash      string                  `json:"source_hash"`
	ExecutionMode   ExecutionMode           `json:"execution_mode"`
}

// Validate enforces CashLedgerEntry invariants.
func (e CashLedgerEntry) Validate() error {
	if e.SchemaVersion != SchemaVersion {
		return NewFieldError(ErrInvalidInput, "schema_version", fmt.Sprintf("expected %s, got %q", SchemaVersion, e.SchemaVersion))
	}
	if err := ValidateExecutionMode(e.ExecutionMode); err != nil {
		return err
	}
	if strings.TrimSpace(e.EntryID) == "" || strings.TrimSpace(e.Broker) == "" {
		return NewFieldError(ErrInvalidInput, "entry_id", "entry_id and broker are required")
	}
	if e.Currency != CurrencyINR {
		return NewFieldError(ErrUnsupportedCapability, "currency", fmt.Sprintf("unsupported currency %q", e.Currency))
	}
	if err := ValidateISODate("posting_date", e.PostingDate); err != nil {
		return err
	}
	if err := ValidateISODate("value_date", e.ValueDate); err != nil {
		return err
	}
	if !e.Debit.Set && !e.Credit.Set {
		return NewFieldError(ErrInvalidInput, "debit_credit", "at least one of debit or credit must be specified")
	}
	if e.Debit.Set && e.Debit.Value.Sign() < 0 {
		return NewFieldError(ErrInvalidInput, "debit", "debit cannot be negative")
	}
	if e.Credit.Set && e.Credit.Value.Sign() < 0 {
		return NewFieldError(ErrInvalidInput, "credit", "credit cannot be negative")
	}
	if strings.TrimSpace(e.SourceHash) == "" {
		return NewFieldError(ErrInvalidInput, "source_hash", "source_hash is required")
	}
	return nil
}

// ObligationStatus represents settlement completion state as of an evaluation date.
type ObligationStatus string

const (
	ObligationPending          ObligationStatus = "PENDING"
	ObligationSettled          ObligationStatus = "SETTLED"
	ObligationPartiallySettled ObligationStatus = "PARTIALLY_SETTLED"
	ObligationOverdue          ObligationStatus = "OVERDUE"
)

// HolidayShift records why a settlement due date moved because of a holiday or weekend.
type HolidayShift struct {
	SkippedDate string `json:"skipped_date"`
	Reason      string `json:"reason"`
}

// SettlementObligation models a segment-specific cash and securities obligation with calendar provenance.
type SettlementObligation struct {
	SchemaVersion         string           `json:"schema_version"`
	ObligationID          string           `json:"obligation_id"`
	Broker                string           `json:"broker"`
	Exchange              Exchange         `json:"exchange"`
	Segment               Segment          `json:"segment"`
	SettlementCycle       string           `json:"settlement_cycle"` // e.g. T+1, T+0, T+1_GROSS
	CalendarVersion       string           `json:"calendar_version"`
	TradeDate             string           `json:"trade_date"`
	NominalDueDate        string           `json:"nominal_due_date"`
	DueDate               string           `json:"due_date"`
	HolidayShifts         []HolidayShift   `json:"holiday_shifts,omitempty"`
	Symbol                string           `json:"symbol"`
	ISIN                  string           `json:"isin,omitempty"`
	InstrumentUnit        InstrumentUnit   `json:"instrument_unit"`
	NetQuantity           int64            `json:"net_quantity"` // + receive securities (buy), - deliver (sell)
	GrossBuyQuantity      int64            `json:"gross_buy_quantity"`
	GrossSellQuantity     int64            `json:"gross_sell_quantity"`
	Currency              string           `json:"currency"`
	FundsObligation       decimal.Decimal  `json:"funds_obligation"` // Negative = pay-in required, Positive = pay-out due
	SettledAmount         decimal.Decimal  `json:"settled_amount"`
	PendingAmount         decimal.Decimal  `json:"pending_amount"`
	Status                ObligationStatus `json:"status"`
	AsOfDate              string           `json:"as_of_date"`
	ContractNoteNos       []string         `json:"contract_note_nos,omitempty"`
	LinkedTradeIDs        []string         `json:"linked_trade_ids,omitempty"`
	LinkedContractLineIDs []string         `json:"linked_contract_line_ids,omitempty"`
	LinkedCashEntryIDs    []string         `json:"linked_cash_entry_ids,omitempty"`
}

// BreakCategory classifies explicit reconciliation exceptions.
type BreakCategory string

const (
	BreakUnmatchedTrade        BreakCategory = "UNMATCHED_TRADE"
	BreakUnmatchedContractNote BreakCategory = "UNMATCHED_CONTRACT_NOTE"
	BreakPartialMatch          BreakCategory = "PARTIAL_MATCH"
	BreakPriceMismatch         BreakCategory = "PRICE_MISMATCH"
	BreakFeeRoundingDiff       BreakCategory = "FEE_ROUNDING_DIFF"
	BreakFeeMismatch           BreakCategory = "FEE_MISMATCH"
	BreakCashLedgerMismatch    BreakCategory = "CASH_LEDGER_MISMATCH"
	BreakSettlementDateDiff    BreakCategory = "SETTLEMENT_DATE_DIFF"
	BreakStaleSource           BreakCategory = "STALE_SOURCE"
)

// BreakSeverity indicates operational priority of an exception.
type BreakSeverity string

const (
	SeverityInfo     BreakSeverity = "INFO"
	SeverityLow      BreakSeverity = "LOW"
	SeverityMedium   BreakSeverity = "MEDIUM"
	SeverityHigh     BreakSeverity = "HIGH"
	SeverityCritical BreakSeverity = "CRITICAL"
)

// BreakStatus tracks the review lifecycle of a ReconciliationBreak.
type BreakStatus string

const (
	BreakOpen               BreakStatus = "OPEN"
	BreakUnderReview        BreakStatus = "UNDER_REVIEW"
	BreakExplained          BreakStatus = "EXPLAINED"
	BreakEscalated          BreakStatus = "ESCALATED"
	BreakClosedWithEvidence BreakStatus = "CLOSED_WITH_EVIDENCE"
)

// ReviewAction enumerates valid append-only review actions.
type ReviewAction string

const (
	ActionStartReview      ReviewAction = "START_REVIEW"
	ActionComment          ReviewAction = "COMMENT"
	ActionAttachEvidence   ReviewAction = "ATTACH_EVIDENCE"
	ActionClassifyRounding ReviewAction = "CLASSIFY_ROUNDING"
	ActionExplain          ReviewAction = "EXPLAIN"
	ActionEscalate         ReviewAction = "ESCALATE"
	ActionClose            ReviewAction = "CLOSE"
)

// ReviewEvidence is an immutable, hash-chained audit record attached to a ReconciliationBreak.
type ReviewEvidence struct {
	SchemaVersion        string       `json:"schema_version"`
	EvidenceID           string       `json:"evidence_id"`
	BreakID              string       `json:"break_id"`
	SequenceNo           int          `json:"sequence_no"`
	Reviewer             string       `json:"reviewer"`
	Action               ReviewAction `json:"action"`
	Note                 string       `json:"note"`
	DocumentHash         string       `json:"document_hash,omitempty"`
	PreviousEvidenceHash string       `json:"previous_evidence_hash"`
	EntryHash            string       `json:"entry_hash"`
	RecordedAtUTC        time.Time    `json:"recorded_at_utc"`
}

// ComputeEntryHash computes the tamper-evident SHA-256 hash for a ReviewEvidence entry.
func (ev ReviewEvidence) ComputeEntryHash() string {
	payload := strings.Join([]string{
		ev.SchemaVersion,
		ev.EvidenceID,
		ev.BreakID,
		fmt.Sprintf("%d", ev.SequenceNo),
		ev.Reviewer,
		string(ev.Action),
		ev.Note,
		ev.DocumentHash,
		ev.PreviousEvidenceHash,
		ev.RecordedAtUTC.UTC().Format(time.RFC3339Nano),
	}, "|")
	return SHA256Hex([]byte(payload))
}

// ReconciliationBreak captures an explicit, auditable reconciliation exception.
// The engine never emits automatic balancing trades or mutates historical records to clear a break.
type ReconciliationBreak struct {
	SchemaVersion       string                  `json:"schema_version"`
	BreakID             string                  `json:"break_id"`
	RunID               string                  `json:"run_id"`
	CorrelationID       string                  `json:"correlation_id"`
	Category            BreakCategory           `json:"category"`
	Severity            BreakSeverity           `json:"severity"`
	Status              BreakStatus             `json:"status"`
	Broker              string                  `json:"broker"`
	Exchange            Exchange                `json:"exchange,omitempty"`
	Segment             Segment                 `json:"segment,omitempty"`
	Symbol              string                  `json:"symbol,omitempty"`
	ISIN                string                  `json:"isin,omitempty"`
	TradeDate           string                  `json:"trade_date,omitempty"`
	ExpectedValue       decimal.OptionalDecimal `json:"expected_value"`
	ObservedValue       decimal.OptionalDecimal `json:"observed_value"`
	Variance            decimal.OptionalDecimal `json:"variance"`
	ToleranceApplied    decimal.OptionalDecimal `json:"tolerance_applied"`
	ExpectedQuantity    *int64                  `json:"expected_quantity,omitempty"`
	ObservedQuantity    *int64                  `json:"observed_quantity,omitempty"`
	TradeRecordIDs      []string                `json:"trade_record_ids,omitempty"`
	ContractNoteLineIDs []string                `json:"contract_note_line_ids,omitempty"`
	CashLedgerEntryIDs  []string                `json:"cash_ledger_entry_ids,omitempty"`
	SourceHashes        []string                `json:"source_hashes,omitempty"`
	Summary             string                  `json:"summary"`
	CreatedAtUTC        time.Time               `json:"created_at_utc"`
	Evidence            []ReviewEvidence        `json:"evidence,omitempty"`
}

// MatchRecord records a successful (or partially matched) linkage between trade fills and contract notes.
type MatchRecord struct {
	MatchID             string                  `json:"match_id"`
	MatchType           string                  `json:"match_type"` // EXACT, AGGREGATED, BOUNDED_FEE_ROUNDING, PARTIAL
	Broker              string                  `json:"broker"`
	Exchange            Exchange                `json:"exchange"`
	Segment             Segment                 `json:"segment"`
	Symbol              string                  `json:"symbol"`
	Side                Side                    `json:"side"`
	TradeDate           string                  `json:"trade_date"`
	MatchedQuantity     int64                   `json:"matched_quantity"`
	TradeQuantity       int64                   `json:"trade_quantity"`
	ContractQuantity    int64                   `json:"contract_quantity"`
	Price               decimal.Decimal         `json:"price"`
	FeeVariance         decimal.OptionalDecimal `json:"fee_variance"`
	TradeRecordIDs      []string                `json:"trade_record_ids"`
	ContractNoteLineIDs []string                `json:"contract_note_line_ids"`
}

// BalanceSummary summarizes pending vs settled cash balances per broker as of a date.
type BalanceSummary struct {
	Broker               string          `json:"broker"`
	Currency             string          `json:"currency"`
	AsOfDate             string          `json:"as_of_date"`
	SettledCashBalance   decimal.Decimal `json:"settled_cash_balance"`
	PendingPayIn         decimal.Decimal `json:"pending_pay_in"`  // Magnitude of pending outflows (>= 0)
	PendingPayOut        decimal.Decimal `json:"pending_pay_out"` // Magnitude of pending inflows (>= 0)
	NetProjectedBalance  decimal.Decimal `json:"net_projected_balance"`
	PendingObligations   int             `json:"pending_obligations"`
	SettledObligations   int             `json:"settled_obligations"`
	OverdueObligations   int             `json:"overdue_obligations"`
	LedgerEntriesCounted int             `json:"ledger_entries_counted"`
}

// ReconciliationRun captures the immutable result of a single reconciliation execution.
type ReconciliationRun struct {
	SchemaVersion        string                 `json:"schema_version"`
	RunID                string                 `json:"run_id"`
	CorrelationID        string                 `json:"correlation_id"`
	ExecutionMode        ExecutionMode          `json:"execution_mode"`
	AsOfDate             string                 `json:"as_of_date"`
	CalendarVersion      string                 `json:"calendar_version"`
	FeeRoundingTolerance decimal.Decimal        `json:"fee_rounding_tolerance"`
	PriceTolerance       decimal.Decimal        `json:"price_tolerance"`
	StartedAtUTC         time.Time              `json:"started_at_utc"`
	CompletedAtUTC       time.Time              `json:"completed_at_utc"`
	DurationMS           float64                `json:"duration_ms"`
	TradesEvaluated      int                    `json:"trades_evaluated"`
	ContractLinesEval    int                    `json:"contract_lines_evaluated"`
	CashEntriesEval      int                    `json:"cash_entries_evaluated"`
	ExactMatches         int                    `json:"exact_matches"`
	PartialMatches       int                    `json:"partial_matches"`
	TotalBreaks          int                    `json:"total_breaks"`
	BreaksByCategory     map[BreakCategory]int  `json:"breaks_by_category"`
	Matches              []MatchRecord          `json:"matches"`
	Breaks               []ReconciliationBreak  `json:"breaks"`
	Obligations          []SettlementObligation `json:"obligations"`
	Balances             []BalanceSummary       `json:"balances"`
	SourceHashes         []string               `json:"source_hashes"`
}

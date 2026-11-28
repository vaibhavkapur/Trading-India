package domain

import (
	"fmt"
	"math"
	"strings"
	"time"
)

// Schema version constants for explicit contract evolution.
const (
	SchemaPaperAccount     = "ptp.paper_account/v1"
	SchemaSimOrder         = "ptp.sim_order/v1"
	SchemaSimFill          = "ptp.sim_fill/v1"
	SchemaLedgerEntry      = "ptp.ledger_entry/v1"
	SchemaFillModelVersion = "ptp.fill_model/v1"
	SchemaInstrument       = "ptp.instrument/v1"
	SchemaQuote            = "ptp.quote/v1"
	SchemaChargeSchedule   = "ptp.charge_schedule/v1"
	SchemaSessionConfig    = "ptp.session_config/v1"
	SchemaReplayReport     = "ptp.replay_report/v1"
	SchemaValidationReport = "ptp.validation_report/v1"
)

// TradingMode restricts execution to non-live modes.
type TradingMode string

const (
	ModeFixture      TradingMode = "fixture"
	ModePaper        TradingMode = "paper"
	ModeLiveReadOnly TradingMode = "live_read_only"
)

// ValidateMode ensures only safe non-live modes are accepted.
func ValidateMode(raw string) (TradingMode, error) {
	m := TradingMode(strings.ToLower(strings.TrimSpace(raw)))
	if m == "" {
		return ModeFixture, nil
	}
	switch m {
	case ModeFixture, ModePaper, ModeLiveReadOnly:
		return m, nil
	default:
		return "", NewError(ErrCodePermissionDenied,
			fmt.Sprintf("unsupported or forbidden trading mode %q; only fixture, paper, or live_read_only are permitted", raw),
			map[string]string{"mode": raw})
	}
}

type Side string

const (
	SideBuy  Side = "BUY"
	SideSell Side = "SELL"
)

type OrderType string

const (
	OrderTypeMarket OrderType = "MARKET"
	OrderTypeLimit  OrderType = "LIMIT"
)

type ProductType string

const (
	ProductCNC ProductType = "CNC" // Cash & Carry (equity delivery)
	ProductMIS ProductType = "MIS" // Margin Intraday Square-off
)

type OrderStatus string

const (
	OrderStatusNew             OrderStatus = "NEW"
	OrderStatusAccepted        OrderStatus = "ACCEPTED"
	OrderStatusPartiallyFilled OrderStatus = "PARTIALLY_FILLED"
	OrderStatusFilled          OrderStatus = "FILLED"
	OrderStatusCancelled       OrderStatus = "CANCELLED"
	OrderStatusRejected        OrderStatus = "REJECTED"
)

type EntryType string

const (
	EntryFunding      EntryType = "FUNDING"
	EntryOrderReserve EntryType = "ORDER_RESERVE"
	EntryOrderRelease EntryType = "ORDER_RELEASE"
	EntryFillCash     EntryType = "FILL_CASH"
	EntryFillCharges  EntryType = "FILL_CHARGES"
	EntryFillPosition EntryType = "FILL_POSITION"
	EntryRealizedPnL  EntryType = "REALIZED_PNL"
)

// Paise represents exact integer INR paise (100 paise = 1.00 INR).
type Paise = int64

// FormatINR renders exact integer paise as an INR string (e.g. 125050 -> "1250.50").
func FormatINR(p Paise) string {
	sign := ""
	if p < 0 {
		sign = "-"
		p = -p
	}
	return fmt.Sprintf("%s%d.%02d", sign, p/100, p%100)
}

// MulDivRoundHalfUp computes round_half_up(a * num / den) safely using float-free math when possible.
func MulDivRoundHalfUp(amount int64, num int64, den int64) int64 {
	if den == 0 || amount == 0 || num == 0 {
		return 0
	}
	sign := int64(1)
	if amount < 0 {
		sign = -sign
		amount = -amount
	}
	if num < 0 {
		sign = -sign
		num = -num
	}
	if den < 0 {
		sign = -sign
		den = -den
	}
	// Avoid int64 overflow by checking headroom; for large values use math/big-equivalent split.
	if amount <= math.MaxInt64/num {
		prod := amount * num
		return sign * ((prod + den/2) / den)
	}
	// Fallback split for very large notionals.
	q := amount / den
	r := amount % den
	return sign * (q*num + (r*num+den/2)/den)
}

// Instrument is a versioned canonical Indian instrument contract (compatible with instrument-master-service).
type Instrument struct {
	SchemaVersion string `json:"schema_version"`
	ID            string `json:"id"` // e.g. "NSE:CASH:RELIANCE"
	Exchange      string `json:"exchange"`
	Segment       string `json:"segment"` // CASH, FO
	Symbol        string `json:"symbol"`
	ISIN          string `json:"isin,omitempty"`
	Series        string `json:"series,omitempty"`
	TickSizePaise Paise  `json:"tick_size_paise"`
	LotSize       int64  `json:"lot_size"`
	EffectiveDate string `json:"effective_date"`
	Source        string `json:"source"`
}

func (i Instrument) Validate() error {
	if strings.TrimSpace(i.ID) == "" || strings.TrimSpace(i.Exchange) == "" || strings.TrimSpace(i.Symbol) == "" {
		return NewError(ErrCodeInvalidInput, "instrument id, exchange, and symbol are required", nil)
	}
	if i.TickSizePaise <= 0 {
		return NewError(ErrCodeInvalidTickSize, "instrument tick_size_paise must be positive", map[string]string{"instrument_id": i.ID})
	}
	if i.LotSize <= 0 {
		return NewError(ErrCodeInvalidLotSize, "instrument lot_size must be positive", map[string]string{"instrument_id": i.ID})
	}
	return nil
}

// Quote represents an observed market quote with explicit nullability for unknown fields.
type Quote struct {
	SchemaVersion string      `json:"schema_version"`
	ID            string      `json:"id"`
	Mode          TradingMode `json:"mode"`
	Source        string      `json:"source"`
	InstrumentID  string      `json:"instrument_id"`
	EffectiveDate string      `json:"effective_date"`
	ObservedAtUTC time.Time   `json:"observed_at_utc"`
	IngestedAtUTC time.Time   `json:"ingested_at_utc"`
	BidPaise      *Paise      `json:"bid_paise"`
	AskPaise      *Paise      `json:"ask_paise"`
	LastPaise     *Paise      `json:"last_paise"`
	BidSize       *int64      `json:"bid_size"`
	AskSize       *int64      `json:"ask_size"`
	VolumeDelta   *int64      `json:"volume_delta"`
}

func (q Quote) Validate() error {
	if strings.TrimSpace(q.ID) == "" || strings.TrimSpace(q.InstrumentID) == "" || strings.TrimSpace(q.Source) == "" {
		return NewError(ErrCodeInvalidInput, "quote id, instrument_id, and source are required", nil)
	}
	if q.ObservedAtUTC.IsZero() || q.IngestedAtUTC.IsZero() {
		return NewError(ErrCodeInvalidInput, "quote observed_at_utc and ingested_at_utc are required", map[string]string{"quote_id": q.ID})
	}
	if q.BidPaise != nil && *q.BidPaise <= 0 {
		return NewError(ErrCodeInvalidInput, "quote bid_paise must be positive when present", map[string]string{"quote_id": q.ID})
	}
	if q.AskPaise != nil && *q.AskPaise <= 0 {
		return NewError(ErrCodeInvalidInput, "quote ask_paise must be positive when present", map[string]string{"quote_id": q.ID})
	}
	if q.BidPaise != nil && q.AskPaise != nil && *q.BidPaise > *q.AskPaise {
		return NewError(ErrCodeInvalidInput, "crossed quote: bid_paise exceeds ask_paise", map[string]string{"quote_id": q.ID})
	}
	if q.BidSize != nil && *q.BidSize < 0 {
		return NewError(ErrCodeInvalidInput, "quote bid_size cannot be negative", map[string]string{"quote_id": q.ID})
	}
	if q.AskSize != nil && *q.AskSize < 0 {
		return NewError(ErrCodeInvalidInput, "quote ask_size cannot be negative", map[string]string{"quote_id": q.ID})
	}
	return nil
}

// FillModelVersion records explicit simulation assumptions stamped on every order and fill.
type FillModelVersion struct {
	SchemaVersion       string `json:"schema_version"`
	Version             string `json:"version"`
	LatencyMs           int64  `json:"latency_ms"`
	MaxParticipationPct int64  `json:"max_participation_pct"` // 1..100 (% of top-of-book size fillable per tick)
	SlippageBps         int64  `json:"slippage_bps"`          // adverse slippage in basis points (100 bps = 1%)
	PartialFillEnabled  bool   `json:"partial_fill_enabled"`
	PriceImprovement    bool   `json:"price_improvement"` // fill marketable limit at touch price when better
	FeeScheduleVersion  string `json:"fee_schedule_version"`
	SessionRuleVersion  string `json:"session_rule_version"`
}

func DefaultFillModel() FillModelVersion {
	return FillModelVersion{
		SchemaVersion:       SchemaFillModelVersion,
		Version:             "fill-model/v1.0",
		LatencyMs:           50,
		MaxParticipationPct: 50,
		SlippageBps:         0,
		PartialFillEnabled:  true,
		PriceImprovement:    true,
		FeeScheduleVersion:  "in-charges/2026-11-v1",
		SessionRuleVersion:  "nse-bse-ist/2026-v1",
	}
}

func (f FillModelVersion) Validate() error {
	if strings.TrimSpace(f.Version) == "" {
		return NewError(ErrCodeInvalidInput, "fill model version is required", nil)
	}
	if f.LatencyMs < 0 {
		return NewError(ErrCodeInvalidInput, "latency_ms cannot be negative", nil)
	}
	if f.MaxParticipationPct <= 0 || f.MaxParticipationPct > 100 {
		return NewError(ErrCodeInvalidInput, "max_participation_pct must be between 1 and 100", nil)
	}
	if f.SlippageBps < 0 || f.SlippageBps > 500 {
		return NewError(ErrCodeInvalidInput, "slippage_bps must be between 0 and 500", nil)
	}
	return nil
}

// ChargeBreakdown itemizes Indian statutory and brokerage transaction costs in integer paise.
type ChargeBreakdown struct {
	ScheduleVersion  string `json:"schedule_version"`
	BrokeragePaise   Paise  `json:"brokerage_paise"`
	STTPaise         Paise  `json:"stt_paise"`
	ExchangeTxnPaise Paise  `json:"exchange_txn_paise"`
	SEBIFeePaise     Paise  `json:"sebi_fee_paise"`
	StampDutyPaise   Paise  `json:"stamp_duty_paise"`
	GSTPaise         Paise  `json:"gst_paise"`
	TotalPaise       Paise  `json:"total_paise"`
}

// PaperAccount represents a funded simulated account isolated from live broker systems.
type PaperAccount struct {
	SchemaVersion      string      `json:"schema_version"`
	ID                 string      `json:"id"`
	Name               string      `json:"name"`
	Mode               TradingMode `json:"mode"`
	BaseCurrency       string      `json:"base_currency"`
	InitialCashPaise   Paise       `json:"initial_cash_paise"`
	CashPaise          Paise       `json:"cash_paise"`
	ReservedCashPaise  Paise       `json:"reserved_cash_paise"`
	BuyingPowerPaise   Paise       `json:"buying_power_paise"`
	RealizedPnLPaise   Paise       `json:"realized_pnl_paise"`
	UnrealizedPnLPaise *Paise      `json:"unrealized_pnl_paise"` // nil when mark prices are unknown/stale
	TotalChargesPaise  Paise       `json:"total_charges_paise"`
	EquityPaise        *Paise      `json:"equity_paise"` // Cash + Reserved + MarketValue (nil if unknown)
	LedgerSequence     int64       `json:"ledger_sequence"`
	LedgerHash         string      `json:"ledger_hash"`
	CreatedAtUTC       time.Time   `json:"created_at_utc"`
	UpdatedAtUTC       time.Time   `json:"updated_at_utc"`
}

// Position tracks net instrument holdings and P&L for a paper account.
type Position struct {
	AccountID          string     `json:"account_id"`
	InstrumentID       string     `json:"instrument_id"`
	Quantity           int64      `json:"quantity"`
	ReservedSellQty    int64      `json:"reserved_sell_qty"`
	AvgCostPaise       Paise      `json:"avg_cost_paise"`
	MarketPricePaise   *Paise     `json:"market_price_paise"` // nil if no fresh quote
	MarketValuePaise   *Paise     `json:"market_value_paise"` // nil if no fresh quote
	UnrealizedPnLPaise *Paise     `json:"unrealized_pnl_paise"`
	RealizedPnLPaise   Paise      `json:"realized_pnl_paise"`
	UpdatedAtUTC       time.Time  `json:"updated_at_utc"`
	PriceObservedAtUTC *time.Time `json:"price_observed_at_utc"`
}

// OrderRequest is the validated input payload to submit a paper order.
type OrderRequest struct {
	ClientOrderID   string      `json:"client_order_id"`
	AccountID       string      `json:"account_id"`
	InstrumentID    string      `json:"instrument_id"`
	Side            Side        `json:"side"`
	OrderType       OrderType   `json:"order_type"`
	Product         ProductType `json:"product"`
	Quantity        int64       `json:"quantity"`
	LimitPricePaise *Paise      `json:"limit_price_paise,omitempty"`
	CorrelationID   string      `json:"correlation_id,omitempty"`
	SubmittedAtUTC  time.Time   `json:"submitted_at_utc"`
}

// SimOrder is the canonical simulated order record.
type SimOrder struct {
	SchemaVersion     string      `json:"schema_version"`
	ID                string      `json:"id"`
	ClientOrderID     string      `json:"client_order_id"`
	AccountID         string      `json:"account_id"`
	Mode              TradingMode `json:"mode"`
	InstrumentID      string      `json:"instrument_id"`
	Exchange          string      `json:"exchange"`
	Segment           string      `json:"segment"`
	Side              Side        `json:"side"`
	OrderType         OrderType   `json:"order_type"`
	Product           ProductType `json:"product"`
	Quantity          int64       `json:"quantity"`
	FilledQty         int64       `json:"filled_qty"`
	RemainingQty      int64       `json:"remaining_qty"`
	LimitPricePaise   *Paise      `json:"limit_price_paise"`
	ReservedCashPaise Paise       `json:"reserved_cash_paise"`
	Status            OrderStatus `json:"status"`
	RejectCode        ErrorCode   `json:"reject_code,omitempty"`
	RejectReason      string      `json:"reject_reason,omitempty"`
	FillModelVersion  string      `json:"fill_model_version"`
	CorrelationID     string      `json:"correlation_id"`
	CreatedAtUTC      time.Time   `json:"created_at_utc"`
	EffectiveAtUTC    time.Time   `json:"effective_at_utc"`
	UpdatedAtUTC      time.Time   `json:"updated_at_utc"`
	CancelledAtUTC    *time.Time  `json:"cancelled_at_utc"`
}

// SimFill is an immutable simulated execution record linked to its triggering quote.
type SimFill struct {
	SchemaVersion      string          `json:"schema_version"`
	ID                 string          `json:"id"`
	Sequence           int64           `json:"sequence"`
	OrderID            string          `json:"order_id"`
	AccountID          string          `json:"account_id"`
	InstrumentID       string          `json:"instrument_id"`
	Side               Side            `json:"side"`
	Product            ProductType     `json:"product"`
	Quantity           int64           `json:"quantity"`
	PricePaise         Paise           `json:"price_paise"`
	GrossValuePaise    Paise           `json:"gross_value_paise"`
	Charges            ChargeBreakdown `json:"charges"`
	NetCashDeltaPaise  Paise           `json:"net_cash_delta_paise"`
	FillModelVersion   string          `json:"fill_model_version"`
	QuoteID            string          `json:"quote_id"`
	QuoteSource        string          `json:"quote_source"`
	QuoteObservedAtUTC time.Time       `json:"quote_observed_at_utc"`
	QuoteIngestedAtUTC time.Time       `json:"quote_ingested_at_utc"`
	ExecutedAtUTC      time.Time       `json:"executed_at_utc"`
	Partial            bool            `json:"partial"`
}

// LedgerPosting is a single leg of a double-entry journal posting.
// Convention: Debits > 0, Credits < 0; sum of all postings in a monetary entry MUST equal 0.
type LedgerPosting struct {
	Account     string `json:"account"`      // e.g. ASSET:CASH, ASSET:CASH_RESERVED, EQUITY:CAPITAL, EXPENSE:CHARGES
	AmountPaise Paise  `json:"amount_paise"` // positive = debit, negative = credit
}

// LedgerEntry is an immutable, hash-chained cash/position journal entry.
type LedgerEntry struct {
	SchemaVersion    string          `json:"schema_version"`
	Sequence         int64           `json:"sequence"`
	ID               string          `json:"id"`
	AccountID        string          `json:"account_id"`
	TimestampUTC     time.Time       `json:"timestamp_utc"`
	EntryType        EntryType       `json:"entry_type"`
	RefID            string          `json:"ref_id"`
	InstrumentID     string          `json:"instrument_id,omitempty"`
	Postings         []LedgerPosting `json:"postings"`
	CashDeltaPaise   Paise           `json:"cash_delta_paise"`
	PositionQtyDelta int64           `json:"position_qty_delta"`
	AvgPricePaise    *Paise          `json:"avg_price_paise"`
	Note             string          `json:"note,omitempty"`
	PrevHash         string          `json:"prev_hash"`
	EntryHash        string          `json:"entry_hash"`
}

// PtrPaise returns a pointer to a Paise value.
func PtrPaise(v Paise) *Paise { return &v }

// PtrInt64 returns a pointer to an int64 value.
func PtrInt64(v int64) *int64 { return &v }

// PtrTime returns a pointer to a UTC time value.
func PtrTime(t time.Time) *time.Time {
	u := t.UTC()
	return &u
}

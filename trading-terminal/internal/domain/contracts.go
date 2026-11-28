package domain

import "strings"

const SchemaVersionV1 = "v1"

// ExecutionMode governs allowed runtime actions; live execution is always disallowed in this portfolio.
type ExecutionMode string

const (
	ModeFixture      ExecutionMode = "fixture"
	ModePaper        ExecutionMode = "paper"
	ModeSandbox      ExecutionMode = "sandbox"
	ModeLiveReadOnly ExecutionMode = "live_read_only"
	ModeLive         ExecutionMode = "live"
)

func ParseExecutionMode(raw string) (ExecutionMode, *DomainError) {
	m := ExecutionMode(strings.ToLower(strings.TrimSpace(raw)))
	switch m {
	case ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly, ModeLive:
		return m, nil
	default:
		return "", NewFieldError(ErrInvalidInput, "execution_mode", "unsupported execution mode")
	}
}

// Provenance tracks source, feed mode, sequence and broker token without exposing private secrets.
type Provenance struct {
	Source      string `json:"source"`
	FeedMode    string `json:"feed_mode"`
	Sequence    int64  `json:"sequence"`
	BrokerToken string `json:"broker_token,omitempty"`
}

// Account describes a linked synthetic/sandbox brokerage account and its dated capabilities.
type Account struct {
	AccountID        string   `json:"account_id"`
	Broker           string   `json:"broker"`
	DisplayName      string   `json:"display_name"`
	ClientCodeMasked string   `json:"client_code_masked"`
	Segments         []string `json:"segments"`
	AllowedModes     []string `json:"allowed_modes"`
	SandboxSupported bool     `json:"sandbox_supported"`
	LiveWriteAllowed bool     `json:"live_write_allowed"`
	CapabilityAsOf   string   `json:"capability_as_of"`
	Notes            string   `json:"notes,omitempty"`
}

// Instrument is a normalized NSE/BSE cash equity contract from the instrument master.
type Instrument struct {
	InstrumentID      string            `json:"instrument_id"`
	Symbol            string            `json:"symbol"`
	Name              string            `json:"name"`
	Exchange          string            `json:"exchange"`
	Segment           string            `json:"segment"`
	ISIN              string            `json:"isin"`
	LotSize           int64             `json:"lot_size"`
	TickSizePaise     int64             `json:"tick_size_paise"`
	AllowedProducts   []string          `json:"allowed_products"`
	LowerCircuitPaise int64             `json:"lower_circuit_paise"`
	UpperCircuitPaise int64             `json:"upper_circuit_paise"`
	Tokens            map[string]string `json:"tokens"`
}

func (inst Instrument) SupportsProduct(product string) bool {
	for _, p := range inst.AllowedProducts {
		if p == product {
			return true
		}
	}
	return false
}

// Watchlist is the normalized account-scoped market watch contract.
type Watchlist struct {
	SchemaVersion string       `json:"schema_version"`
	WatchlistID   string       `json:"watchlist_id"`
	AccountID     string       `json:"account_id"`
	Name          string       `json:"name"`
	AsOf          string       `json:"as_of"`
	Items         []Instrument `json:"items"`
}

// FreshnessLevel classifies quote timeliness relative to current clock.
type FreshnessLevel string

const (
	FreshnessFresh   FreshnessLevel = "FRESH"
	FreshnessDelayed FreshnessLevel = "DELAYED"
	FreshnessStale   FreshnessLevel = "STALE"
	FreshnessUnknown FreshnessLevel = "UNKNOWN"
)

// SessionState classifies Indian equity exchange trading windows in Asia/Kolkata.
type SessionState string

const (
	SessionPreOpen   SessionState = "PRE_OPEN"
	SessionOpen      SessionState = "OPEN"
	SessionClosing   SessionState = "CLOSING"
	SessionPostClose SessionState = "POST_CLOSE"
	SessionClosed    SessionState = "CLOSED"
	SessionHoliday   SessionState = "HOLIDAY"
)

// ExchangeSession describes the active NSE/BSE session state at evaluation time.
type ExchangeSession struct {
	SchemaVersion string       `json:"schema_version"`
	Exchange      string       `json:"exchange"`
	Timezone      string       `json:"timezone"`
	State         SessionState `json:"state"`
	EvaluatedAt   string       `json:"evaluated_at"`
	LocalTimeIST  string       `json:"local_time_ist"`
	AcceptsOrders bool         `json:"accepts_orders"`
	Reason        string       `json:"reason,omitempty"`
}

// QuoteView is the normalized quote contract preserving as_of, ingested_at, provenance, and unknown values.
type QuoteView struct {
	SchemaVersion                string         `json:"schema_version"`
	QuoteID                      string         `json:"quote_id"`
	InstrumentID                 string         `json:"instrument_id"`
	Exchange                     string         `json:"exchange"`
	Symbol                       string         `json:"symbol"`
	AsOf                         string         `json:"as_of"`
	IngestedAt                   string         `json:"ingested_at"`
	Provenance                   Provenance     `json:"provenance"`
	LastTradedPricePaise         *int64         `json:"last_traded_price_paise"`
	BidPaise                     *int64         `json:"bid_paise"`
	AskPaise                     *int64         `json:"ask_paise"`
	PrevClosePaise               *int64         `json:"prev_close_paise"`
	ChangePaise                  *int64         `json:"change_paise"`
	ChangeBps                    *int64         `json:"change_bps"`
	Volume                       *int64         `json:"volume"`
	Freshness                    FreshnessLevel `json:"freshness"`
	StaleReason                  string         `json:"stale_reason,omitempty"`
	AgeMs                        *int64         `json:"age_ms"`
	SessionState                 SessionState   `json:"session_state"`
	PriceDependentActionsEnabled bool           `json:"price_dependent_actions_enabled"`
}

// Holding represents a settled/T1 equity holding strictly scoped to one account.
type Holding struct {
	AccountID          string         `json:"account_id"`
	InstrumentID       string         `json:"instrument_id"`
	Symbol             string         `json:"symbol"`
	Exchange           string         `json:"exchange"`
	Quantity           int64          `json:"quantity"`
	T1Quantity         int64          `json:"t1_quantity"`
	AveragePricePaise  int64          `json:"average_price_paise"`
	LastPricePaise     *int64         `json:"last_price_paise"`
	MarketValuePaise   *int64         `json:"market_value_paise"`
	UnrealizedPnlPaise *int64         `json:"unrealized_pnl_paise"`
	QuoteFreshness     FreshnessLevel `json:"quote_freshness"`
}

// Position represents an intraday/open position strictly scoped to one account.
type Position struct {
	AccountID          string         `json:"account_id"`
	InstrumentID       string         `json:"instrument_id"`
	Symbol             string         `json:"symbol"`
	Exchange           string         `json:"exchange"`
	Product            string         `json:"product"`
	NetQuantity        int64          `json:"net_quantity"`
	AveragePricePaise  int64          `json:"average_price_paise"`
	LastPricePaise     *int64         `json:"last_price_paise"`
	UnrealizedPnlPaise *int64         `json:"unrealized_pnl_paise"`
	RealizedPnlPaise   int64          `json:"realized_pnl_paise"`
	QuoteFreshness     FreshnessLevel `json:"quote_freshness"`
}

// PortfolioView is the normalized account-scoped holdings, positions, and margin view.
type PortfolioView struct {
	SchemaVersion           string     `json:"schema_version"`
	PortfolioID             string     `json:"portfolio_id"`
	AccountID               string     `json:"account_id"`
	Broker                  string     `json:"broker"`
	AsOf                    string     `json:"as_of"`
	IngestedAt              string     `json:"ingested_at"`
	Provenance              Provenance `json:"provenance"`
	Currency                string     `json:"currency"`
	AvailableMarginPaise    *int64     `json:"available_margin_paise"`
	UsedMarginPaise         *int64     `json:"used_margin_paise"`
	CashBalancePaise        *int64     `json:"cash_balance_paise"`
	Holdings                []Holding  `json:"holdings"`
	Positions               []Position `json:"positions"`
	TotalHoldingsValuePaise *int64     `json:"total_holdings_value_paise"`
	TotalUnrealizedPnlPaise *int64     `json:"total_unrealized_pnl_paise"`
	Warnings                []string   `json:"warnings,omitempty"`
}

// OrderTicket represents a user's proposed paper/sandbox equity order before preview and approval.
type OrderTicket struct {
	SchemaVersion   string        `json:"schema_version"`
	TicketID        string        `json:"ticket_id"`
	AccountID       string        `json:"account_id"`
	Broker          string        `json:"broker"`
	InstrumentID    string        `json:"instrument_id"`
	Exchange        string        `json:"exchange"`
	Symbol          string        `json:"symbol"`
	Side            string        `json:"side"`       // BUY | SELL
	OrderType       string        `json:"order_type"` // LIMIT | MARKET
	Product         string        `json:"product"`    // CNC | MIS
	Quantity        int64         `json:"quantity"`
	LimitPricePaise *int64        `json:"limit_price_paise"`
	ExecutionMode   ExecutionMode `json:"execution_mode"` // fixture | paper | sandbox (live rejected)
	ClientRequestID string        `json:"client_request_id,omitempty"`
	CreatedAt       string        `json:"created_at,omitempty"`
}

// FeeSchedule defines effective-dated synthetic Indian cash-equity charges in integer basis-point units.
type FeeSchedule struct {
	SchemaVersion            string `json:"schema_version"`
	FeeScheduleVersion       string `json:"fee_schedule_version"`
	EffectiveFrom            string `json:"effective_from"`
	EffectiveUntil           string `json:"effective_until"`
	Currency                 string `json:"currency"`
	CNCBrokeragePaise        int64  `json:"cnc_brokerage_paise"`
	MISBrokerageBps          int64  `json:"mis_brokerage_bps"`
	MISBrokerageCapPaise     int64  `json:"mis_brokerage_cap_paise"`
	STTCNCBps                int64  `json:"stt_cnc_bps"`
	STTMISSellBpsHundredths  int64  `json:"stt_mis_sell_bps_hundredths"`
	NSETxnBpsHundredths      int64  `json:"nse_txn_bps_hundredths"`
	BSETxnBpsHundredths      int64  `json:"bse_txn_bps_hundredths"`
	SEBIBpsHundredths        int64  `json:"sebi_bps_hundredths"`
	StampCNCBuyBpsHundredths int64  `json:"stamp_cnc_buy_bps_hundredths"`
	StampMISBuyBpsHundredths int64  `json:"stamp_mis_buy_bps_hundredths"`
	GSTPercent               int64  `json:"gst_percent"`
	CNCMarginPercent         int64  `json:"cnc_margin_percent"`
	MISMarginPercent         int64  `json:"mis_margin_percent"`
}

// ChargeBreakdown holds exact paise transaction charges.
type ChargeBreakdown struct {
	FeeScheduleVersion string `json:"fee_schedule_version"`
	BrokeragePaise     int64  `json:"brokerage_paise"`
	STTPaise           int64  `json:"stt_paise"`
	ExchangeTxnPaise   int64  `json:"exchange_txn_paise"`
	SEBIChargesPaise   int64  `json:"sebi_charges_paise"`
	StampDutyPaise     int64  `json:"stamp_duty_paise"`
	GSTPaise           int64  `json:"gst_paise"`
	TotalChargesPaise  int64  `json:"total_charges_paise"`
}

// RiskCheckResult captures a single deterministic pre-trade validation or risk invariant.
type RiskCheckResult struct {
	Name    string    `json:"name"`
	Passed  bool      `json:"passed"`
	Code    ErrorCode `json:"code,omitempty"`
	Message string    `json:"message"`
}

// RiskPreview is the deterministic pre-trade cost, margin, and compliance evaluation contract.
type RiskPreview struct {
	SchemaVersion        string            `json:"schema_version"`
	PreviewID            string            `json:"preview_id"`
	AccountID            string            `json:"account_id"`
	TicketHash           string            `json:"ticket_hash"`
	Ticket               OrderTicket       `json:"ticket"`
	QuoteAsOf            string            `json:"quote_as_of"`
	QuoteFreshness       FreshnessLevel    `json:"quote_freshness"`
	ReferencePricePaise  *int64            `json:"reference_price_paise"`
	GrossValuePaise      *int64            `json:"gross_value_paise"`
	Charges              *ChargeBreakdown  `json:"charges"`
	MarginRequiredPaise  *int64            `json:"margin_required_paise"`
	AvailableMarginPaise *int64            `json:"available_margin_paise"`
	PostTradeMarginPaise *int64            `json:"post_trade_margin_paise"`
	NetOrderValuePaise   *int64            `json:"net_order_value_paise"`
	RiskChecks           []RiskCheckResult `json:"risk_checks"`
	ApprovalEligible     bool              `json:"approval_eligible"`
	BlockingErrors       []DomainError     `json:"blocking_errors,omitempty"`
	Warnings             []string          `json:"warnings,omitempty"`
	ExpiresAt            string            `json:"expires_at"`
	CreatedAt            string            `json:"created_at"`
	Provenance           Provenance        `json:"provenance"`
}

// ApprovalReceipt cryptographically seals an approved RiskPreview so terms cannot mutate before submit.
type ApprovalReceipt struct {
	SchemaVersion       string        `json:"schema_version"`
	ReceiptID           string        `json:"receipt_id"`
	PreviewID           string        `json:"preview_id"`
	AccountID           string        `json:"account_id"`
	TicketHash          string        `json:"ticket_hash"`
	PreviewDigest       string        `json:"preview_digest"`
	ReferencePricePaise int64         `json:"reference_price_paise"`
	MarginRequiredPaise int64         `json:"margin_required_paise"`
	TotalChargesPaise   int64         `json:"total_charges_paise"`
	ExecutionMode       ExecutionMode `json:"execution_mode"`
	ApprovedBy          string        `json:"approved_by"`
	ApprovedAt          string        `json:"approved_at"`
	ExpiresAt           string        `json:"expires_at"`
	Used                bool          `json:"used"`
	ImmutableTerms      OrderTicket   `json:"immutable_terms"`
}

// OrderStatus enumerates paper/sandbox order lifecycle states.
type OrderStatus string

const (
	OrderSubmitted    OrderStatus = "SUBMITTED"
	OrderAcknowledged OrderStatus = "ACKNOWLEDGED"
	OrderFilled       OrderStatus = "FILLED"
	OrderCanceled     OrderStatus = "CANCELED"
	OrderRejected     OrderStatus = "REJECTED"
)

// OrderBlotterEntry records a submitted fixture/paper/sandbox order.
type OrderBlotterEntry struct {
	SchemaVersion      string        `json:"schema_version"`
	OrderID            string        `json:"order_id"`
	ReceiptID          string        `json:"receipt_id"`
	PreviewID          string        `json:"preview_id"`
	AccountID          string        `json:"account_id"`
	Broker             string        `json:"broker"`
	InstrumentID       string        `json:"instrument_id"`
	Exchange           string        `json:"exchange"`
	Symbol             string        `json:"symbol"`
	Side               string        `json:"side"`
	OrderType          string        `json:"order_type"`
	Product            string        `json:"product"`
	Quantity           int64         `json:"quantity"`
	LimitPricePaise    *int64        `json:"limit_price_paise"`
	ReferencePaise     int64         `json:"reference_price_paise"`
	FilledQuantity     int64         `json:"filled_quantity"`
	AvgFillPricePaise  *int64        `json:"avg_fill_price_paise"`
	Status             OrderStatus   `json:"status"`
	ExecutionMode      ExecutionMode `json:"execution_mode"`
	PaperOnly          bool          `json:"paper_only"`
	SandboxEndpoint    string        `json:"sandbox_endpoint,omitempty"`
	BrokerOrderRef     string        `json:"broker_order_ref,omitempty"`
	TotalChargesPaise  int64         `json:"total_charges_paise"`
	MarginBlockedPaise int64         `json:"margin_blocked_paise"`
	CreatedAt          string        `json:"created_at"`
	UpdatedAt          string        `json:"updated_at"`
	Provenance         Provenance    `json:"provenance"`
	CorrelationID      string        `json:"correlation_id"`
}

// AuditEvent is an append-only redacted operational and security audit log entry.
type AuditEvent struct {
	SchemaVersion string            `json:"schema_version"`
	EventID       string            `json:"event_id"`
	Sequence      int64             `json:"sequence"`
	Timestamp     string            `json:"timestamp"`
	CorrelationID string            `json:"correlation_id"`
	AccountID     string            `json:"account_id"`
	AccountRef    string            `json:"account_ref"`
	Action        string            `json:"action"`
	Outcome       string            `json:"outcome"`
	ErrorCode     ErrorCode         `json:"error_code,omitempty"`
	Details       map[string]string `json:"details,omitempty"`
}

// SnapshotPayload is delivered on initial WebSocket connect and every reconnect to restore full view state.
type SnapshotPayload struct {
	SchemaVersion string              `json:"schema_version"`
	SnapshotID    string              `json:"snapshot_id"`
	Sequence      int64               `json:"sequence"`
	GeneratedAt   string              `json:"generated_at"`
	ExecutionMode ExecutionMode       `json:"execution_mode"`
	Account       Account             `json:"account"`
	Session       ExchangeSession     `json:"session"`
	Watchlist     Watchlist           `json:"watchlist"`
	Quotes        []QuoteView         `json:"quotes"`
	Portfolio     PortfolioView       `json:"portfolio"`
	Blotter       []OrderBlotterEntry `json:"blotter"`
}

// WSMessage is the WebSocket wire envelope.
type WSMessage struct {
	SchemaVersion string      `json:"schema_version"`
	Type          string      `json:"type"` // snapshot | quote_update | session_update | blotter_update | heartbeat | error
	Sequence      int64       `json:"sequence"`
	SentAt        string      `json:"sent_at"`
	AccountID     string      `json:"account_id,omitempty"`
	Payload       interface{} `json:"payload"`
}

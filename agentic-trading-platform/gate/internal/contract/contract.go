// Package contract defines the versioned wire contracts shared by the agent
// (Python) and the policy gate (Go).
//
// Money is always an integer number of paise. Timestamps are UTC. A field that
// can be unknown is a pointer and serialises as JSON null; it is never coerced
// to zero.
package contract

import (
	"encoding/json"
	"time"
)

// SchemaVersion is the contract version accepted at every service boundary.
const SchemaVersion = "1.0"

const (
	SideBuy  = "BUY"
	SideSell = "SELL"

	ProductCNC  = "CNC"  // delivery
	ProductMIS  = "MIS"  // intraday
	ProductNRML = "NRML" // derivatives carry-forward; not supported by the MVP policy

	OrderTypeLimit  = "LIMIT"
	OrderTypeMarket = "MARKET"

	ValidityDay = "DAY"
	ValidityIOC = "IOC"

	ModeFixture      = "fixture"
	ModePaper        = "paper"
	ModeSandbox      = "sandbox"
	ModeLiveReadOnly = "live_read_only"

	PriceBasisUserLimit = "USER_LIMIT"
	PriceBasisTouch     = "TOUCH"
	PriceBasisNone      = "NONE"

	StagePreApproval  = "PRE_APPROVAL"
	StagePreExecution = "PRE_EXECUTION"

	ResultAllow = "ALLOW"
	ResultDeny  = "DENY"

	DecisionApprove = "APPROVE"
	DecisionReject  = "REJECT"

	ApprovalIssued   = "ISSUED"
	ApprovalConsumed = "CONSUMED"
	ApprovalRevoked  = "REVOKED"
	ApprovalRejected = "REJECTED"

	ProposalPolicyDenied     = "POLICY_DENIED"
	ProposalAwaitingApproval = "AWAITING_APPROVAL"
	ProposalApproved         = "APPROVED"
	ProposalRejected         = "REJECTED"
	ProposalSubmitted        = "SUBMITTED" // approval consumed and one order write attempted
	ProposalExpired          = "EXPIRED"
	ProposalSuperseded       = "SUPERSEDED"

	// Execution outcome: what the gate knows about whether the order write landed.
	OutcomeAcked     = "ACKED"
	OutcomeRejected  = "REJECTED"
	OutcomeNotPlaced = "NOT_PLACED"
	OutcomeUnknown   = "UNKNOWN"

	// Order status, using the terms Indian broker APIs commonly expose.
	StatusSubmitting      = "SUBMITTING"
	StatusOpen            = "OPEN"
	StatusPartiallyFilled = "PARTIALLY_FILLED"
	StatusComplete        = "COMPLETE"
	StatusRejected        = "REJECTED"
	StatusNotPlaced       = "NOT_PLACED"
	StatusUnknown         = "UNKNOWN"

	EnvironmentPaper = "PAPER_SIMULATED"
)

// Instrument identifies a tradable contract and its exchange conventions.
type Instrument struct {
	InstrumentKey string  `json:"instrument_key"` // "<EXCHANGE>:<SYMBOL>"
	Exchange      string  `json:"exchange"`
	Segment       string  `json:"segment"`
	Symbol        string  `json:"symbol"`
	Series        string  `json:"series"`
	ISIN          *string `json:"isin"` // null when the instrument has none (derivatives)
	Name          string  `json:"name"`
	LotSize       int64   `json:"lot_size"`
	TickSizePaise int64   `json:"tick_size_paise"`
}

// Quote is a top-of-book observation. ExchangeTS is the source timestamp and
// ReceivedAt the local receive time; they are never merged.
type Quote struct {
	InstrumentKey     string    `json:"instrument_key"`
	BidPaise          int64     `json:"bid_paise"`
	AskPaise          int64     `json:"ask_paise"`
	LTPPaise          int64     `json:"ltp_paise"`
	PrevClosePaise    int64     `json:"prev_close_paise"`
	LowerCircuitPaise int64     `json:"lower_circuit_paise"`
	UpperCircuitPaise int64     `json:"upper_circuit_paise"`
	ExchangeTS        time.Time `json:"exchange_ts"`
	ReceivedAt        time.Time `json:"received_at"`
	Source            string    `json:"source"`
	Synthetic         bool      `json:"synthetic"`
}

// QuoteRef is the quote the agent priced a proposal from.
type QuoteRef struct {
	BidPaise   int64     `json:"bid_paise"`
	AskPaise   int64     `json:"ask_paise"`
	LTPPaise   int64     `json:"ltp_paise"`
	ExchangeTS time.Time `json:"exchange_ts"`
	ReceivedAt time.Time `json:"received_at"`
	Source     string    `json:"source"`
}

// OrderProposal is an immutable proposed order. TermsHash covers every field
// that determines what would execute; see ComputeTermsHash.
type OrderProposal struct {
	SchemaVersion   string          `json:"schema_version"`
	ProposalID      string          `json:"proposal_id"`
	IntentID        string          `json:"intent_id"`
	CorrelationID   string          `json:"correlation_id"`
	AccountID       string          `json:"account_id"`
	PrincipalID     string          `json:"principal_id"`
	AgentID         string          `json:"agent_id"`
	Mode            string          `json:"mode"`
	Instrument      Instrument      `json:"instrument"`
	Side            string          `json:"side"`
	Product         string          `json:"product"`
	OrderType       string          `json:"order_type"`
	Validity        string          `json:"validity"`
	Quantity        int64           `json:"quantity"`
	LimitPricePaise *int64          `json:"limit_price_paise"` // null for MARKET
	PriceBasis      string          `json:"price_basis"`
	NotionalPaise   int64           `json:"notional_paise"`
	ReferenceQuote  QuoteRef        `json:"reference_quote"`
	Evidence        json.RawMessage `json:"evidence"`
	EvidenceDigest  string          `json:"evidence_digest"`
	Supersedes      *string         `json:"supersedes"`
	CreatedAt       time.Time       `json:"created_at"`
	ExpiresAt       time.Time       `json:"expires_at"`
	TermsHash       string          `json:"terms_hash"`
}

// Check is one deterministic rule outcome. Every check runs; a decision lists
// all violations rather than the first.
type Check struct {
	Code     string `json:"code"`
	Category string `json:"category"`
	Passed   bool   `json:"passed"`
	Detail   string `json:"detail"`
	Observed string `json:"observed,omitempty"`
	Limit    string `json:"limit,omitempty"`
}

// ChargeLine is one component of an estimated charge.
type ChargeLine struct {
	Code        string `json:"code"`
	AmountPaise int64  `json:"amount_paise"`
}

// ChargeEstimate is the gate's own cost estimate for an order.
type ChargeEstimate struct {
	TotalPaise      int64        `json:"total_paise"`
	Breakdown       []ChargeLine `json:"breakdown"`
	ScheduleID      string       `json:"schedule_id"`
	ScheduleVersion string       `json:"schedule_version"`
	Synthetic       bool         `json:"synthetic"`
}

// PortfolioSnapshot is the account state a decision was evaluated against.
type PortfolioSnapshot struct {
	AvailableFundsPaise int64 `json:"available_funds_paise"`
	HeldQuantity        int64 `json:"held_quantity"`      // by ISIN, across exchanges
	OpenBuyQuantity     int64 `json:"open_buy_quantity"`  // unfilled, same ISIN
	OpenSellQuantity    int64 `json:"open_sell_quantity"` // unfilled, same ISIN
}

// MasterRecord is the gate's own instrument master entry.
type MasterRecord struct {
	Instrument Instrument `json:"instrument"`
	Tradable   bool       `json:"tradable"`
}

// ApprovalRef names the approval a pre-execution decision was evaluated with.
type ApprovalRef struct {
	ApprovalID string `json:"approval_id"`
	ApproverID string `json:"approver_id"`
}

// DecisionInputs is every input the policy function read. A decision can be
// re-derived from it, which is what lets the audit log reconstruct a decision.
type DecisionInputs struct {
	Stage                string             `json:"stage"`
	Now                  time.Time          `json:"now"`
	GateMode             string             `json:"gate_mode"`
	KillSwitch           bool               `json:"kill_switch"`
	Proposal             OrderProposal      `json:"proposal"` // evidence body omitted; digest retained
	Master               *MasterRecord      `json:"master"`
	Quote                *Quote             `json:"quote"`
	QuoteError           string             `json:"quote_error,omitempty"`
	Portfolio            *PortfolioSnapshot `json:"portfolio"`
	PortfolioError       string             `json:"portfolio_error,omitempty"`
	DayNotionalPaise     int64              `json:"day_notional_paise"`
	OrdersLastSecond     int64              `json:"orders_last_second"`
	OrdersLastMinute     int64              `json:"orders_last_minute"`
	DuplicateProposalIDs []string           `json:"duplicate_proposal_ids"`
	Approval             *ApprovalRef       `json:"approval"`
}

// PolicyDecision is a versioned, auditable result of the deterministic gate.
type PolicyDecision struct {
	SchemaVersion   string          `json:"schema_version"`
	DecisionID      string          `json:"decision_id"`
	ProposalID      string          `json:"proposal_id"`
	TermsHash       string          `json:"terms_hash"`
	Stage           string          `json:"stage"`
	Result          string          `json:"result"`
	PolicyID        string          `json:"policy_id"`
	PolicyVersion   string          `json:"policy_version"`
	PolicyHash      string          `json:"policy_hash"`
	FeeScheduleHash string          `json:"fee_schedule_hash"`
	Checks          []Check         `json:"checks"`
	Violations      []string        `json:"violations"`
	Charges         *ChargeEstimate `json:"charges"`      // null when no schedule is effective
	QuoteAgeMs      *int64          `json:"quote_age_ms"` // null when no quote was available
	Inputs          DecisionInputs  `json:"inputs"`
	EvaluatedAt     time.Time       `json:"evaluated_at"`
}

// Approval is a one-use human decision bound to an exact terms hash. The
// bearer token that redeems it is returned once and never stored.
type Approval struct {
	SchemaVersion string     `json:"schema_version"`
	ApprovalID    string     `json:"approval_id"`
	ProposalID    string     `json:"proposal_id"`
	TermsHash     string     `json:"terms_hash"`
	AccountID     string     `json:"account_id"`
	ApproverID    string     `json:"approver_id"`
	Decision      string     `json:"decision"`
	Status        string     `json:"status"`
	Nonce         string     `json:"nonce"`
	IssuedAt      time.Time  `json:"issued_at"`
	ExpiresAt     time.Time  `json:"expires_at"`
	ConsumedAt    *time.Time `json:"consumed_at"`
	ExecutionID   *string    `json:"execution_id"`
}

// Fill is one paper fill.
type Fill struct {
	FillID     string    `json:"fill_id"`
	Quantity   int64     `json:"quantity"`
	PricePaise int64     `json:"price_paise"`
	ExchangeTS time.Time `json:"exchange_ts"`
	ReceivedAt time.Time `json:"received_at"`
}

// PaperExecution tracks one approved order through the paper venue.
type PaperExecution struct {
	SchemaVersion     string    `json:"schema_version"`
	ExecutionID       string    `json:"execution_id"`
	ProposalID        string    `json:"proposal_id"`
	ApprovalID        string    `json:"approval_id"`
	TermsHash         string    `json:"terms_hash"`
	CorrelationID     string    `json:"correlation_id"`
	DecisionID        string    `json:"decision_id"`
	Mode              string    `json:"mode"`
	Environment       string    `json:"environment"`
	ClientOrderID     string    `json:"client_order_id"`
	VenueOrderID      *string   `json:"venue_order_id"`
	Outcome           string    `json:"outcome"`
	Status            string    `json:"status"`
	InstrumentKey     string    `json:"instrument_key"`
	Side              string    `json:"side"`
	Product           string    `json:"product"`
	OrderType         string    `json:"order_type"`
	Quantity          int64     `json:"quantity"`
	LimitPricePaise   *int64    `json:"limit_price_paise"`
	FilledQuantity    int64     `json:"filled_quantity"`
	AvgFillPricePaise *int64    `json:"avg_fill_price_paise"`
	ChargesPaise      *int64    `json:"charges_paise"`
	Fills             []Fill    `json:"fills"`
	RejectReason      string    `json:"reject_reason,omitempty"`
	SubmittedAt       time.Time `json:"submitted_at"`
	UpdatedAt         time.Time `json:"updated_at"`
}

// BrokerResult is the read-only tool envelope, mirroring the Multi-Broker MCP
// Gateway contract BrokerResult(as_of, scope, partial, source).
type BrokerResult struct {
	SchemaVersion string    `json:"schema_version"`
	AsOf          time.Time `json:"as_of"`
	Scope         string    `json:"scope"`
	Partial       bool      `json:"partial"`
	Source        string    `json:"source"`
	Data          any       `json:"data"`
}

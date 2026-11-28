package domain

import "time"

const (
	SchemaVersionV1         = "sor.v1"
	AccountsSchemaVersionV1 = "sor.accounts.v1"
	HealthSchemaVersionV1   = "sor.health.v1"
	FeesSchemaVersionV1     = "sor.fees.v1"
	QuotesSchemaVersionV1   = "sor.quotes.v1"
	CorpusSchemaVersionV1   = "sor.corpus.v1"

	ExecutionDisclaimer = "Explainable broker selection under configured constraints; does not constitute a best-execution guarantee or investment advice."
)

type ExecutionMode string

const (
	ModeFixture      ExecutionMode = "fixture"
	ModePaper        ExecutionMode = "paper"
	ModeSandbox      ExecutionMode = "sandbox"
	ModeLiveReadOnly ExecutionMode = "live_read_only"
)

type Segment string

const (
	SegmentEQCash Segment = "EQ_CASH"
	SegmentFOOpt  Segment = "FO_OPT"
	SegmentFOFut  Segment = "FO_FUT"
)

type Venue string

const (
	VenueNSE Venue = "NSE"
	VenueBSE Venue = "BSE"
)

type Side string

const (
	SideBuy  Side = "BUY"
	SideSell Side = "SELL"
)

type OrderType string

const (
	OrderTypeLimit  OrderType = "LIMIT"
	OrderTypeMarket OrderType = "MARKET"
)

type Product string

const (
	ProductCNC  Product = "CNC"
	ProductMIS  Product = "MIS"
	ProductNRML Product = "NRML"
)

type AccountStatus string

const (
	AccountActive    AccountStatus = "ACTIVE"
	AccountSuspended AccountStatus = "SUSPENDED"
	AccountReadOnly  AccountStatus = "READ_ONLY"
)

type HealthStatus string

const (
	HealthHealthy     HealthStatus = "HEALTHY"
	HealthDegraded    HealthStatus = "DEGRADED"
	HealthUnavailable HealthStatus = "UNAVAILABLE"
)

type DecisionStatus string

const (
	StatusRouted   DecisionStatus = "ROUTED"
	StatusNoRoute  DecisionStatus = "NO_ROUTE"
	StatusRejected DecisionStatus = "REJECTED"
)

type DispatchState string

const (
	DispatchPending             DispatchState = "PENDING_DISPATCH"
	DispatchAcceptedOpen        DispatchState = "ACCEPTED_OPEN"
	DispatchAcceptedFilled      DispatchState = "ACCEPTED_FILLED"
	DispatchRejectedPreSubmit   DispatchState = "REJECTED_PRE_SUBMIT"
	DispatchUnknownPendingRecon DispatchState = "UNKNOWN_PENDING_RECONCILIATION"
	DispatchReconciledConfirmed DispatchState = "RECONCILED_CONFIRMED"
	DispatchReconciledAbsent    DispatchState = "RECONCILED_ABSENT"
)

// Instrument identifies an NSE/BSE tradeable instrument with exact exchange units.
type Instrument struct {
	Symbol        string  `json:"symbol"`
	ISIN          string  `json:"isin,omitempty"`
	Segment       Segment `json:"segment"`
	AllowedVenues []Venue `json:"allowed_venues"`
	LotSize       int64   `json:"lot_size"`
	TickSizePaise int64   `json:"tick_size_paise"`
}

// ScoreWeights defines fixed-point weights in basis points (sum must equal 10000).
type ScoreWeights struct {
	CostBps    int64 `json:"cost_bps"`
	SpreadBps  int64 `json:"spread_bps"`
	LatencyBps int64 `json:"latency_bps"`
	MarginBps  int64 `json:"margin_bps"`
	HealthBps  int64 `json:"health_bps"`
}

func DefaultWeights() ScoreWeights {
	return ScoreWeights{
		CostBps:    3500,
		SpreadBps:  2000,
		LatencyBps: 1500,
		MarginBps:  1000,
		HealthBps:  2000,
	}
}

// RouteRequest is the canonical versioned input to the smart order router.
type RouteRequest struct {
	SchemaVersion     string        `json:"schema_version"`
	RequestID         string        `json:"request_id"`
	CorrelationID     string        `json:"correlation_id"`
	ClientOrderID     string        `json:"client_order_id"`
	ExecutionMode     ExecutionMode `json:"execution_mode"`
	Instrument        Instrument    `json:"instrument"`
	Side              Side          `json:"side"`
	Quantity          int64         `json:"quantity"`
	OrderType         OrderType     `json:"order_type"`
	Product           Product       `json:"product"`
	LimitPricePaise   *int64        `json:"limit_price_paise,omitempty"`
	EvaluationTimeUTC string        `json:"evaluation_time_utc"`
	MaxQuoteAgeMs     int64         `json:"max_quote_age_ms"`
	MinHealthScoreBps int64         `json:"min_health_score_bps"`
	PolicyID          string        `json:"policy_id"`
	Weights           *ScoreWeights `json:"weights,omitempty"`
}

// AccountRateLimit captures per-account order rate state.
type AccountRateLimit struct {
	WindowSeconds      int64 `json:"window_seconds"`
	MaxOrdersPerWindow int64 `json:"max_orders_per_window"`
	CurrentCount       int64 `json:"current_count"`
}

// EntityRateLimit captures the global cross-broker/cross-account order-rate cap
// so routing cannot evade SEBI/exchange retail order-rate limits by fanning out across brokers.
type EntityRateLimit struct {
	EntityID           string `json:"entity_id"`
	WindowSeconds      int64  `json:"window_seconds"`
	MaxOrdersPerWindow int64  `json:"max_orders_per_window"`
	CurrentCount       int64  `json:"current_count"`
	EffectiveDate      string `json:"effective_date"`
	Source             string `json:"source"`
}

// BrokerAccount describes an eligible or ineligible brokerage account and its verified capabilities.
type BrokerAccount struct {
	AccountID            string           `json:"account_id"`
	AccountAlias         string           `json:"account_alias"`
	Broker               string           `json:"broker"`
	Status               AccountStatus    `json:"status"`
	EntitlementVerified  bool             `json:"entitlement_verified"`
	StaticIPConfigured   bool             `json:"static_ip_configured"`
	AlgoID               string           `json:"algo_id,omitempty"`
	SupportedModes       []ExecutionMode  `json:"supported_modes"`
	SupportedSegments    []Segment        `json:"supported_segments"`
	SupportedVenues      []Venue          `json:"supported_venues"`
	SupportedProducts    []Product        `json:"supported_products"`
	SupportedOrderTypes  []OrderType      `json:"supported_order_types"`
	AvailableMarginPaise *int64           `json:"available_margin_paise"` // nil = UNKNOWN, never coerced to 0
	MarginObservedAtUTC  string           `json:"margin_observed_at_utc"`
	MarginIngestedAtUTC  string           `json:"margin_ingested_at_utc"`
	MarginSource         string           `json:"margin_source"`
	EffectiveDate        string           `json:"effective_date"`
	RateLimit            AccountRateLimit `json:"rate_limit"`
}

// BrokerHealth captures observed broker reliability and latency telemetry.
type BrokerHealth struct {
	Broker         string       `json:"broker"`
	Status         HealthStatus `json:"status"`
	SuccessRateBps *int64       `json:"success_rate_bps"` // nil = UNKNOWN
	ErrorRateBps   *int64       `json:"error_rate_bps"`   // nil = UNKNOWN
	P95LatencyMs   *int64       `json:"p95_latency_ms"`   // nil = UNKNOWN
	ObservedAtUTC  string       `json:"observed_at_utc"`
	IngestedAtUTC  string       `json:"ingested_at_utc"`
	Source         string       `json:"source"`
}

// BrokerQuote represents a venue quote observed via a specific broker feed.
type BrokerQuote struct {
	QuoteID         string  `json:"quote_id"`
	Broker          string  `json:"broker"`
	Venue           Venue   `json:"venue"`
	Symbol          string  `json:"symbol"`
	Segment         Segment `json:"segment"`
	BidPricePaise   *int64  `json:"bid_price_paise"`  // nil = UNKNOWN
	AskPricePaise   *int64  `json:"ask_price_paise"`  // nil = UNKNOWN
	LastPricePaise  *int64  `json:"last_price_paise"` // nil = UNKNOWN
	BidQty          *int64  `json:"bid_qty"`          // nil = UNKNOWN
	AskQty          *int64  `json:"ask_qty"`          // nil = UNKNOWN
	ExchangeTimeUTC string  `json:"exchange_time_utc"`
	IngestedAtUTC   string  `json:"ingested_at_utc"`
	EffectiveDate   string  `json:"effective_date"`
	Source          string  `json:"source"`
}

// FeeSchedule represents an effective-dated statutory + brokerage fee schedule in exact fixed-point units.
type FeeSchedule struct {
	ScheduleID             string  `json:"schedule_id"`
	Version                string  `json:"version"`
	Broker                 string  `json:"broker"`
	Venue                  Venue   `json:"venue"`
	Segment                Segment `json:"segment"`
	Product                Product `json:"product"`
	EffectiveFrom          string  `json:"effective_from"`
	EffectiveTo            string  `json:"effective_to"`
	BrokerageFlatPaise     int64   `json:"brokerage_flat_paise"`
	BrokerageBps           int64   `json:"brokerage_bps"`
	BrokerageCapPaise      int64   `json:"brokerage_cap_paise"`
	STTBpsBuy              int64   `json:"stt_bps_buy"`
	STTBpsSell             int64   `json:"stt_bps_sell"`
	STTBpsSellScale10      bool    `json:"stt_bps_sell_scale_10,omitempty"`
	ExchangeTxnPer100k     int64   `json:"exchange_txn_per_100k"` // parts per 10,000,000 (e.g. 297 = 0.00297%)
	SEBIPerCrorePaise      int64   `json:"sebi_per_crore_paise"`  // e.g. 1000 paise (Rs 10) per Rs 1 Cr
	StampDutyBpsBuy        int64   `json:"stamp_duty_bps_buy"`
	StampDutyBpsBuyScale10 bool    `json:"stamp_duty_bps_buy_scale_10,omitempty"`
	GSTBps                 int64   `json:"gst_bps"` // e.g. 1800 = 18%
	DPChargeSellPaise      int64   `json:"dp_charge_sell_paise"`
	Source                 string  `json:"source"`
	ObservedAtUTC          string  `json:"observed_at_utc"`
}

// FeeBreakdown gives exact integer paise components of estimated charges.
type FeeBreakdown struct {
	ScheduleID        string `json:"schedule_id"`
	ScheduleVersion   string `json:"schedule_version"`
	NotionalPaise     int64  `json:"notional_paise"`
	BrokeragePaise    int64  `json:"brokerage_paise"`
	STTPaise          int64  `json:"stt_paise"`
	ExchangeTxnPaise  int64  `json:"exchange_txn_paise"`
	SEBIChargesPaise  int64  `json:"sebi_charges_paise"`
	StampDutyPaise    int64  `json:"stamp_duty_paise"`
	GSTPaise          int64  `json:"gst_paise"`
	DPChargePaise     int64  `json:"dp_charge_paise"`
	TotalChargesPaise int64  `json:"total_charges_paise"`
	TotalChargesINR   string `json:"total_charges_inr"`
}

// EligibilityDecision explains why a (broker, account_alias, venue) candidate passed or failed gates.
type EligibilityDecision struct {
	Broker         string      `json:"broker"`
	AccountAlias   string      `json:"account_alias"`
	Venue          Venue       `json:"venue"`
	Eligible       bool        `json:"eligible"`
	RejectionCodes []ErrorCode `json:"rejection_codes,omitempty"`
	Reasons        []string    `json:"reasons,omitempty"`
}

// RouteScore holds deterministic fixed-point component scores (0..100000 scale) and exact metrics.
type RouteScore struct {
	CostScore            int64        `json:"cost_score"`
	SpreadScore          int64        `json:"spread_score"`
	LatencyScore         int64        `json:"latency_score"`
	MarginScore          int64        `json:"margin_score"`
	HealthScore          int64        `json:"health_score"`
	TotalScore           int64        `json:"total_score"`
	Weights              ScoreWeights `json:"weights"`
	ReferencePricePaise  int64        `json:"reference_price_paise"`
	EstimatedAllInPaise  int64        `json:"estimated_all_in_paise"`
	EstimatedAllInINR    string       `json:"estimated_all_in_inr"`
	EstimatedFeesPaise   int64        `json:"estimated_fees_paise"`
	FeeBreakdown         FeeBreakdown `json:"fee_breakdown"`
	SpreadBps            int64        `json:"spread_bps"`
	QuoteAgeMs           int64        `json:"quote_age_ms"`
	P95LatencyMs         int64        `json:"p95_latency_ms"`
	RequiredMarginPaise  int64        `json:"required_margin_paise"`
	AvailableMarginPaise int64        `json:"available_margin_paise"`
	MarginHeadroomBps    int64        `json:"margin_headroom_bps"`
	HealthSuccessBps     int64        `json:"health_success_bps"`
	TieBreakKey          string       `json:"tie_break_key"`
}

// CandidateEvaluation pairs an eligible route candidate with its full score and source metadata.
type CandidateEvaluation struct {
	Rank          int          `json:"rank"`
	Broker        string       `json:"broker"`
	AccountAlias  string       `json:"account_alias"`
	Venue         Venue        `json:"venue"`
	QuoteID       string       `json:"quote_id"`
	QuoteSource   string       `json:"quote_source"`
	QuoteAgeMs    int64        `json:"quote_age_ms"`
	FeeScheduleID string       `json:"fee_schedule_id"`
	HealthStatus  HealthStatus `json:"health_status"`
	Score         RouteScore   `json:"score"`
}

// FallbackPolicy defines explicit fail-closed retry/fallback boundaries.
type FallbackPolicy struct {
	AllowFallbackOnPreSubmitReject bool     `json:"allow_fallback_on_pre_submit_reject"`
	AllowFallbackOnAmbiguousAck    bool     `json:"allow_fallback_on_ambiguous_ack"`
	MaxFallbackAttempts            int      `json:"max_fallback_attempts"`
	FallbackOrder                  []string `json:"fallback_order"`
	AmbiguousAckRule               string   `json:"ambiguous_ack_rule"`
}

// SensitivityCase captures how the top-ranked broker changes under a specific scenario perturbation.
type SensitivityCase struct {
	ScenarioName       string `json:"scenario_name"`
	Description        string `json:"description"`
	TopBroker          string `json:"top_broker"`
	TopVenue           Venue  `json:"top_venue"`
	TopAccountAlias    string `json:"top_account_alias"`
	TopScore           int64  `json:"top_score"`
	ChangedFromPrimary bool   `json:"changed_from_primary"`
}

// RouteDecision is the explainable routing proposal emitted by the router.
type RouteDecision struct {
	SchemaVersion        string                `json:"schema_version"`
	DecisionID           string                `json:"decision_id"`
	RequestID            string                `json:"request_id"`
	CorrelationID        string                `json:"correlation_id"`
	ClientOrderID        string                `json:"client_order_id"`
	ExecutionMode        ExecutionMode         `json:"execution_mode"`
	PolicyID             string                `json:"policy_id"`
	Status               DecisionStatus        `json:"status"`
	ErrorCode            ErrorCode             `json:"error_code,omitempty"`
	DecidedAtUTC         string                `json:"decided_at_utc"`
	DecidedAtIST         string                `json:"decided_at_ist"`
	SelectedRoute        *CandidateEvaluation  `json:"selected_route,omitempty"`
	RankedCandidates     []CandidateEvaluation `json:"ranked_candidates,omitempty"`
	EligibilityDecisions []EligibilityDecision `json:"eligibility_decisions"`
	Rationale            []string              `json:"rationale"`
	FallbackPolicy       FallbackPolicy        `json:"fallback_policy"`
	SensitivityAnalysis  []SensitivityCase     `json:"sensitivity_analysis,omitempty"`
	Disclaimer           string                `json:"disclaimer"`
}

// DispatchJournalEntry persists durable dispatch state per client_order_id.
type DispatchJournalEntry struct {
	ClientOrderID   string        `json:"client_order_id"`
	DecisionID      string        `json:"decision_id"`
	CorrelationID   string        `json:"correlation_id"`
	ExecutionMode   ExecutionMode `json:"execution_mode"`
	Broker          string        `json:"broker"`
	Venue           Venue         `json:"venue"`
	AccountAlias    string        `json:"account_alias"`
	State           DispatchState `json:"state"`
	BrokerOrderID   string        `json:"broker_order_id,omitempty"`
	AttemptCount    int           `json:"attempt_count"`
	AmbiguousLocked bool          `json:"ambiguous_locked"`
	LastErrorCode   ErrorCode     `json:"last_error_code,omitempty"`
	Message         string        `json:"message"`
	UpdatedAtUTC    string        `json:"updated_at_utc"`
}

// ExecutionAttempt records one paper/sandbox gateway attempt.
type ExecutionAttempt struct {
	AttemptNumber int           `json:"attempt_number"`
	Broker        string        `json:"broker"`
	Venue         Venue         `json:"venue"`
	AccountAlias  string        `json:"account_alias"`
	Outcome       DispatchState `json:"outcome"`
	BrokerOrderID string        `json:"broker_order_id,omitempty"`
	ErrorCode     ErrorCode     `json:"error_code,omitempty"`
	Message       string        `json:"message"`
	TimestampUTC  string        `json:"timestamp_utc"`
}

// ExecutionReport summarizes the simulated execution of a RouteDecision.
type ExecutionReport struct {
	SchemaVersion   string             `json:"schema_version"`
	ReportID        string             `json:"report_id"`
	DecisionID      string             `json:"decision_id"`
	ClientOrderID   string             `json:"client_order_id"`
	CorrelationID   string             `json:"correlation_id"`
	ExecutionMode   ExecutionMode      `json:"execution_mode"`
	FinalState      DispatchState      `json:"final_state"`
	AmbiguousLocked bool               `json:"ambiguous_locked"`
	SelectedBroker  string             `json:"selected_broker,omitempty"`
	SelectedVenue   Venue              `json:"selected_venue,omitempty"`
	ExecutedPrice   *int64             `json:"executed_price_paise,omitempty"`
	EstimatedFees   *int64             `json:"estimated_fees_paise,omitempty"`
	Attempts        []ExecutionAttempt `json:"attempts"`
	ErrorCode       ErrorCode          `json:"error_code,omitempty"`
	Explanation     string             `json:"explanation"`
	GeneratedAtUTC  string             `json:"generated_at_utc"`
	GeneratedAtIST  string             `json:"generated_at_ist"`
	IsPaperOrder    bool               `json:"is_paper_order"`
}

// RoutingSnapshot aggregates all point-in-time inputs needed to evaluate a RouteRequest.
type RoutingSnapshot struct {
	EntityRateLimit *EntityRateLimit
	Accounts        []BrokerAccount
	Health          []BrokerHealth
	Quotes          []BrokerQuote
	FeeSchedules    []FeeSchedule
}

// FormatIST converts a UTC time into Asia/Kolkata RFC3339 format (+05:30).
func FormatIST(t time.Time) string {
	ist := time.FixedZone("IST", 5*3600+30*60)
	return t.UTC().In(ist).Format(time.RFC3339Nano)
}

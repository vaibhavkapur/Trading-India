package domain

import (
	"encoding/json"
	"net/netip"
	"regexp"
	"slices"
	"strings"
	"time"
)

var (
	idTokenRE    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{1,127}$`)
	symbolNameRE = regexp.MustCompile(`^[A-Z0-9][A-Z0-9&._-]{0,63}$`)
)

// SourceRecord tracks an official SEBI circular, exchange implementation circular,
// or broker documentation entry in the M1 source register.
type SourceRecord struct {
	SchemaVersion      string     `json:"schema_version"`
	ID                 string     `json:"id"`
	Authority          string     `json:"authority"` // e.g. SEBI, NSE, BSE, BROKER
	Broker             Broker     `json:"broker,omitempty"`
	Title              string     `json:"title"`
	URL                string     `json:"url"`
	PublishedDate      string     `json:"published_date"` // YYYY-MM-DD
	EffectiveFrom      time.Time  `json:"effective_from"`
	EffectiveUntil     *time.Time `json:"effective_until,omitempty"`
	LastVerifiedAt     time.Time  `json:"last_verified_at"`
	VerificationStatus string     `json:"verification_status"` // verified_docs | unverified_live | synthetic_fixture
	Summary            string     `json:"summary"`
	Notes              string     `json:"notes,omitempty"`
}

func (s SourceRecord) Validate() error {
	switch {
	case s.SchemaVersion != SchemaSourceRecord:
		return FieldError(CodeInvalidInput, "schema_version", "unsupported source record schema %q", s.SchemaVersion)
	case !idTokenRE.MatchString(s.ID):
		return FieldError(CodeInvalidInput, "id", "invalid source id %q", s.ID)
	case strings.TrimSpace(s.Authority) == "":
		return FieldError(CodeInvalidInput, "authority", "authority is required")
	case s.Authority == "BROKER" && !s.Broker.Valid():
		return FieldError(CodeInvalidInput, "broker", "broker source record must specify valid broker")
	case strings.TrimSpace(s.Title) == "":
		return FieldError(CodeInvalidInput, "title", "title is required")
	case !strings.HasPrefix(s.URL, "https://"):
		return FieldError(CodeInvalidInput, "url", "source URL must use https://")
	case s.EffectiveFrom.IsZero():
		return FieldError(CodeInvalidInput, "effective_from", "effective_from is required")
	case s.LastVerifiedAt.IsZero():
		return FieldError(CodeInvalidInput, "last_verified_at", "last_verified_at is required")
	}
	if _, err := time.Parse(time.DateOnly, s.PublishedDate); err != nil {
		return FieldError(CodeInvalidInput, "published_date", "published_date must be YYYY-MM-DD")
	}
	if s.EffectiveUntil != nil && !s.EffectiveUntil.After(s.EffectiveFrom) {
		return FieldError(CodeInvalidInput, "effective_until", "effective_until must be after effective_from")
	}
	return nil
}

// BrokerCapabilities records dated broker capabilities and constraints.
// Unknown values use TriUnknown rather than false.
type BrokerCapabilities struct {
	Broker                      Broker      `json:"broker"`
	AsOfDate                    string      `json:"as_of_date"`
	SourceIDs                   []string    `json:"source_ids"`
	SupportedSegments           []Segment   `json:"supported_segments"`
	SupportedOrderTypes         []OrderType `json:"supported_order_types"`
	SandboxOrdersSupported      TriState    `json:"sandbox_orders_supported"`
	SandboxBaseURL              string      `json:"sandbox_base_url,omitempty"`
	StaticIPRequiredForOrders   TriState    `json:"static_ip_required_for_orders"`
	DailyLoginRequired          TriState    `json:"daily_login_required"`
	AlgoTagSupported            TriState    `json:"algo_tag_supported"`
	MCPWriteToolsExposed        TriState    `json:"mcp_write_tools_exposed"`
	DocumentedOrderRatePerSec   *int        `json:"documented_order_rate_per_sec,omitempty"`
	DocumentedOrderRatePerMin   *int        `json:"documented_order_rate_per_min,omitempty"`
	PlaceModifyCancelShareQuota TriState    `json:"place_modify_cancel_share_quota"`
	LiveVerificationStatus      string      `json:"live_verification_status"` // unverified
	Notes                       string      `json:"notes,omitempty"`
}

func (c BrokerCapabilities) Validate() error {
	if !c.Broker.Valid() {
		return FieldError(CodeInvalidInput, "broker", "unknown broker %q", c.Broker)
	}
	if _, err := time.Parse(time.DateOnly, c.AsOfDate); err != nil {
		return FieldError(CodeInvalidInput, "as_of_date", "as_of_date must be YYYY-MM-DD")
	}
	if len(c.SourceIDs) == 0 {
		return FieldError(CodeInvalidInput, "source_ids", "at least one source_id is required")
	}
	for _, ts := range []struct {
		field string
		val   TriState
	}{
		{"sandbox_orders_supported", c.SandboxOrdersSupported},
		{"static_ip_required_for_orders", c.StaticIPRequiredForOrders},
		{"daily_login_required", c.DailyLoginRequired},
		{"algo_tag_supported", c.AlgoTagSupported},
		{"mcp_write_tools_exposed", c.MCPWriteToolsExposed},
		{"place_modify_cancel_share_quota", c.PlaceModifyCancelShareQuota},
	} {
		if !ts.val.Valid() {
			return FieldError(CodeInvalidInput, ts.field, "invalid tristate value %q", ts.val)
		}
	}
	if c.DocumentedOrderRatePerSec != nil && *c.DocumentedOrderRatePerSec <= 0 {
		return FieldError(CodeInvalidInput, "documented_order_rate_per_sec", "must be positive when set")
	}
	if c.DocumentedOrderRatePerMin != nil && *c.DocumentedOrderRatePerMin <= 0 {
		return FieldError(CodeInvalidInput, "documented_order_rate_per_min", "must be positive when set")
	}
	return nil
}

// SourceRegister bundles regulatory & broker sources plus the dated capability matrix.
type SourceRegister struct {
	SchemaVersion string               `json:"schema_version"`
	RegisterID    string               `json:"register_id"`
	UpdatedAt     time.Time            `json:"updated_at"`
	Sources       []SourceRecord       `json:"sources"`
	Capabilities  []BrokerCapabilities `json:"capabilities"`
}

func (r SourceRegister) Validate() error {
	if r.SchemaVersion != SchemaSourceRegister {
		return FieldError(CodeInvalidInput, "schema_version", "unsupported source register schema %q", r.SchemaVersion)
	}
	if !idTokenRE.MatchString(r.RegisterID) {
		return FieldError(CodeInvalidInput, "register_id", "invalid register_id %q", r.RegisterID)
	}
	if r.UpdatedAt.IsZero() {
		return FieldError(CodeInvalidInput, "updated_at", "updated_at is required")
	}
	seenSource := make(map[string]struct{}, len(r.Sources))
	for _, src := range r.Sources {
		if err := src.Validate(); err != nil {
			return err
		}
		if _, dup := seenSource[src.ID]; dup {
			return FieldError(CodeInvalidInput, "sources", "duplicate source id %q", src.ID)
		}
		seenSource[src.ID] = struct{}{}
	}
	seenBroker := make(map[Broker]struct{}, len(r.Capabilities))
	for _, cap := range r.Capabilities {
		if err := cap.Validate(); err != nil {
			return err
		}
		if _, dup := seenBroker[cap.Broker]; dup {
			return FieldError(CodeInvalidInput, "capabilities", "duplicate capability entry for broker %q", cap.Broker)
		}
		seenBroker[cap.Broker] = struct{}{}
		for _, sid := range cap.SourceIDs {
			if _, ok := seenSource[sid]; !ok {
				return FieldError(CodeInvalidInput, "source_ids", "capability for %s references unknown source_id %q", cap.Broker, sid)
			}
		}
	}
	return nil
}

// PolicyScope defines where a PolicyVersion applies.
type PolicyScope struct {
	Jurisdiction string     `json:"jurisdiction"` // IN
	Exchanges    []Exchange `json:"exchanges"`
	Segments     []Segment  `json:"segments"`
	Brokers      []Broker   `json:"brokers"`
	Modes        []Mode     `json:"modes"`
}

// RatePolicySpec defines a shared rate window enforced by the compliance engine.
type RatePolicySpec struct {
	WindowName                string        `json:"window_name"`
	WindowDurationMS          int64         `json:"window_duration_ms"`
	PerAccountLimitOps        int           `json:"per_account_limit_ops"`
	CrossBrokerEntityLimitOps int           `json:"cross_broker_entity_limit_ops"`
	SharedActions             []OrderAction `json:"shared_actions"`
	RequireAlgoRegAboveOps    *int          `json:"require_algo_reg_above_ops,omitempty"`
}

// PolicyRules encodes the typed SEBI/exchange/broker retail algo compliance rules.
type PolicyRules struct {
	AllowedExchanges              []Exchange       `json:"allowed_exchanges"`
	AllowedSegments               []Segment        `json:"allowed_segments"`
	AllowedOrderTypes             []OrderType      `json:"allowed_order_types"`
	AllowedDerivativesSymbols     []string         `json:"allowed_derivatives_symbols,omitempty"`
	RequireActiveAuth             bool             `json:"require_active_auth"`
	RequireDailyAuthRefresh       bool             `json:"require_daily_auth_refresh"`
	RequireWriteScope             bool             `json:"require_write_scope"`
	RequireStaticIP               bool             `json:"require_static_ip"`
	RequireStaticIPVerified       bool             `json:"require_static_ip_verified"`
	RequireAlgoTag                bool             `json:"require_algo_tag"`
	RequireAlgoRegistrationForAll bool             `json:"require_algo_registration_for_all"`
	RequireAlgoRegForCategories   []AlgoCategory   `json:"require_algo_reg_for_categories"`
	MaxSingleOrderNotionalPaise   *Paise           `json:"max_single_order_notional_paise,omitempty"`
	EnforceTickAndLotValidation   bool             `json:"enforce_tick_and_lot_validation"`
	MaxInputStalenessSeconds      int64            `json:"max_input_staleness_seconds"`
	DenyLiveReadOnlyWrites        bool             `json:"deny_live_read_only_writes"`
	DenyUnsupportedBrokerSandbox  bool             `json:"deny_unsupported_broker_sandbox"`
	EnforceISTSessionWindow       bool             `json:"enforce_ist_session_window"`
	ISTSessionStartHHMM           string           `json:"ist_session_start_hhmm,omitempty"` // e.g. "09:15"
	ISTSessionEndHHMM             string           `json:"ist_session_end_hhmm,omitempty"`   // e.g. "15:30"
	RateWindows                   []RatePolicySpec `json:"rate_windows"`
}

// PolicyVersion is a versioned, effective-dated policy bundle.
type PolicyVersion struct {
	SchemaVersion  string      `json:"schema_version"`
	ID             string      `json:"id"`
	Version        string      `json:"version"`
	SourceURL      string      `json:"source_url"`
	SourceIDs      []string    `json:"source_ids"`
	EffectiveFrom  time.Time   `json:"effective_from"`
	EffectiveUntil *time.Time  `json:"effective_until,omitempty"`
	PublishedAt    time.Time   `json:"published_at"`
	Scope          PolicyScope `json:"scope"`
	Rules          PolicyRules `json:"rules"`
	Reviewer       string      `json:"reviewer,omitempty"`
	ApprovedAt     *time.Time  `json:"approved_at,omitempty"`
	SignatureHex   string      `json:"signature_hex,omitempty"`
	Notes          string      `json:"notes,omitempty"`
}

// CanonicalDigest computes a deterministic SHA-256 hash of the policy content
// (excluding signature_hex) so decisions and reviews can bind to an immutable digest.
func (p PolicyVersion) CanonicalDigest() (string, error) {
	clone := p
	clone.SignatureHex = ""
	b, err := json.Marshal(clone)
	if err != nil {
		return "", WrapError(CodeInvalidInput, err, "marshal policy for digest")
	}
	return StableDigest(b), nil
}

func (p PolicyVersion) Validate() error {
	switch {
	case p.SchemaVersion != SchemaPolicyVersion:
		return FieldError(CodeInvalidInput, "schema_version", "unsupported policy schema %q", p.SchemaVersion)
	case !idTokenRE.MatchString(p.ID):
		return FieldError(CodeInvalidInput, "id", "invalid policy id %q", p.ID)
	case strings.TrimSpace(p.Version) == "":
		return FieldError(CodeInvalidInput, "version", "version is required")
	case !strings.HasPrefix(p.SourceURL, "https://"):
		return FieldError(CodeInvalidInput, "source_url", "source_url must start with https://")
	case len(p.SourceIDs) == 0:
		return FieldError(CodeInvalidInput, "source_ids", "at least one source_id is required")
	case p.EffectiveFrom.IsZero():
		return FieldError(CodeInvalidInput, "effective_from", "effective_from is required")
	case p.PublishedAt.IsZero():
		return FieldError(CodeInvalidInput, "published_at", "published_at is required")
	case p.EffectiveUntil != nil && !p.EffectiveUntil.After(p.EffectiveFrom):
		return FieldError(CodeInvalidInput, "effective_until", "effective_until must be after effective_from")
	case len(p.Scope.Brokers) == 0 || len(p.Scope.Modes) == 0:
		return FieldError(CodeInvalidInput, "scope", "scope must define brokers and modes")
	case len(p.Rules.RateWindows) == 0:
		return FieldError(CodeInvalidInput, "rules.rate_windows", "at least one rate window is required")
	}
	for _, rw := range p.Rules.RateWindows {
		if strings.TrimSpace(rw.WindowName) == "" {
			return FieldError(CodeInvalidInput, "rules.rate_windows.window_name", "window_name is required")
		}
		if rw.WindowDurationMS <= 0 {
			return FieldError(CodeInvalidInput, "rules.rate_windows.window_duration_ms", "window_duration_ms must be positive")
		}
		if rw.PerAccountLimitOps <= 0 || rw.CrossBrokerEntityLimitOps <= 0 {
			return FieldError(CodeInvalidInput, "rules.rate_windows", "per_account_limit_ops and cross_broker_entity_limit_ops must be positive")
		}
		if len(rw.SharedActions) == 0 {
			return FieldError(CodeInvalidInput, "rules.rate_windows.shared_actions", "shared_actions must not be empty")
		}
		for _, act := range rw.SharedActions {
			if !act.Valid() {
				return FieldError(CodeInvalidInput, "rules.rate_windows.shared_actions", "invalid action %q", act)
			}
		}
	}
	return nil
}

// AuthContext models the authentication evidence provided by Broker Authentication Gateway
// (or its versioned fixture adapter). Raw tokens or client IDs are never carried here.
type AuthContext struct {
	SchemaVersion      string     `json:"schema_version"`
	TokenID            string     `json:"token_id"`
	AccountRefID       string     `json:"account_ref_id"`
	Broker             Broker     `json:"broker"`
	Mode               Mode       `json:"mode"`
	Status             string     `json:"status"` // active | expired | revoked | unknown
	Scopes             []string   `json:"scopes"`
	IssuedAt           time.Time  `json:"issued_at"`
	ExpiresAt          *time.Time `json:"expires_at"` // nil means unknown -> fail closed
	DailyLoginVerified TriState   `json:"daily_login_verified"`
	RegisteredStaticIP string     `json:"registered_static_ip,omitempty"`
}

// InstrumentSpec models instrument metadata from NSE-BSE Instrument Master Service
// (or its versioned fixture adapter).
type InstrumentSpec struct {
	SchemaVersion string   `json:"schema_version"`
	InstrumentID  string   `json:"instrument_id"`
	Exchange      Exchange `json:"exchange"`
	Segment       Segment  `json:"segment"`
	Symbol        string   `json:"symbol"`
	Series        string   `json:"series"`
	ISIN          string   `json:"isin,omitempty"`
	TickSizePaise Paise    `json:"tick_size_paise"`
	LotUnits      int64    `json:"lot_units"`
	Active        TriState `json:"active"`
	EffectiveDate string   `json:"effective_date"`
}

// OrderContext is the canonical input to the compliance engine for an order proposal.
type OrderContext struct {
	SchemaVersion      string          `json:"schema_version"`
	ID                 string          `json:"id"`
	CorrelationID      string          `json:"correlation_id"`
	Mode               Mode            `json:"mode"`
	Broker             Broker          `json:"broker"`
	AccountRefID       string          `json:"account_ref_id"`
	InvestorEntityID   string          `json:"investor_entity_id"`
	Action             OrderAction     `json:"action"`
	Exchange           Exchange        `json:"exchange"`
	Segment            Segment         `json:"segment"`
	InstrumentID       string          `json:"instrument_id"`
	Symbol             string          `json:"symbol"`
	OrderType          OrderType       `json:"order_type"`
	Product            ProductType     `json:"product"`
	Quantity           int64           `json:"quantity"`
	PricePaise         *Paise          `json:"price_paise,omitempty"` // nil for MARKET or unknown
	EstimatedNotionalP *Paise          `json:"estimated_notional_paise,omitempty"`
	AlgoTag            string          `json:"algo_tag,omitempty"`
	AlgoRegistrationID string          `json:"algo_registration_id,omitempty"`
	AlgoCategory       AlgoCategory    `json:"algo_category"`
	SourceIP           string          `json:"source_ip,omitempty"`
	StaticIPVerified   TriState        `json:"static_ip_verified"`
	Auth               *AuthContext    `json:"auth,omitempty"`
	Instrument         *InstrumentSpec `json:"instrument,omitempty"`
	ObservedAt         time.Time       `json:"observed_at"`
	IngestedAt         time.Time       `json:"ingested_at"`
	PolicyIDOverride   string          `json:"policy_id_override,omitempty"`
}

// Validate enforces structural and boundary invariants before policy evaluation.
func (o OrderContext) Validate() error {
	switch {
	case o.SchemaVersion != SchemaOrderContext:
		return FieldError(CodeInvalidInput, "schema_version", "unsupported order_context schema %q", o.SchemaVersion)
	case !idTokenRE.MatchString(o.ID):
		return FieldError(CodeInvalidInput, "id", "invalid order id %q", o.ID)
	case !idTokenRE.MatchString(o.CorrelationID):
		return FieldError(CodeInvalidInput, "correlation_id", "invalid correlation_id %q", o.CorrelationID)
	case !o.Mode.Valid():
		return FieldError(CodeInvalidInput, "mode", "unknown mode %q", o.Mode)
	case !o.Broker.Valid():
		return FieldError(CodeInvalidInput, "broker", "unknown broker %q", o.Broker)
	case !idTokenRE.MatchString(o.AccountRefID):
		return FieldError(CodeInvalidInput, "account_ref_id", "invalid account_ref_id %q", o.AccountRefID)
	case !idTokenRE.MatchString(o.InvestorEntityID):
		return FieldError(CodeInvalidInput, "investor_entity_id", "invalid investor_entity_id %q", o.InvestorEntityID)
	case !o.Action.Valid():
		return FieldError(CodeInvalidInput, "action", "unknown action %q", o.Action)
	case !o.Exchange.Valid():
		return FieldError(CodeInvalidInput, "exchange", "unsupported exchange %q", o.Exchange)
	case !o.Segment.Valid():
		return FieldError(CodeInvalidInput, "segment", "unsupported segment %q", o.Segment)
	case !idTokenRE.MatchString(o.InstrumentID):
		return FieldError(CodeInvalidInput, "instrument_id", "invalid instrument_id %q", o.InstrumentID)
	case !symbolNameRE.MatchString(o.Symbol):
		return FieldError(CodeInvalidInput, "symbol", "invalid symbol %q", o.Symbol)
	case !o.OrderType.Valid():
		return FieldError(CodeInvalidInput, "order_type", "unsupported order_type %q", o.OrderType)
	case !o.Product.Valid():
		return FieldError(CodeInvalidInput, "product", "unsupported product %q", o.Product)
	case o.Quantity <= 0:
		return FieldError(CodeInvalidInput, "quantity", "quantity must be positive")
	case !o.AlgoCategory.Valid():
		return FieldError(CodeInvalidInput, "algo_category", "invalid algo_category %q", o.AlgoCategory)
	case !o.StaticIPVerified.Valid():
		return FieldError(CodeInvalidInput, "static_ip_verified", "invalid static_ip_verified %q", o.StaticIPVerified)
	case o.ObservedAt.IsZero() || o.IngestedAt.IsZero():
		return FieldError(CodeInvalidInput, "observed_at", "observed_at and ingested_at are required")
	}
	if o.OrderType == OrderTypeLimit || o.OrderType == OrderTypeSL {
		if o.PricePaise == nil || *o.PricePaise <= 0 {
			return FieldError(CodeInvalidInput, "price_paise", "positive price_paise is required for %s orders", o.OrderType)
		}
	} else if o.PricePaise != nil && *o.PricePaise < 0 {
		return FieldError(CodeInvalidInput, "price_paise", "price_paise cannot be negative")
	}
	if o.SourceIP != "" {
		if _, err := netip.ParseAddr(o.SourceIP); err != nil {
			return FieldError(CodeInvalidInput, "source_ip", "invalid IP address %q", o.SourceIP)
		}
	}
	if o.Auth != nil {
		if o.Auth.SchemaVersion != "" && o.Auth.SchemaVersion != SchemaAuthFixture {
			return FieldError(CodeInvalidInput, "auth.schema_version", "unsupported auth schema %q", o.Auth.SchemaVersion)
		}
		if o.Auth.DailyLoginVerified != "" && !o.Auth.DailyLoginVerified.Valid() {
			return FieldError(CodeInvalidInput, "auth.daily_login_verified", "invalid daily_login_verified %q", o.Auth.DailyLoginVerified)
		}
	}
	return nil
}

// EffectiveNotionalPaise returns exact order notional in paise if computable,
// or nil when price is unknown (e.g. MARKET order without estimated notional).
func (o OrderContext) EffectiveNotionalPaise() *Paise {
	if o.PricePaise != nil && *o.PricePaise > 0 {
		v := Paise(int64(*o.PricePaise) * o.Quantity)
		return &v
	}
	if o.EstimatedNotionalP != nil && *o.EstimatedNotionalP > 0 {
		v := *o.EstimatedNotionalP
		return &v
	}
	return nil
}

// RateWindow reports the atomic state of a rate-limiting bucket.
type RateWindow struct {
	SchemaVersion    string        `json:"schema_version"`
	ID               string        `json:"id"`
	WindowName       string        `json:"window_name"`
	ScopeType        string        `json:"scope_type"` // per_account | cross_broker_entity
	ScopeKeyHash     string        `json:"scope_key_hash"`
	WindowDurationMS int64         `json:"window_duration_ms"`
	LimitOps         int           `json:"limit_ops"`
	UsedOps          int           `json:"used_ops"`
	RemainingOps     int           `json:"remaining_ops"`
	SharedActions    []OrderAction `json:"shared_actions"`
	WindowStartUTC   time.Time     `json:"window_start_utc"`
	WindowEndUTC     time.Time     `json:"window_end_utc"`
	Exceeded         bool          `json:"exceeded"`
}

// CheckResult records the outcome of a single policy check.
type CheckResult struct {
	RuleID    string    `json:"rule_id"`
	Passed    bool      `json:"passed"`
	Code      ErrorCode `json:"code,omitempty"`
	Message   string    `json:"message"`
	SourceIDs []string  `json:"source_ids,omitempty"`
}

// SandboxDispatchResult records the result of forwarding an approved order to
// a sandbox or paper execution adapter (never live).
type SandboxDispatchResult struct {
	Attempted      bool      `json:"attempted"`
	Accepted       bool      `json:"accepted"`
	Mode           Mode      `json:"mode"`
	Broker         Broker    `json:"broker"`
	AdapterName    string    `json:"adapter_name"`
	SandboxOrderID string    `json:"sandbox_order_id,omitempty"`
	ErrorCode      ErrorCode `json:"error_code,omitempty"`
	Message        string    `json:"message"`
	DispatchedAt   time.Time `json:"dispatched_at"`
}

// ComplianceDecision is the complete, auditable decision returned for an OrderContext.
type ComplianceDecision struct {
	SchemaVersion   string                 `json:"schema_version"`
	DecisionID      string                 `json:"decision_id"`
	CorrelationID   string                 `json:"correlation_id"`
	OrderID         string                 `json:"order_id"`
	Mode            Mode                   `json:"mode"`
	Broker          Broker                 `json:"broker"`
	Action          OrderAction            `json:"action"`
	Verdict         Verdict                `json:"verdict"`
	PolicyVersionID string                 `json:"policy_version_id,omitempty"`
	PolicyDigest    string                 `json:"policy_digest,omitempty"`
	EvaluatedAtUTC  time.Time              `json:"evaluated_at_utc"`
	EvaluatedAtIST  string                 `json:"evaluated_at_ist"`
	Checks          []CheckResult          `json:"checks"`
	ErrorCodes      []ErrorCode            `json:"error_codes,omitempty"`
	RateWindows     []RateWindow           `json:"rate_windows,omitempty"`
	SandboxDispatch *SandboxDispatchResult `json:"sandbox_dispatch,omitempty"`
	AuditRecordID   string                 `json:"audit_record_id,omitempty"`
	AuditHash       string                 `json:"audit_hash,omitempty"`
	Redacted        bool                   `json:"redacted"`
}

// HasErrorCode reports whether the decision failed with a specific ErrorCode.
func (d ComplianceDecision) HasErrorCode(code ErrorCode) bool {
	return slices.Contains(d.ErrorCodes, code)
}

// AuditRecord is an immutable, hash-chained decision or control-plane log entry.
type AuditRecord struct {
	SchemaVersion   string      `json:"schema_version"`
	Sequence        int64       `json:"sequence"`
	RecordID        string      `json:"record_id"`
	TimestampUTC    time.Time   `json:"timestamp_utc"`
	CorrelationID   string      `json:"correlation_id"`
	EventType       string      `json:"event_type"` // compliance_decision | kill_switch_change | policy_review
	Mode            Mode        `json:"mode"`
	Broker          Broker      `json:"broker,omitempty"`
	Action          OrderAction `json:"action,omitempty"`
	AccountHash     string      `json:"account_hash,omitempty"`
	EntityHash      string      `json:"entity_hash,omitempty"`
	PolicyVersionID string      `json:"policy_version_id,omitempty"`
	PolicyDigest    string      `json:"policy_digest,omitempty"`
	Verdict         Verdict     `json:"verdict,omitempty"`
	ErrorCodes      []ErrorCode `json:"error_codes,omitempty"`
	Summary         string      `json:"summary"`
	PrevHash        string      `json:"prev_hash"`
	RecordHash      string      `json:"record_hash"`
}

// KillSwitchState represents the active halt status blocking order submissions.
type KillSwitchState struct {
	SchemaVersion   string    `json:"schema_version"`
	GlobalActive    bool      `json:"global_active"`
	Reason          string    `json:"reason,omitempty"`
	ActivatedBy     string    `json:"activated_by,omitempty"`
	UpdatedAtUTC    time.Time `json:"updated_at_utc"`
	BlockedBrokers  []Broker  `json:"blocked_brokers,omitempty"`
	BlockedAccounts []string  `json:"blocked_accounts,omitempty"` // hashed or opaque account_ref_id
	BlockedAlgos    []string  `json:"blocked_algos,omitempty"`
}

// PolicyChangeItem captures one structured diff between two PolicyVersion bundles.
type PolicyChangeItem struct {
	Path      string `json:"path"`
	Change    string `json:"change"`   // added | removed | modified
	Severity  string `json:"severity"` // high | medium | low
	OldValue  any    `json:"old_value,omitempty"`
	NewValue  any    `json:"new_value,omitempty"`
	Rationale string `json:"rationale"`
}

// PolicyReviewReport is produced by the M5 policy change review tool.
type PolicyReviewReport struct {
	SchemaVersion             string             `json:"schema_version"`
	ReviewID                  string             `json:"review_id"`
	GeneratedAtUTC            time.Time          `json:"generated_at_utc"`
	BaselinePolicyID          string             `json:"baseline_policy_id"`
	BaselineDigest            string             `json:"baseline_digest"`
	CandidatePolicyID         string             `json:"candidate_policy_id"`
	CandidateDigest           string             `json:"candidate_digest"`
	RequiresComplianceSignoff bool               `json:"requires_compliance_signoff"`
	HighestSeverity           string             `json:"highest_severity"` // none | low | medium | high
	Changes                   []PolicyChangeItem `json:"changes"`
	Summary                   string             `json:"summary"`
}

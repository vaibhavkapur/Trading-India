package domain

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Schema version constants for every published data contract.
const (
	SchemaSourceRegister     = "sace.source_register/v1"
	SchemaSourceRecord       = "sace.source_record/v1"
	SchemaCapabilityMatrix   = "sace.broker_capability_matrix/v1"
	SchemaPolicyVersion      = "sace.policy_version/v1"
	SchemaOrderContext       = "sace.order_context/v1"
	SchemaRateWindow         = "sace.rate_window/v1"
	SchemaComplianceDecision = "sace.compliance_decision/v1"
	SchemaAuditRecord        = "sace.audit_record/v1"
	SchemaPolicyReview       = "sace.policy_review/v1"
	SchemaKillSwitchState    = "sace.kill_switch_state/v1"
	SchemaAuthFixture        = "bag.token_metadata/v1"
	SchemaInstrumentFixture  = "ims.instrument/v1"
)

// IST is Asia/Kolkata (UTC+05:30). Persisted timestamps stay in UTC;
// IST is used for Indian exchange session presentation and rules.
var IST = time.FixedZone("Asia/Kolkata", 5*3600+30*60)

// FormatIST formats a timestamp in Asia/Kolkata ISO-8601 format.
func FormatIST(t time.Time) string {
	return t.In(IST).Format(time.RFC3339)
}

// Mode is the execution mode shared across the trading-india repository.
// There is deliberately NO live execution mode.
type Mode string

const (
	ModeFixture      Mode = "fixture"
	ModePaper        Mode = "paper"
	ModeSandbox      Mode = "sandbox"
	ModeLiveReadOnly Mode = "live_read_only"
)

func ValidModes() []Mode {
	return []Mode{ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly}
}

func (m Mode) Valid() bool { return slices.Contains(ValidModes(), m) }

func (m Mode) Offline() bool { return m == ModeFixture || m == ModePaper }

func ParseMode(s string) (Mode, error) {
	m := Mode(strings.ToLower(strings.TrimSpace(s)))
	if !m.Valid() {
		return "", FieldError(CodeInvalidInput, "mode", "unsupported mode %q (allowed: fixture, paper, sandbox, live_read_only)", s)
	}
	return m, nil
}

// Broker identifies a modeled Indian brokerage ecosystem.
type Broker string

const (
	BrokerZerodha Broker = "zerodha"
	BrokerUpstox  Broker = "upstox"
	BrokerGroww   Broker = "groww"
	BrokerDhan    Broker = "dhan"
)

func ValidBrokers() []Broker {
	return []Broker{BrokerZerodha, BrokerUpstox, BrokerGroww, BrokerDhan}
}

func (b Broker) Valid() bool { return slices.Contains(ValidBrokers(), b) }

func ParseBroker(s string) (Broker, error) {
	b := Broker(strings.ToLower(strings.TrimSpace(s)))
	if !b.Valid() {
		return "", FieldError(CodeInvalidInput, "broker", "unknown broker %q", s)
	}
	return b, nil
}

// Exchange identifies an Indian stock exchange covered by the prototype.
type Exchange string

const (
	ExchangeNSE Exchange = "NSE"
	ExchangeBSE Exchange = "BSE"
)

func (e Exchange) Valid() bool { return e == ExchangeNSE || e == ExchangeBSE }

// Segment identifies the trading segment (cash equities first, F&O explicitly gated).
type Segment string

const (
	SegmentCASH Segment = "CASH"
	SegmentFUT  Segment = "FUT"
	SegmentOPT  Segment = "OPT"
)

func (s Segment) Valid() bool { return s == SegmentCASH || s == SegmentFUT || s == SegmentOPT }

// OrderAction models order lifecycle mutations that share rate budgets.
type OrderAction string

const (
	ActionPlace  OrderAction = "place"
	ActionModify OrderAction = "modify"
	ActionCancel OrderAction = "cancel"
)

func ValidActions() []OrderAction {
	return []OrderAction{ActionPlace, ActionModify, ActionCancel}
}

func (a OrderAction) Valid() bool { return slices.Contains(ValidActions(), a) }

// OrderType models supported order pricing modes.
type OrderType string

const (
	OrderTypeLimit  OrderType = "LIMIT"
	OrderTypeMarket OrderType = "MARKET"
	OrderTypeSL     OrderType = "SL"
	OrderTypeSLM    OrderType = "SLM"
)

func (o OrderType) Valid() bool {
	return o == OrderTypeLimit || o == OrderTypeMarket || o == OrderTypeSL || o == OrderTypeSLM
}

// ProductType models Indian brokerage product types.
type ProductType string

const (
	ProductCNC  ProductType = "CNC"
	ProductMIS  ProductType = "MIS"
	ProductNRML ProductType = "NRML"
)

func (p ProductType) Valid() bool {
	return p == ProductCNC || p == ProductMIS || p == ProductNRML
}

// AlgoCategory models SEBI retail algo categories (Feb 2025 circular).
type AlgoCategory string

const (
	AlgoCategoryAPIRetail AlgoCategory = "api_retail"
	AlgoCategoryWhiteBox  AlgoCategory = "white_box"
	AlgoCategoryBlackBox  AlgoCategory = "black_box"
	AlgoCategoryManual    AlgoCategory = "manual"
	AlgoCategoryUnknown   AlgoCategory = "unknown"
)

func (c AlgoCategory) Valid() bool {
	switch c {
	case AlgoCategoryAPIRetail, AlgoCategoryWhiteBox, AlgoCategoryBlackBox, AlgoCategoryManual, AlgoCategoryUnknown:
		return true
	default:
		return false
	}
}

// TriState represents a boolean capability or verification status that may be
// explicitly unknown rather than coerced to false.
type TriState string

const (
	TriTrue    TriState = "true"
	TriFalse   TriState = "false"
	TriUnknown TriState = "unknown"
)

func (t TriState) Valid() bool {
	return t == TriTrue || t == TriFalse || t == TriUnknown
}

// Verdict is the compliance evaluation outcome.
type Verdict string

const (
	VerdictAllow Verdict = "ALLOW"
	VerdictDeny  Verdict = "DENY"
)

// Paise represents an exact fixed-point INR amount (1 INR = 100 paise).
// Using int64 avoids floating-point rounding bugs; missing values use *Paise.
type Paise int64

var decimalINRRE = regexp.MustCompile(`^[0-9]{1,12}(\.[0-9]{1,2})?$`)

// ParseINRToPaise parses a positive or zero INR decimal string (up to 2 decimal places)
// into exact fixed-point Paise without floating-point arithmetic.
func ParseINRToPaise(s string) (Paise, error) {
	s = strings.TrimSpace(s)
	if !decimalINRRE.MatchString(s) {
		return 0, FieldError(CodeInvalidInput, "amount_inr", "invalid INR decimal %q (expect non-negative up to 2 decimals)", s)
	}
	wholeStr, fracStr, hasDot := strings.Cut(s, ".")
	whole, err := strconv.ParseInt(wholeStr, 10, 64)
	if err != nil {
		return 0, FieldError(CodeInvalidInput, "amount_inr", "amount overflow %q", s)
	}
	var frac int64
	if hasDot {
		if len(fracStr) == 1 {
			fracStr += "0"
		}
		frac, err = strconv.ParseInt(fracStr, 10, 64)
		if err != nil {
			return 0, FieldError(CodeInvalidInput, "amount_inr", "invalid paise fraction %q", s)
		}
	}
	return Paise(whole*100 + frac), nil
}

// FormatINR formats fixed-point paise as an exact decimal INR string (e.g. "2450.50").
func (p Paise) FormatINR() string {
	sign := ""
	v := int64(p)
	if v < 0 {
		sign = "-"
		v = -v
	}
	return fmt.Sprintf("%s%d.%02d", sign, v/100, v%100)
}

// StableDigest returns the lowercase hex SHA-256 digest of data.
func StableDigest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// StableID derives a deterministic prefixed ID from a namespace and parts.
func StableID(prefix string, parts ...string) string {
	h := sha256.New()
	h.Write([]byte(prefix))
	for _, p := range parts {
		h.Write([]byte{0})
		h.Write([]byte(p))
	}
	return prefix + "_" + hex.EncodeToString(h.Sum(nil)[:10])
}

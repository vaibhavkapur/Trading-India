// Package policy is the deterministic pre-trade gate: a versioned bundle, a
// charge schedule and a pure evaluation function.
package policy

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

// Limits are per-order and per-day risk bounds. Money is in paise.
type Limits struct {
	MaxOrderQuantity         int64 `json:"max_order_quantity"`
	MaxOrderNotionalPaise    int64 `json:"max_order_notional_paise"`
	MaxDailyNotionalPaise    int64 `json:"max_daily_notional_paise"`
	MaxPositionNotionalPaise int64 `json:"max_position_notional_paise"`
	MaxLimitDeviationBps     int64 `json:"max_limit_deviation_bps"`
	MaxReferenceDriftBps     int64 `json:"max_reference_drift_bps"`
	MaxChargesBps            int64 `json:"max_charges_bps"`
}

// Freshness bounds how old inputs and authorisations may be.
type Freshness struct {
	MaxQuoteAgeMs         int64 `json:"max_quote_age_ms"`
	MaxClockSkewMs        int64 `json:"max_clock_skew_ms"`
	MaxProposalTTLSeconds int64 `json:"max_proposal_ttl_seconds"`
	ApprovalTTLSeconds    int64 `json:"approval_ttl_seconds"`
}

// Session describes when orders may be sent. Rules are configuration, not
// code, so they can be effective-dated and corrected without a release.
type Session struct {
	Timezone string   `json:"timezone"`
	Open     string   `json:"open"`
	Close    string   `json:"close"`
	Weekdays []int    `json:"weekdays"` // ISO: 1 = Monday ... 7 = Sunday
	Holidays []string `json:"holidays"` // local dates, YYYY-MM-DD
	Note     string   `json:"note"`
	Verified bool     `json:"verified"`
}

// Compliance holds the prototype retail-algo controls and their provenance.
type Compliance struct {
	Regime               string   `json:"regime"`
	SourceURLs           []string `json:"source_urls"`
	EffectiveFrom        *string  `json:"effective_from"`
	Verified             bool     `json:"verified"`
	RequireHumanApproval bool     `json:"require_human_approval"`
	RequireAgentIdentity bool     `json:"require_agent_identity"`
	MaxOrdersPerSecond   int64    `json:"max_orders_per_second"`
	MaxOrdersPerMinute   int64    `json:"max_orders_per_minute"`
	Note                 string   `json:"note"`
}

// Bundle is one immutable policy version.
type Bundle struct {
	SchemaVersion          string     `json:"schema_version"`
	PolicyID               string     `json:"policy_id"`
	Version                string     `json:"version"`
	Description            string     `json:"description"`
	AllowedModes           []string   `json:"allowed_modes"`
	AllowedExchanges       []string   `json:"allowed_exchanges"`
	AllowedSegments        []string   `json:"allowed_segments"`
	AllowedProducts        []string   `json:"allowed_products"`
	AllowedOrderTypes      []string   `json:"allowed_order_types"`
	AllowedValidities      []string   `json:"allowed_validities"`
	AllowShortSell         bool       `json:"allow_short_sell"`
	Limits                 Limits     `json:"limits"`
	Freshness              Freshness  `json:"freshness"`
	Session                Session    `json:"session"`
	Compliance             Compliance `json:"compliance"`
	DuplicateWindowSeconds int64      `json:"duplicate_window_seconds"`

	// Hash fingerprints the bundle's content. It is derived, never read from disk.
	Hash string `json:"-"`
	loc  *time.Location
}

func decodeStrict(raw []byte, v any) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return err
	}
	if dec.More() {
		return errors.New("unexpected trailing data")
	}
	return nil
}

// LoadBundle reads, validates and fingerprints a policy file. Unknown fields
// are rejected so a misspelt limit can never silently disable a check.
func LoadBundle(path string) (*Bundle, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read policy: %w", err)
	}
	return ParseBundle(raw)
}

// ParseBundle is LoadBundle for bytes already in memory.
func ParseBundle(raw []byte) (*Bundle, error) {
	var b Bundle
	if err := decodeStrict(raw, &b); err != nil {
		return nil, fmt.Errorf("parse policy: %w", err)
	}
	if err := b.finish(); err != nil {
		return nil, err
	}
	return &b, nil
}

func (b *Bundle) finish() error {
	if b.SchemaVersion != contract.SchemaVersion {
		return fmt.Errorf("policy schema_version %q is not supported", b.SchemaVersion)
	}
	if b.PolicyID == "" || b.Version == "" {
		return errors.New("policy_id and version are required")
	}
	lists := map[string][]string{
		"allowed_modes": b.AllowedModes, "allowed_exchanges": b.AllowedExchanges,
		"allowed_segments": b.AllowedSegments, "allowed_products": b.AllowedProducts,
		"allowed_order_types": b.AllowedOrderTypes, "allowed_validities": b.AllowedValidities,
	}
	for name, list := range lists {
		if len(list) == 0 {
			return fmt.Errorf("policy %s must not be empty", name)
		}
	}
	for _, m := range b.AllowedModes {
		if m != contract.ModeFixture && m != contract.ModePaper && m != contract.ModeSandbox {
			return fmt.Errorf("policy allowed_modes may not include %q: no live execution mode exists", m)
		}
	}
	positive := map[string]int64{
		"limits.max_order_quantity":          b.Limits.MaxOrderQuantity,
		"limits.max_order_notional_paise":    b.Limits.MaxOrderNotionalPaise,
		"limits.max_daily_notional_paise":    b.Limits.MaxDailyNotionalPaise,
		"limits.max_position_notional_paise": b.Limits.MaxPositionNotionalPaise,
		"limits.max_limit_deviation_bps":     b.Limits.MaxLimitDeviationBps,
		"limits.max_reference_drift_bps":     b.Limits.MaxReferenceDriftBps,
		"limits.max_charges_bps":             b.Limits.MaxChargesBps,
		"freshness.max_quote_age_ms":         b.Freshness.MaxQuoteAgeMs,
		"freshness.max_clock_skew_ms":        b.Freshness.MaxClockSkewMs,
		"freshness.max_proposal_ttl_seconds": b.Freshness.MaxProposalTTLSeconds,
		"freshness.approval_ttl_seconds":     b.Freshness.ApprovalTTLSeconds,
		"compliance.max_orders_per_second":   b.Compliance.MaxOrdersPerSecond,
		"compliance.max_orders_per_minute":   b.Compliance.MaxOrdersPerMinute,
		"duplicate_window_seconds":           b.DuplicateWindowSeconds,
	}
	for name, v := range positive {
		if v <= 0 {
			return fmt.Errorf("policy %s must be positive", name)
		}
	}
	if !b.Compliance.RequireHumanApproval {
		return errors.New("policy compliance.require_human_approval must be true: this gate has no unattended mode")
	}
	loc, err := loadLocation(b.Session.Timezone)
	if err != nil {
		return err
	}
	b.loc = loc
	if _, err := parseClock(b.Session.Open); err != nil {
		return fmt.Errorf("policy session.open: %w", err)
	}
	if _, err := parseClock(b.Session.Close); err != nil {
		return fmt.Errorf("policy session.close: %w", err)
	}
	for _, d := range b.Session.Weekdays {
		if d < 1 || d > 7 {
			return fmt.Errorf("policy session.weekdays: %d is not an ISO weekday", d)
		}
	}
	for _, h := range b.Session.Holidays {
		if _, err := time.Parse("2006-01-02", h); err != nil {
			return fmt.Errorf("policy session.holidays: %q is not YYYY-MM-DD", h)
		}
	}
	canonical, err := contract.MarshalJSON(b)
	if err != nil {
		return err
	}
	b.Hash = contract.Digest(canonical)
	return nil
}

// Location is the session timezone.
func (b *Bundle) Location() *time.Location { return b.loc }

func loadLocation(name string) (*time.Location, error) {
	if loc, err := time.LoadLocation(name); err == nil {
		return loc, nil
	}
	// India has no daylight saving, so a fixed offset is exact when the host
	// has no timezone database.
	if name == "Asia/Kolkata" {
		return time.FixedZone("IST", 5*3600+30*60), nil
	}
	return nil, fmt.Errorf("policy session.timezone %q cannot be loaded", name)
}

func parseClock(s string) (int, error) {
	t, err := time.Parse("15:04", s)
	if err != nil {
		return 0, fmt.Errorf("%q is not HH:MM", s)
	}
	return t.Hour()*60 + t.Minute(), nil
}

// SessionState reports whether the session is open at t, with a reason
// suitable for a check detail.
func (b *Bundle) SessionState(t time.Time) (bool, string) {
	local := t.In(b.loc)
	stamp := local.Format("Mon 2006-01-02 15:04 MST")
	date := local.Format("2006-01-02")
	for _, h := range b.Session.Holidays {
		if h == date {
			return false, stamp + " is a configured holiday"
		}
	}
	iso := int(local.Weekday())
	if iso == 0 {
		iso = 7
	}
	trading := false
	for _, d := range b.Session.Weekdays {
		if d == iso {
			trading = true
			break
		}
	}
	if !trading {
		return false, stamp + " is not a trading day"
	}
	open, _ := parseClock(b.Session.Open)
	closeAt, _ := parseClock(b.Session.Close)
	minute := local.Hour()*60 + local.Minute()
	if minute < open || minute >= closeAt {
		return false, fmt.Sprintf("%s is outside %s-%s", stamp, b.Session.Open, b.Session.Close)
	}
	return true, fmt.Sprintf("%s is within %s-%s", stamp, b.Session.Open, b.Session.Close)
}

// TradingDate is the local calendar date that daily limits accumulate over.
func (b *Bundle) TradingDate(t time.Time) string {
	return t.In(b.loc).Format("2006-01-02")
}

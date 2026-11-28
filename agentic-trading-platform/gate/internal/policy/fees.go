package policy

import (
	"errors"
	"fmt"
	"os"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

const rateScale = 10_000_000 // rate_e7 is parts per ten million

// FeeComponent is one charge line. An empty filter list matches everything.
type FeeComponent struct {
	Code      string   `json:"code"`
	Basis     string   `json:"basis"` // TURNOVER or COMPONENTS
	RateE7    int64    `json:"rate_e7"`
	CapPaise  *int64   `json:"cap_paise,omitempty"`
	Of        []string `json:"of,omitempty"`
	Exchanges []string `json:"exchanges,omitempty"`
	Products  []string `json:"products,omitempty"`
	Sides     []string `json:"sides,omitempty"`
}

// FeeSchedule is an effective-dated charge schedule.
type FeeSchedule struct {
	SchemaVersion string         `json:"schema_version"`
	ScheduleID    string         `json:"schedule_id"`
	Version       string         `json:"version"`
	Synthetic     bool           `json:"synthetic"`
	EffectiveFrom string         `json:"effective_from"`
	EffectiveTo   *string        `json:"effective_to"`
	Scope         FeeScope       `json:"scope"`
	Note          string         `json:"note"`
	Components    []FeeComponent `json:"components"`

	Hash string `json:"-"`
}

// FeeScope names what a schedule covers. Outside it the schedule says
// nothing, and an estimate is reported as unknown rather than as a partial sum.
type FeeScope struct {
	Exchanges []string `json:"exchanges"`
	Products  []string `json:"products"`
}

// LoadFeeSchedule reads and validates a schedule file.
func LoadFeeSchedule(path string) (*FeeSchedule, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read fee schedule: %w", err)
	}
	return ParseFeeSchedule(raw)
}

// ParseFeeSchedule is LoadFeeSchedule for bytes already in memory.
func ParseFeeSchedule(raw []byte) (*FeeSchedule, error) {
	var f FeeSchedule
	if err := decodeStrict(raw, &f); err != nil {
		return nil, fmt.Errorf("parse fee schedule: %w", err)
	}
	if f.SchemaVersion != contract.SchemaVersion {
		return nil, fmt.Errorf("fee schedule schema_version %q is not supported", f.SchemaVersion)
	}
	if f.ScheduleID == "" || f.Version == "" {
		return nil, errors.New("fee schedule_id and version are required")
	}
	if _, err := time.Parse("2006-01-02", f.EffectiveFrom); err != nil {
		return nil, fmt.Errorf("fee schedule effective_from: %q is not YYYY-MM-DD", f.EffectiveFrom)
	}
	if f.EffectiveTo != nil {
		if _, err := time.Parse("2006-01-02", *f.EffectiveTo); err != nil {
			return nil, fmt.Errorf("fee schedule effective_to: %q is not YYYY-MM-DD", *f.EffectiveTo)
		}
	}
	if len(f.Scope.Exchanges) == 0 || len(f.Scope.Products) == 0 {
		return nil, errors.New("fee schedule scope must name the exchanges and products it covers")
	}
	seen := map[string]bool{}
	for i, c := range f.Components {
		if c.Code == "" || c.RateE7 < 0 {
			return nil, fmt.Errorf("fee component %d needs a code and a non-negative rate", i)
		}
		switch c.Basis {
		case "TURNOVER":
		case "COMPONENTS":
			if len(c.Of) == 0 {
				return nil, fmt.Errorf("fee component %s: COMPONENTS basis needs 'of'", c.Code)
			}
			// A derived component may only reference lines defined before it.
			for _, ref := range c.Of {
				if !seen[ref] {
					return nil, fmt.Errorf("fee component %s references %s before it is defined", c.Code, ref)
				}
			}
		default:
			return nil, fmt.Errorf("fee component %s: unknown basis %q", c.Code, c.Basis)
		}
		if c.CapPaise != nil && *c.CapPaise < 0 {
			return nil, fmt.Errorf("fee component %s: cap must not be negative", c.Code)
		}
		seen[c.Code] = true
	}
	canonical, err := contract.MarshalJSON(&f)
	if err != nil {
		return nil, err
	}
	f.Hash = contract.Digest(canonical)
	return &f, nil
}

// EffectiveOn reports whether the schedule applies on a local date (YYYY-MM-DD).
// ISO dates compare correctly as strings.
func (f *FeeSchedule) EffectiveOn(date string) bool {
	if date < f.EffectiveFrom {
		return false
	}
	return f.EffectiveTo == nil || date <= *f.EffectiveTo
}

func matches(filter []string, v string) bool {
	if len(filter) == 0 {
		return true
	}
	for _, f := range filter {
		if f == v {
			return true
		}
	}
	return false
}

// Estimate computes charges for one order. It returns nil when the schedule
// is not effective on date, does not cover the exchange or product, or the
// arithmetic cannot be represented, so the caller can report charges as
// unknown instead of as zero.
func (f *FeeSchedule) Estimate(date, exchange, product, side string, turnoverPaise int64) *contract.ChargeEstimate {
	if f == nil || !f.EffectiveOn(date) || turnoverPaise < 0 {
		return nil
	}
	if !contains(f.Scope.Exchanges, exchange) || !contains(f.Scope.Products, product) {
		return nil
	}
	amounts := map[string]int64{}
	var order []string
	for _, c := range f.Components {
		if !matches(c.Exchanges, exchange) || !matches(c.Products, product) || !matches(c.Sides, side) {
			continue
		}
		basis := turnoverPaise
		if c.Basis == "COMPONENTS" {
			basis = 0
			for _, ref := range c.Of {
				sum, ok := contract.AddCheck(basis, amounts[ref])
				if !ok {
					return nil
				}
				basis = sum
			}
		}
		amount, ok := contract.MulDivHalfUp(basis, c.RateE7, rateScale)
		if !ok {
			return nil
		}
		if c.CapPaise != nil && amount > *c.CapPaise {
			amount = *c.CapPaise
		}
		if _, exists := amounts[c.Code]; !exists {
			order = append(order, c.Code)
		}
		sum, ok := contract.AddCheck(amounts[c.Code], amount)
		if !ok {
			return nil
		}
		amounts[c.Code] = sum
	}
	est := &contract.ChargeEstimate{
		Breakdown:       []contract.ChargeLine{},
		ScheduleID:      f.ScheduleID,
		ScheduleVersion: f.Version,
		Synthetic:       f.Synthetic,
	}
	for _, code := range order {
		est.Breakdown = append(est.Breakdown, contract.ChargeLine{Code: code, AmountPaise: amounts[code]})
		total, ok := contract.AddCheck(est.TotalPaise, amounts[code])
		if !ok {
			return nil
		}
		est.TotalPaise = total
	}
	return est
}

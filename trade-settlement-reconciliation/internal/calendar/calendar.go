package calendar

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/domain"
)

// HolidayType distinguishes full exchange holidays from clearing/settlement-only bank holidays.
type HolidayType string

const (
	HolidayTradingAndSettlement HolidayType = "TRADING_AND_SETTLEMENT"
	HolidaySettlementOnly       HolidayType = "SETTLEMENT_ONLY"
)

// Holiday represents a single holiday entry in a versioned NSE/BSE settlement calendar.
type Holiday struct {
	Date     string      `json:"date"` // YYYY-MM-DD in Asia/Kolkata
	Name     string      `json:"name"`
	Type     HolidayType `json:"type"`
	Exchange string      `json:"exchange"` // ALL, NSE, BSE
}

// SegmentRule defines the settlement cycle for a given market segment.
type SegmentRule struct {
	CycleName       string `json:"cycle_name"`       // e.g. T+1, T+0, T+1_GROSS
	OffsetDays      int    `json:"offset_days"`      // Settlement working days after trade date
	GrossSettlement bool   `json:"gross_settlement"` // True for T2T (no intraday buy/sell netting)
}

// SettlementCalendar is a versioned, effective-dated NSE/BSE settlement calendar.
type SettlementCalendar struct {
	SchemaVersion string                         `json:"schema_version"`
	Version       string                         `json:"calendar_version"`
	Timezone      string                         `json:"timezone"`
	EffectiveFrom string                         `json:"effective_from"`
	EffectiveTo   string                         `json:"effective_to"`
	Source        string                         `json:"source"`
	SegmentRules  map[domain.Segment]SegmentRule `json:"segment_rules"`
	Holidays      []Holiday                      `json:"holidays"`

	holidayByDate map[string]Holiday
}

// LoadFromFile reads and validates a versioned SettlementCalendar JSON file.
func LoadFromFile(path string) (*SettlementCalendar, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, domain.NewError(domain.ErrSourceUnavailable, fmt.Sprintf("unable to read settlement calendar %q: %v", path, err))
	}
	return Parse(raw)
}

// Parse decodes and validates a SettlementCalendar from JSON bytes.
func Parse(raw []byte) (*SettlementCalendar, error) {
	var cal SettlementCalendar
	if err := json.Unmarshal(raw, &cal); err != nil {
		return nil, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid settlement calendar JSON: %v", err))
	}
	if err := cal.Validate(); err != nil {
		return nil, err
	}
	return &cal, nil
}

// Validate checks schema, dates, segment rules, and builds the internal holiday lookup map.
func (c *SettlementCalendar) Validate() error {
	if c.SchemaVersion != domain.SchemaVersion {
		return domain.NewFieldError(domain.ErrInvalidInput, "schema_version", fmt.Sprintf("expected %s, got %q", domain.SchemaVersion, c.SchemaVersion))
	}
	if strings.TrimSpace(c.Version) == "" {
		return domain.NewFieldError(domain.ErrInvalidInput, "calendar_version", "calendar_version is required")
	}
	if c.Timezone != "Asia/Kolkata" {
		return domain.NewFieldError(domain.ErrInvalidInput, "timezone", fmt.Sprintf("expected Asia/Kolkata timezone, got %q", c.Timezone))
	}
	if err := domain.ValidateISODate("effective_from", c.EffectiveFrom); err != nil {
		return err
	}
	if err := domain.ValidateISODate("effective_to", c.EffectiveTo); err != nil {
		return err
	}
	if c.EffectiveTo < c.EffectiveFrom {
		return domain.NewFieldError(domain.ErrInvalidInput, "effective_to", "effective_to must be >= effective_from")
	}
	if len(c.SegmentRules) == 0 {
		return domain.NewFieldError(domain.ErrInvalidInput, "segment_rules", "at least one segment rule is required")
	}
	c.holidayByDate = make(map[string]Holiday, len(c.Holidays))
	for _, h := range c.Holidays {
		if err := domain.ValidateISODate("holiday.date", h.Date); err != nil {
			return err
		}
		if h.Type != HolidayTradingAndSettlement && h.Type != HolidaySettlementOnly {
			return domain.NewFieldError(domain.ErrInvalidInput, "holiday.type", fmt.Sprintf("invalid holiday type %q", h.Type))
		}
		c.holidayByDate[h.Date] = h
	}
	return nil
}

// RuleFor returns the SegmentRule for a segment or ErrUnsupportedCapability.
func (c *SettlementCalendar) RuleFor(seg domain.Segment) (SegmentRule, error) {
	rule, ok := c.SegmentRules[seg]
	if !ok {
		return SegmentRule{}, domain.NewFieldError(domain.ErrUnsupportedCapability, "segment", fmt.Sprintf("no settlement rule in calendar %s for segment %q", c.Version, seg))
	}
	return rule, nil
}

// SettlementDateResult captures both the computed due date and explicit holiday/weekend shift provenance.
type SettlementDateResult struct {
	CalendarVersion string
	CycleName       string
	GrossSettlement bool
	NominalDueDate  string
	DueDate         string
	HolidayShifts   []domain.HolidayShift
}

// ComputeDueDate computes the segment-specific settlement due date in Asia/Kolkata,
// shifting across weekends and settlement holidays with an explicit HolidayShifts audit trail.
func (c *SettlementCalendar) ComputeDueDate(seg domain.Segment, tradeDate string) (SettlementDateResult, error) {
	if err := domain.ValidateISODate("trade_date", tradeDate); err != nil {
		return SettlementDateResult{}, err
	}
	if tradeDate < c.EffectiveFrom || tradeDate > c.EffectiveTo {
		return SettlementDateResult{}, domain.NewError(
			domain.ErrStaleInput,
			fmt.Sprintf("trade_date %s falls outside calendar %s coverage [%s, %s]", tradeDate, c.Version, c.EffectiveFrom, c.EffectiveTo),
		)
	}
	rule, err := c.RuleFor(seg)
	if err != nil {
		return SettlementDateResult{}, err
	}
	start, err := time.Parse("2006-01-02", tradeDate)
	if err != nil {
		return SettlementDateResult{}, domain.NewFieldError(domain.ErrInvalidInput, "trade_date", err.Error())
	}

	nominal := start.AddDate(0, 0, rule.OffsetDays)
	var shifts []domain.HolidayShift

	// For T+0, check if tradeDate itself is a non-settlement day; if so, shift to next settlement day.
	cur := start
	if rule.OffsetDays == 0 {
		for {
			if reason, closed := c.settlementClosedReason(cur); closed {
				shifts = append(shifts, domain.HolidayShift{
					SkippedDate: cur.Format("2006-01-02"),
					Reason:      reason,
				})
				cur = cur.AddDate(0, 0, 1)
				continue
			}
			break
		}
		return SettlementDateResult{
			CalendarVersion: c.Version,
			CycleName:       rule.CycleName,
			GrossSettlement: rule.GrossSettlement,
			NominalDueDate:  nominal.Format("2006-01-02"),
			DueDate:         cur.Format("2006-01-02"),
			HolidayShifts:   shifts,
		}, nil
	}

	// For T+N (N >= 1), advance N settlement working days.
	remaining := rule.OffsetDays
	for remaining > 0 {
		cur = cur.AddDate(0, 0, 1)
		if reason, closed := c.settlementClosedReason(cur); closed {
			shifts = append(shifts, domain.HolidayShift{
				SkippedDate: cur.Format("2006-01-02"),
				Reason:      reason,
			})
			continue
		}
		remaining--
	}

	return SettlementDateResult{
		CalendarVersion: c.Version,
		CycleName:       rule.CycleName,
		GrossSettlement: rule.GrossSettlement,
		NominalDueDate:  nominal.Format("2006-01-02"),
		DueDate:         cur.Format("2006-01-02"),
		HolidayShifts:   shifts,
	}, nil
}

func (c *SettlementCalendar) settlementClosedReason(d time.Time) (string, bool) {
	switch d.Weekday() {
	case time.Saturday:
		return "Weekend (Saturday)", true
	case time.Sunday:
		return "Weekend (Sunday)", true
	}
	iso := d.Format("2006-01-02")
	if h, ok := c.holidayByDate[iso]; ok {
		return fmt.Sprintf("%s (%s)", h.Name, h.Type), true
	}
	return "", false
}

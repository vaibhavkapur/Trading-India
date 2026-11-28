package session

import (
	"fmt"
	"time"

	"trading-india/paper-trading-platform/internal/domain"
)

// IST is India Standard Time (UTC+05:30). India does not observe DST.
var IST = time.FixedZone("IST", 5*3600+30*60)

// Phase represents the NSE/BSE trading session phase in Asia/Kolkata time.
type Phase string

const (
	PhaseClosed       Phase = "CLOSED"
	PhasePreOpen      Phase = "PRE_OPEN"       // 09:00 - 09:08 IST (order entry, no continuous match)
	PhasePreOpenMatch Phase = "PRE_OPEN_MATCH" // 09:08 - 09:15 IST (call auction freeze)
	PhaseContinuous   Phase = "CONTINUOUS"     // 09:15 - 15:30 IST (full matching)
	PhaseClosing      Phase = "CLOSING"        // 15:30 - 15:40 IST (closing session)
)

// Config defines effective-dated NSE/BSE session rules and holiday calendar.
type Config struct {
	SchemaVersion string            `json:"schema_version"`
	Version       string            `json:"version"`
	EffectiveDate string            `json:"effective_date"`
	HolidaysIST   map[string]string `json:"holidays_ist"` // YYYY-MM-DD -> holiday name
}

// DefaultConfig returns the 2026 Indian equity cash session configuration with illustrative holidays.
func DefaultConfig() Config {
	return Config{
		SchemaVersion: domain.SchemaSessionConfig,
		Version:       "nse-bse-ist/2026-v1",
		EffectiveDate: "2026-01-01",
		HolidaysIST: map[string]string{
			"2026-01-26": "Republic Day",
			"2026-03-03": "Holi",
			"2026-04-03": "Good Friday",
			"2026-08-15": "Independence Day",
			"2026-10-02": "Mahatma Gandhi Jayanti",
			"2026-12-25": "Christmas",
		},
	}
}

// Status describes the resolved IST session state at a given UTC instant.
type Status struct {
	TimestampUTC time.Time `json:"timestamp_utc"`
	TimestampIST string    `json:"timestamp_ist"`
	Phase        Phase     `json:"phase"`
	HolidayName  string    `json:"holiday_name,omitempty"`
	CanSubmit    bool      `json:"can_submit"`
	CanCancel    bool      `json:"can_cancel"`
	CanMatch     bool      `json:"can_match"`
}

// Evaluate determines the NSE/BSE session phase for tsUTC converted to Asia/Kolkata.
func (c Config) Evaluate(tsUTC time.Time) Status {
	ist := tsUTC.UTC().In(IST)
	dateStr := ist.Format("2006-01-02")
	st := Status{
		TimestampUTC: tsUTC.UTC(),
		TimestampIST: ist.Format("2006-01-02T15:04:05.000+05:30"),
		Phase:        PhaseClosed,
	}

	if wd := ist.Weekday(); wd == time.Saturday || wd == time.Sunday {
		return st
	}
	if holiday, ok := c.HolidaysIST[dateStr]; ok {
		st.HolidayName = holiday
		return st
	}

	mins := ist.Hour()*60 + ist.Minute()
	switch {
	case mins >= 9*60 && mins < 9*60+8:
		st.Phase = PhasePreOpen
		st.CanSubmit = true
		st.CanCancel = true
		st.CanMatch = false
	case mins >= 9*60+8 && mins < 9*60+15:
		st.Phase = PhasePreOpenMatch
		st.CanSubmit = false
		st.CanCancel = false
		st.CanMatch = false
	case mins >= 9*60+15 && mins < 15*60+30:
		st.Phase = PhaseContinuous
		st.CanSubmit = true
		st.CanCancel = true
		st.CanMatch = true
	case mins >= 15*60+30 && mins < 15*60+40:
		st.Phase = PhaseClosing
		st.CanSubmit = false
		st.CanCancel = false
		st.CanMatch = false
	default:
		st.Phase = PhaseClosed
	}
	return st
}

// CheckOrderSubmission returns MARKET_CLOSED if orders cannot be submitted at tsUTC.
func (c Config) CheckOrderSubmission(tsUTC time.Time) error {
	st := c.Evaluate(tsUTC)
	if !st.CanSubmit {
		reason := fmt.Sprintf("order submission rejected during %s session (%s IST)", st.Phase, st.TimestampIST)
		if st.HolidayName != "" {
			reason = fmt.Sprintf("market closed for holiday %s (%s IST)", st.HolidayName, st.TimestampIST)
		}
		return domain.NewError(domain.ErrCodeMarketClosed, reason, map[string]string{
			"phase":         string(st.Phase),
			"timestamp_ist": st.TimestampIST,
		})
	}
	return nil
}

// CheckOrderCancellation returns MARKET_CLOSED if cancellations are not permitted at tsUTC.
func (c Config) CheckOrderCancellation(tsUTC time.Time) error {
	st := c.Evaluate(tsUTC)
	if !st.CanCancel {
		return domain.NewError(domain.ErrCodeMarketClosed,
			fmt.Sprintf("order cancellation not permitted during %s session (%s IST)", st.Phase, st.TimestampIST),
			map[string]string{"phase": string(st.Phase), "timestamp_ist": st.TimestampIST})
	}
	return nil
}

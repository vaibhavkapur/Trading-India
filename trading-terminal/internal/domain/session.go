package domain

import (
	"fmt"
	"time"
)

// ISTLocation returns Asia/Kolkata timezone with a fixed IST (+05:30) fallback for minimal environments.
func ISTLocation() *time.Location {
	loc, err := time.LoadLocation("Asia/Kolkata")
	if err != nil {
		return time.FixedZone("Asia/Kolkata", 5*3600+30*60)
	}
	return loc
}

// EvaluateSession determines the NSE/BSE cash-equity session state in Asia/Kolkata for timestamp now.
// Standard NSE/BSE equity windows (IST):
//   - 09:00 <= t < 09:15 : PRE_OPEN
//   - 09:15 <= t < 15:30 : OPEN (accepts continuous market/limit paper actions)
//   - 15:30 <= t < 15:40 : CLOSING
//   - 15:40 <= t < 16:00 : POST_CLOSE
//   - Otherwise          : CLOSED
//
// Weekends and configured holiday YYYY-MM-DD dates return HOLIDAY.
func EvaluateSession(now time.Time, holidays map[string]bool) ExchangeSession {
	ist := now.In(ISTLocation())
	dateKey := ist.Format("2006-01-02")
	sess := ExchangeSession{
		SchemaVersion: SchemaVersionV1,
		Exchange:      "NSE/BSE",
		Timezone:      "Asia/Kolkata",
		EvaluatedAt:   now.UTC().Format(time.RFC3339),
		LocalTimeIST:  ist.Format("2006-01-02 15:04:05 IST"),
	}

	if ist.Weekday() == time.Saturday || ist.Weekday() == time.Sunday {
		sess.State = SessionHoliday
		sess.AcceptsOrders = false
		sess.Reason = fmt.Sprintf("weekend (%s)", ist.Weekday().String())
		return sess
	}
	if holidays[dateKey] {
		sess.State = SessionHoliday
		sess.AcceptsOrders = false
		sess.Reason = fmt.Sprintf("exchange holiday (%s)", dateKey)
		return sess
	}

	minutes := ist.Hour()*60 + ist.Minute()
	switch {
	case minutes >= 9*60 && minutes < 9*60+15:
		sess.State = SessionPreOpen
		sess.AcceptsOrders = false
		sess.Reason = "pre-open call auction window (09:00-09:15 IST)"
	case minutes >= 9*60+15 && minutes < 15*60+30:
		sess.State = SessionOpen
		sess.AcceptsOrders = true
		sess.Reason = "continuous cash equity session (09:15-15:30 IST)"
	case minutes >= 15*60+30 && minutes < 15*60+40:
		sess.State = SessionClosing
		sess.AcceptsOrders = false
		sess.Reason = "closing price calculation window (15:30-15:40 IST)"
	case minutes >= 15*60+40 && minutes < 16*60:
		sess.State = SessionPostClose
		sess.AcceptsOrders = false
		sess.Reason = "post-close session (15:40-16:00 IST)"
	default:
		sess.State = SessionClosed
		sess.AcceptsOrders = false
		sess.Reason = "outside NSE/BSE equity trading hours"
	}
	return sess
}

// EvaluateQuoteFreshness computes freshness classification, age, and price-dependent action gating.
func EvaluateQuoteFreshness(q QuoteView, now time.Time, freshThreshold, staleThreshold time.Duration, session ExchangeSession) QuoteView {
	q.SchemaVersion = SchemaVersionV1
	q.SessionState = session.State

	if q.LastTradedPricePaise == nil || q.AsOf == "" {
		q.Freshness = FreshnessUnknown
		q.StaleReason = "missing quote price or observation timestamp"
		q.AgeMs = nil
		q.PriceDependentActionsEnabled = false
		return q
	}

	asOf, err := time.Parse(time.RFC3339Nano, q.AsOf)
	if err != nil {
		q.Freshness = FreshnessUnknown
		q.StaleReason = "unparseable quote observation timestamp"
		q.AgeMs = nil
		q.PriceDependentActionsEnabled = false
		return q
	}

	age := now.Sub(asOf)
	ageMs := age.Milliseconds()
	q.AgeMs = Int64Ptr(ageMs)

	// Compute change and bps only when prev_close is known and positive.
	if q.PrevClosePaise != nil && *q.PrevClosePaise > 0 {
		chg := *q.LastTradedPricePaise - *q.PrevClosePaise
		q.ChangePaise = Int64Ptr(chg)
		bps := MulDivRound(chg, 10000, *q.PrevClosePaise)
		q.ChangeBps = Int64Ptr(bps)
	} else {
		q.ChangePaise = nil
		q.ChangeBps = nil
	}

	if age < -5*time.Second {
		q.Freshness = FreshnessStale
		q.StaleReason = fmt.Sprintf("quote timestamp %dms ahead of clock (clock skew)", -ageMs)
		q.PriceDependentActionsEnabled = false
		return q
	}

	switch {
	case age <= freshThreshold:
		q.Freshness = FreshnessFresh
		q.StaleReason = ""
		q.PriceDependentActionsEnabled = true
	case age <= staleThreshold:
		q.Freshness = FreshnessDelayed
		q.StaleReason = fmt.Sprintf("quote delayed by %dms", ageMs)
		q.PriceDependentActionsEnabled = true
	default:
		q.Freshness = FreshnessStale
		q.StaleReason = fmt.Sprintf("quote stale (%dms > %dms threshold)", ageMs, staleThreshold.Milliseconds())
		q.PriceDependentActionsEnabled = false
	}
	return q
}

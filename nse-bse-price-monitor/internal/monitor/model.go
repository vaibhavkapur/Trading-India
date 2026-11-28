// Package monitor replays synthetic NSE/BSE cash-equity observations.
package monitor

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"time"
)

type Code string

func (c Code) Error() string { return string(c) }

const (
	Invalid     Code = "invalid_input"
	Capability  Code = "unsupported_capability"
	Permission  Code = "permission_denied"
	Unavailable Code = "source_unavailable"
	Stale       Code = "stale_input"
)

func ErrorCode(err error) Code {
	var c Code
	if errors.As(err, &c) {
		return c
	}
	return Unavailable
}

const (
	maxShares = 1_000_000
	maxPrice  = 1_000_000_000 // paise per share; price * shares * 1000 bps fits int64
	maxRows   = 10_000
)

var idPattern = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
var isinPattern = regexp.MustCompile("^IN[A-Z0-9]{9}[0-9]$")
var ist = time.FixedZone("IST", 19800)

// ISINs use a Luhn check digit after expanding each letter to 10..35.
func validISIN(id string) bool {
	if !isinPattern.MatchString(id) {
		return false
	}
	var digits []int
	for _, ch := range id {
		if ch >= 'A' {
			value := int(ch-'A') + 10
			digits = append(digits, value/10, value%10)
		} else {
			digits = append(digits, int(ch-'0'))
		}
	}
	total := 0
	for i, n := range digits {
		if (len(digits)-i)%2 == 0 {
			n *= 2
		}
		total += n/10 + n%10
	}
	return total%10 == 0
}

func Decode(data []byte, dst any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if err := d.Decode(dst); err != nil {
		return Invalid
	}
	if d.Decode(new(any)) != io.EOF {
		return Invalid
	}
	return nil
}

type Listing struct {
	Venue     string `json:"venue"`
	ID        string `json:"listing_id"`
	ISIN      string `json:"isin"`
	Series    string `json:"series"`
	Segment   string `json:"segment"`
	Tick      int64  `json:"tick_paise"`
	Inventory *int64 `json:"available_shares"`
}
type Pair struct {
	NSE Listing `json:"nse"`
	BSE Listing `json:"bse"`
}
type MatchKey struct {
	ISIN     string `json:"isin"`
	Class    string `json:"class"`
	Currency string `json:"currency"`
	Unit     string `json:"unit"`
}

func (p Pair) Key() MatchKey { return MatchKey{p.NSE.ISIN, "ordinary_cash_equity", "INR", "share"} }

type Config struct {
	Version string `json:"schema_version"`
	ID      string `json:"id"`
	Mode    string `json:"mode"`
	Source  string `json:"source"`
	Date    string `json:"session_date_ist"`
	AgeMS   *int64 `json:"max_age_ms"`
	SkewMS  *int64 `json:"max_skew_ms"`
	Target  int64  `json:"target_shares"`
	Fees    struct {
		Version string `json:"schema_version"`
		Date    string `json:"effective_date"`
		Buy     *int64 `json:"buy_bps"`
		Sell    *int64 `json:"sell_bps"`
	} `json:"fees"`
	Pairs []Pair `json:"pairs"`
}

func inRange(v *int64, lo, hi int64) bool { return v != nil && *v >= lo && *v <= hi }
func (c Config) Validate() error {
	if c.Mode != "fixture" {
		return Permission
	}
	if c.Version != "monitor.config/v1" || c.Fees.Version != "monitor.cost/v1" {
		return Capability
	}
	if _, err := time.Parse(time.DateOnly, c.Date); err != nil {
		return Invalid
	}
	if !idPattern.MatchString(c.ID) || !idPattern.MatchString(c.Source) || c.Fees.Date != c.Date {
		return Invalid
	}
	if !inRange(c.AgeMS, 0, 60_000) || !inRange(c.SkewMS, 0, 60_000) || c.Target < 1 || c.Target > maxShares {
		return Invalid
	}
	if !inRange(c.Fees.Buy, 0, 1000) || !inRange(c.Fees.Sell, 0, 1000) || len(c.Pairs) == 0 || len(c.Pairs) > 1000 {
		return Invalid
	}
	seen := map[string]bool{}
	for _, p := range c.Pairs {
		if p.NSE.Venue != "NSE" || p.BSE.Venue != "BSE" || p.NSE.Series != "EQ" || p.BSE.Series != "A" || p.NSE.Segment != "CASH" || p.BSE.Segment != "CASH" {
			return Code("non_equivalent_series")
		}
		if !validISIN(p.NSE.ISIN) || p.NSE.ISIN != p.BSE.ISIN {
			return Code("isin_mismatch")
		}
		if seen[p.NSE.ISIN] {
			return Code("ambiguous_mapping")
		}
		seen[p.NSE.ISIN] = true
		for _, l := range []Listing{p.NSE, p.BSE} {
			if !idPattern.MatchString(l.ID) || l.Tick <= 0 || l.Tick > maxPrice || (l.Inventory != nil && *l.Inventory < 0) {
				return Invalid
			}
			key := l.Venue + "/" + l.ID
			if seen[key] {
				return Code("ambiguous_mapping")
			}
			seen[key] = true
		}
	}
	return nil
}
func digest(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

type Quote struct {
	Version  string    `json:"schema_version"`
	ID       string    `json:"id"`
	Mode     string    `json:"mode"`
	Source   string    `json:"source"`
	Venue    string    `json:"venue"`
	Listing  string    `json:"listing_id"`
	ISIN     string    `json:"isin"`
	Series   string    `json:"series"`
	Exchange time.Time `json:"exchange_ts"`
	Receive  time.Time `json:"receive_ts"`
	Ingest   time.Time `json:"ingest_ts"`
	Bid      *int64    `json:"bid_paise"`
	Ask      *int64    `json:"ask_paise"`
	BidSize  *int64    `json:"bid_shares"`
	AskSize  *int64    `json:"ask_shares"`
	Last     *int64    `json:"last_paise,omitempty"`
}

func (q Quote) envelope(c Config) error {
	if q.Mode != "fixture" || q.Source != c.Source {
		return Permission
	}
	if q.Version != "monitor.venue_quote/v1" {
		return Capability
	}
	if !idPattern.MatchString(q.ID) || !idPattern.MatchString(q.Listing) || (q.Venue != "NSE" && q.Venue != "BSE") || q.Ingest.IsZero() {
		return Invalid
	}
	return nil
}
func (q Quote) check(l Listing, c Config) Code {
	if q.ISIN != l.ISIN {
		return "isin_mismatch"
	}
	if q.Series != l.Series {
		return "non_equivalent_series"
	}
	if q.Exchange.IsZero() || q.Receive.IsZero() || q.Exchange.After(q.Receive) || q.Receive.After(q.Ingest) {
		return Invalid
	}
	if q.Exchange.In(ist).Format(time.DateOnly) != c.Date || q.Ingest.In(ist).Format(time.DateOnly) != c.Date {
		return "outside_session_date"
	}
	if q.Bid == nil || q.Ask == nil || q.BidSize == nil || q.AskSize == nil {
		return Capability
	}
	if !inRange(q.Bid, 1, maxPrice) || !inRange(q.Ask, 1, maxPrice) || !inRange(q.BidSize, 1, maxShares) || !inRange(q.AskSize, 1, maxShares) || *q.Bid%l.Tick != 0 || *q.Ask%l.Tick != 0 || (q.Last != nil && !inRange(q.Last, 1, maxPrice)) {
		return Invalid
	}
	if *q.Bid > *q.Ask {
		return "crossed_quote"
	}
	if q.Ingest.Sub(q.Exchange) > time.Duration(*c.AgeMS)*time.Millisecond {
		return Stale
	}
	return ""
}

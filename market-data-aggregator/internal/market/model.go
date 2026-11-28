// Package market defines the fixture v1 contracts. Monetary values are INR paise.
package market

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"strconv"
	"strings"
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
	Quota       Code = "quota_exceeded"
	Unknown     Code = "unknown_instrument"
)

func ErrorCode(err error) Code {
	var code Code
	if errors.As(err, &code) {
		return code
	}
	return Unavailable
}

type Profile struct {
	Product          string
	MaxSubscriptions int
}

var Profiles = map[string]Profile{"zerodha": {"full", 3000}, "groww": {"ltp", 1000}, "upstox": {"ltpc", 5000}, "dhan": {"ticker", 100}}

type Level struct {
	Price    int64 `json:"price_paise"`
	Quantity int64 `json:"quantity_shares"`
}
type Depth struct {
	Bids []Level `json:"bids"`
	Asks []Level `json:"asks"`
}
type Quote struct {
	Key      string     `json:"provider_key"`
	Product  string     `json:"product"`
	Last     int64      `json:"last_paise"`
	Exchange *time.Time `json:"exchange_ts"`
	Trade    *time.Time `json:"last_trade_ts"`
	Provider *time.Time `json:"provider_ts"`
	Depth    *Depth     `json:"depth"`
}
type Event struct {
	Version       string    `json:"schema_version"`
	ID            string    `json:"id"`
	Mode          string    `json:"mode"`
	Source        string    `json:"source"`
	Instrument    string    `json:"instrument"`
	EffectiveDate string    `json:"mapping_effective_date"`
	Received      time.Time `json:"receive_ts"`
	Ingested      time.Time `json:"ingest_ts"`
	Sequence      *uint64   `json:"sequence"`
	Bid           *int64    `json:"bid_paise"`
	Ask           *int64    `json:"ask_paise"`
	Quote
}

func ID(parts ...string) string {
	h := sha256.Sum256([]byte(strings.Join(parts, "\x00")))
	return hex.EncodeToString(h[:16])
}

type Mapping struct {
	Source     string `json:"source"`
	Key        string `json:"key"`
	Instrument string `json:"instrument"`
	From       string `json:"valid_from"`
	Until      string `json:"valid_until"`
}
type Registry struct {
	Version  string    `json:"schema_version"`
	Mappings []Mapping `json:"mappings"`
}

func (r Registry) Validate() error {
	if r.Version != "mda.instrument_map/v1" || len(r.Mappings) == 0 {
		return Invalid
	}
	for i, m := range r.Mappings {
		_, a := time.Parse(time.DateOnly, m.From)
		_, b := time.Parse(time.DateOnly, m.Until)
		if _, ok := Profiles[m.Source]; !ok || m.Key == "" || !(strings.HasPrefix(m.Instrument, "NSE:CASH:") || strings.HasPrefix(m.Instrument, "BSE:CASH:")) || len(m.Instrument) <= 9 || a != nil || b != nil || m.From >= m.Until {
			return Invalid
		}
		for _, prior := range r.Mappings[:i] {
			if prior.Source == m.Source && prior.Key == m.Key && prior.From < m.Until && m.From < prior.Until {
				return Invalid
			}
		}
	}
	return nil
}

var IST = time.FixedZone("Asia/Kolkata", 19800)

func (q Quote) Observed() *time.Time {
	for _, t := range []*time.Time{q.Exchange, q.Provider, q.Trade} {
		if t != nil {
			return t
		}
	}
	return nil
}

func (q Quote) OrderTime(received time.Time) time.Time {
	if observed := q.Observed(); observed != nil {
		return *observed
	}
	return received
}
func (r Registry) Normalize(source string, q Quote, received, ingested time.Time) (Event, error) {
	if q.Last <= 0 || q.Key == "" || received.IsZero() || ingested.Before(received) {
		return Event{}, Invalid
	}
	p, ok := Profiles[source]
	if !ok || p.Product != q.Product {
		return Event{}, Capability
	}
	for _, t := range []*time.Time{q.Exchange, q.Trade, q.Provider} {
		if t != nil && (t.Year() < 1970 || t.Year() > 9999) {
			return Event{}, Invalid
		}
	}
	date := q.OrderTime(received).In(IST).Format(time.DateOnly)
	var mapping Mapping
	for _, m := range r.Mappings {
		if m.Source == source && m.Key == q.Key && m.From <= date && date < m.Until {
			mapping = m
			break
		}
	}
	if mapping.Key == "" {
		return Event{}, Unknown
	}
	e := Event{Version: "mda.market_event/v1", Mode: "fixture", Source: source, Instrument: mapping.Instrument, EffectiveDate: mapping.From, Received: received.UTC(), Ingested: ingested.UTC(), Quote: q}
	if d := q.Depth; d != nil {
		if q.Product != "full" || len(d.Bids) > 5 || len(d.Asks) > 5 {
			return Event{}, Invalid
		}
		for side, levels := range [][]Level{d.Bids, d.Asks} {
			for i, l := range levels {
				if l.Price <= 0 || l.Quantity <= 0 {
					return Event{}, Invalid
				}
				if i > 0 && ((side == 0 && levels[i-1].Price <= l.Price) || (side == 1 && levels[i-1].Price >= l.Price)) {
					return Event{}, Invalid
				}
			}
		}
		if len(d.Bids) > 0 {
			e.Bid = &d.Bids[0].Price
		}
		if len(d.Asks) > 0 {
			e.Ask = &d.Asks[0].Price
		}
	}
	raw, err := json.Marshal(e)
	if err != nil {
		return Event{}, Invalid
	}
	e.ID = ID(string(raw))
	return e, nil
}

// Decimal rescales a plain non-negative decimal exactly. Significant excess digits fail.
func Decimal(raw string, places int) (int64, error) {
	if places < 0 || places > 18 || len(raw) == 0 || len(raw) > 32 {
		return 0, Invalid
	}
	whole, frac, dotted := strings.Cut(raw, ".")
	if whole == "" || (dotted && frac == "") {
		return 0, Invalid
	}
	for _, c := range whole + frac {
		if c < '0' || c > '9' {
			return 0, Invalid
		}
	}
	frac = strings.TrimRight(frac, "0")
	if len(frac) > places {
		return 0, Invalid
	}
	n, err := strconv.ParseInt(whole+frac+strings.Repeat("0", places-len(frac)), 10, 64)
	if err != nil {
		return 0, Invalid
	}
	return n, nil
}

type Subscription struct {
	Version string `json:"schema_version"`
	ID      string `json:"id"`
	Source  string `json:"source"`
	Key     string `json:"provider_key"`
	Product string `json:"product"`
}

func NewSubscription(source, key, product string) Subscription {
	return Subscription{"mda.subscription/v1", ID("subscription/v1", source, key, product), source, key, product}
}

type Gap struct {
	Version    string    `json:"schema_version"`
	ID         string    `json:"id"`
	Source     string    `json:"source"`
	Instrument string    `json:"instrument,omitempty"`
	At         time.Time `json:"at"`
	Reason     string    `json:"reason"`
}

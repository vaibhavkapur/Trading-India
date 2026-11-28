package oms

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"time"

	"trading-india/oms/fixtures"
)

type Fault string

func (f Fault) Error() string { return string(f) }

const (
	Invalid     Fault = "INVALID_INPUT"
	Unsupported Fault = "UNSUPPORTED_CAPABILITY"
	Stale       Fault = "STALE_INPUT"
	Denied      Fault = "PERMISSION_DENIED"
	Conflict    Fault = "CONFLICT"
	Missing     Fault = "NOT_FOUND"
	Unavailable Fault = "SOURCE_UNAVAILABLE"
	Full        Fault = "QUEUE_FULL"
)

func Code(err error) Fault {
	var f Fault
	if errors.As(err, &f) {
		return f
	}
	return Unavailable
}

const Day = "2026-11-27"

var Observation = time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
var identifier = regexp.MustCompile("^[A-Za-z0-9_-]{1,64}$")
var ist = time.FixedZone("IST", 19800)

func Decode(data []byte, target any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if err := d.Decode(target); err != nil {
		return Invalid
	}
	if d.Decode(new(any)) != io.EOF {
		return Invalid
	}
	return nil
}

type Instrument struct {
	ID     string            `json:"id"`
	Lot    int64             `json:"lot_units"`
	Tick   int64             `json:"tick_paise"`
	Tokens map[string]string `json:"tokens"`
}
type Catalog struct {
	Version     int          `json:"version"`
	Source      string       `json:"source"`
	From        string       `json:"effective_from"`
	Until       string       `json:"effective_until"`
	Observed    time.Time    `json:"observed_at"`
	Account     string       `json:"account"`
	Max         int64        `json:"max_quantity"`
	Instruments []Instrument `json:"instruments"`
}

func LoadCatalog(b []byte) (Catalog, error) {
	var c Catalog
	if Decode(b, &c) != nil || c.Version != 1 || c.Source != "synthetic" || c.Observed.IsZero() || c.Max < 1 || len(c.Instruments) == 0 {
		return c, Invalid
	}
	for _, day := range []string{c.From, c.Until} {
		if _, e := time.Parse(time.DateOnly, day); e != nil {
			return c, Invalid
		}
	}
	if c.From > c.Until {
		return c, Invalid
	}
	seen := map[string]bool{}
	for _, i := range c.Instruments {
		if seen[i.ID] || i.ID == "" || i.Lot < 1 || i.Tick < 1 || len(i.Tokens) == 0 {
			return c, Invalid
		}
		seen[i.ID] = true
	}
	return c, nil
}
func FixtureCatalog() Catalog {
	c, e := LoadCatalog(fixtures.Catalog)
	if e != nil {
		panic(e)
	}
	return c
}

type Terms struct {
	Quantity int64 `json:"quantity"`
	Price    int64 `json:"price_paise"`
}
type Spec struct {
	Instrument string `json:"instrument"`
	Broker     string `json:"broker"`
	Product    string `json:"product"`
	Side       string `json:"side"`
	Terms
}
type Command struct {
	Version  int    `json:"version"`
	ID       string `json:"request_id"`
	OrderID  string `json:"order_id"`
	Expected int64  `json:"expected_version"`
	Action   string `json:"action"`
	Order    *Spec  `json:"order,omitempty"`
	Amend    *Terms `json:"amend,omitempty"`
}
type Fill struct {
	ID       string `json:"fill_id"`
	Quantity int64  `json:"quantity"`
	Price    int64  `json:"price_paise"`
}
type Evidence struct {
	Version    int       `json:"version"`
	ID         string    `json:"event_id"`
	OrderID    string    `json:"order_id"`
	Source     string    `json:"source"`
	Sequence   int64     `json:"sequence"`
	Status     string    `json:"status"`
	Cumulative *int64    `json:"cumulative_qty"`
	Observed   time.Time `json:"observed_at"`
	RequestID  string    `json:"request_id,omitempty"`
	// Applied confirms the requested amendment. A false value declines it.
	Applied *bool `json:"amend_applied,omitempty"`
	Fill    *Fill `json:"fill,omitempty"`
}
type Order struct {
	CatalogObserved time.Time `json:"catalog_observed_at"`
	BrokerOrderID   string    `json:"broker_order_id,omitempty"`
	Version         int       `json:"schema_version"`
	ID              string    `json:"order_id"`
	Revision        int64     `json:"version"`
	Mode            string    `json:"mode"`
	Effective       string    `json:"effective_date"`
	Spec
	Token           string     `json:"instrument_token"`
	BrokerProduct   string     `json:"broker_product"`
	Lot             int64      `json:"lot_units"`
	Tick            int64      `json:"tick_paise"`
	Max             int64      `json:"max_quantity"`
	Status          string     `json:"status"`
	ConfirmedStatus string     `json:"last_confirmed_status,omitempty"`
	Confirmed       int64      `json:"confirmed_qty"`
	Cumulative      *int64     `json:"cumulative_qty"`
	BrokerSequence  int64      `json:"broker_sequence"`
	Observed        *time.Time `json:"observed_at"`
	Ingested        time.Time  `json:"ingested_at"`
	Pending         *Command   `json:"pending,omitempty"`
	Issue           string     `json:"reconciliation_reason,omitempty"`
}

func (s Terms) valid(lot, tick, max int64) bool {
	return s.Quantity > 0 && s.Quantity <= max && s.Quantity%lot == 0 && s.Price > 0 && s.Price%tick == 0 && s.Price <= 9007199254740991
}
func (c Catalog) newOrder(s Spec, date string) (Order, error) {
	if date < c.From || date > c.Until {
		return Order{}, Stale
	}
	if s.Side != "BUY" && s.Side != "SELL" {
		return Order{}, Invalid
	}
	if s.Product != "DELIVERY" {
		return Order{}, Unsupported
	}
	product := map[string]string{"upstox": "D", "zerodha": "CNC"}[s.Broker]
	if product == "" {
		return Order{}, Unsupported
	}
	for _, i := range c.Instruments {
		if i.ID == s.Instrument && i.Tokens[s.Broker] != "" {
			if !s.Terms.valid(i.Lot, i.Tick, c.Max) {
				return Order{}, Invalid
			}
			return Order{CatalogObserved: c.Observed, Version: 1, Mode: "fixture", Effective: date, Spec: s, Token: i.Tokens[s.Broker], BrokerProduct: product, Lot: i.Lot, Tick: i.Tick, Max: c.Max, Status: "PENDING"}, nil
		}
	}
	return Order{}, Unsupported
}
func terminal(s string) bool { return s == "COMPLETE" || s == "CANCELED" || s == "REJECTED" }
func ptr[T any](v T) *T      { return &v }
func validateCommand(c Command) error {
	if c.Version != 1 || !identifier.MatchString(c.ID) || !identifier.MatchString(c.OrderID) || c.Expected < 0 {
		return Invalid
	}
	switch c.Action {
	case "place":
		if c.Order == nil || c.Amend != nil || c.Expected != 0 {
			return Invalid
		}
	case "amend":
		if c.Order != nil || c.Amend == nil || c.Expected == 0 {
			return Invalid
		}
	case "cancel":
		if c.Order != nil || c.Amend != nil || c.Expected == 0 {
			return Invalid
		}
	default:
		return Unsupported
	}
	return nil
}
func validateEvidence(e Evidence) error {
	if e.Version != 1 || !identifier.MatchString(e.ID) || !identifier.MatchString(e.OrderID) || e.Sequence < 1 || e.Observed.IsZero() || (e.RequestID != "" && !identifier.MatchString(e.RequestID)) {
		return Invalid
	}
	if e.Source != "fixture_gateway" {
		return Denied
	}
	switch e.Status {
	case "UNKNOWN":
		if e.Cumulative != nil || e.Fill != nil || e.Applied != nil {
			return Invalid
		}
	case "OPEN", "PARTIAL", "COMPLETE", "CANCELED", "REJECTED":
		if e.Cumulative == nil || *e.Cumulative < 0 {
			return Invalid
		}
	default:
		return Unsupported
	}
	if e.Fill != nil && (!identifier.MatchString(e.Fill.ID) || e.Fill.Price <= 0 || e.Fill.Quantity <= 0) {
		return Invalid
	}
	return nil
}

// Journal entries carry the data needed for a deterministic replay, including
// instrument rules resolved at placement. No replay reads the current catalog.
type Entry struct {
	Status     string          `json:"status"`
	Cumulative *int64          `json:"cumulative_qty"`
	Receipt    *SandboxReceipt `json:"sandbox_receipt,omitempty"`
	Version    int             `json:"schema_version"`
	Sequence   int64           `json:"sequence"`
	OrderID    string          `json:"order_id"`
	Source     string          `json:"source"`
	Mode       string          `json:"mode"`
	Effective  string          `json:"effective_date"`
	Ingested   time.Time       `json:"ingested_at"`
	Command    *Command        `json:"command,omitempty"`
	Initial    *Order          `json:"initial,omitempty"`
	Evidence   *Evidence       `json:"broker_event,omitempty"`
	Issue      string          `json:"issue,omitempty"`
}

func fold(o Order, e Entry) (Order, error) {
	if e.Version != 1 || e.Sequence != o.Revision+1 || e.Mode != "fixture" || e.OrderID == "" || e.Ingested.IsZero() {
		return o, Invalid
	}
	if c := e.Command; c != nil {
		if err := validateCommand(*c); err != nil {
			return o, err
		}
		if c.Expected != o.Revision {
			return o, Conflict
		}
		if c.Action == "place" {
			if e.Initial == nil || o.Revision != 0 {
				return o, Conflict
			}
			o = *e.Initial
			o.ID = c.OrderID
		} else {
			if o.ID != c.OrderID || o.Pending != nil || o.Issue != "" || terminal(o.Status) {
				return o, Conflict
			}
			if c.Amend != nil && (!c.Amend.valid(o.Lot, o.Tick, o.Max) || c.Amend.Quantity <= o.Confirmed) {
				return o, Invalid
			}
		}
		o.Pending = c
	} else if r := e.Receipt; r != nil {
		if err := r.validate(); err != nil {
			return o, err
		}
		if o.Broker != "upstox" {
			return o, Unsupported
		}
		if r.Observed.In(ist).Format(time.DateOnly) != o.Effective {
			return o, Stale
		}
		if o.Pending == nil || r.OrderID != o.ID || o.Pending.ID != r.RequestID || (o.BrokerOrderID != "" && o.BrokerOrderID != r.Response.Data.ID) {
			return o, Conflict
		}
		o.BrokerOrderID = r.Response.Data.ID
	} else if e.Issue != "" {
		if o.ID == "" {
			return o, Missing
		}
		if b := e.Evidence; b != nil {
			o.BrokerSequence = b.Sequence
			o.Observed = ptr(b.Observed.UTC())
		}
		o.Issue = e.Issue
		o.Status = "UNKNOWN"
		o.Cumulative = nil
	} else if b := e.Evidence; b != nil {
		if err := validateEvidence(*b); err != nil {
			return o, err
		}
		if b.OrderID != o.ID || b.Sequence <= o.BrokerSequence {
			return o, Stale
		}
		if b.Observed.In(ist).Format(time.DateOnly) != o.Effective {
			return o, Stale
		}
		if b.RequestID != "" && (o.Pending == nil || o.Pending.ID != b.RequestID) {
			return o, Conflict
		}
		if b.Applied != nil && (b.RequestID == "" || o.Pending.Action != "amend") {
			return o, Invalid
		}
		o.BrokerSequence = b.Sequence
		o.Observed = ptr(b.Observed.UTC())
		if b.Status == "UNKNOWN" {
			o.Status = "UNKNOWN"
			o.Cumulative = nil
			o.Issue = "broker_outcome_unknown"
		} else {
			terms := o.Terms
			if b.Applied != nil && *b.Applied {
				terms = *o.Pending.Amend
			}
			n := *b.Cumulative
			if n < o.Confirmed || n > terms.Quantity || n%o.Lot != 0 {
				return o, Conflict
			}
			if (b.Status == "OPEN" || b.Status == "REJECTED") && n != 0 || b.Status == "PARTIAL" && (n == 0 || n == terms.Quantity) || b.Status == "COMPLETE" && n != terms.Quantity || b.Status == "CANCELED" && n == terms.Quantity {
				return o, Conflict
			}
			if terminal(o.ConfirmedStatus) && o.ConfirmedStatus != b.Status && !(o.ConfirmedStatus == "CANCELED" && b.Status == "COMPLETE") {
				return o, Conflict
			}
			if b.Fill != nil && (b.Fill.Quantity != n-o.Confirmed || b.Fill.Price%o.Tick != 0) {
				return o, Conflict
			}
			// Uncorrelated partial fills do not acknowledge pending modifications.
			if b.RequestID != "" && o.Pending.Action == "amend" && b.Applied == nil && !terminal(b.Status) {
				return o, Invalid
			}
			if b.RequestID != "" || terminal(b.Status) || (o.Pending != nil && o.Pending.Action == "place") {
				o.Pending = nil
			}
			o.Terms = terms
			o.Status = b.Status
			o.ConfirmedStatus = b.Status
			o.Confirmed = n
			o.Cumulative = ptr(n)
			o.Issue = ""
		}
	} else {
		return o, Invalid
	}
	o.Revision = e.Sequence
	o.Ingested = e.Ingested
	return o, nil
}

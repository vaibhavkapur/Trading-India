package gateway

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"slices"
	"strings"
	"time"

	"trading-india/multi-broker-trading-gateway/adapter"
	"trading-india/multi-broker-trading-gateway/fixtures"
)

type Code = adapter.Code

const (
	Invalid     = adapter.Invalid
	Unsupported = adapter.Unsupported
	Stale       = adapter.Stale
	Denied      = adapter.Denied
	Missing     = adapter.Missing
	Conflict    = adapter.Conflict
	Unavailable = adapter.Unavailable
	Unknown     = adapter.Unknown
	Limited     = adapter.Limited
	OpenCircuit = adapter.OpenCircuit
)

func codeOf(err error) Code {
	var c Code
	if errors.As(err, &c) {
		return c
	}
	return Unavailable
}

var brokers = []string{"zerodha", "groww", "upstox", "dhan"}
var identifier = regexp.MustCompile("^[A-Za-z0-9_-]{1,40}$")
var symbol = regexp.MustCompile("^(NSE|BSE):CASH:[A-Z0-9_-]{1,32}$")
var tokenPattern = regexp.MustCompile("^[A-Za-z0-9|:_-]{1,100}$")

const FixtureDay = "2026-11-27"

var ist = time.FixedZone("IST", 19800)

func decode(data []byte, target any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if d.Decode(target) != nil || d.Decode(new(any)) != io.EOF {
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

func FixtureCatalog() Catalog {
	c, e := LoadCatalog(fixtures.Catalog)
	if e != nil {
		panic(e)
	}
	return c
}
func LoadCatalog(data []byte) (Catalog, error) {
	var c Catalog
	if decode(data, &c) != nil || c.Version != 1 || !identifier.MatchString(c.Account) || c.Max < 1 || c.Max > 1000000 || len(c.Instruments) == 0 || c.Observed.IsZero() || (c.Source != "synthetic" && c.Source != "operator_verified_sandbox") {
		return c, Invalid
	}
	for _, s := range []string{c.From, c.Until} {
		if _, e := time.Parse(time.DateOnly, s); e != nil {
			return c, Invalid
		}
	}
	if c.From > c.Until {
		return c, Invalid
	}
	seen := map[string]bool{}
	for _, i := range c.Instruments {
		if !symbol.MatchString(i.ID) || seen[i.ID] || i.Tick <= 0 || i.Lot <= 0 || len(i.Tokens) == 0 {
			return c, Invalid
		}
		seen[i.ID] = true
		for b, t := range i.Tokens {
			if !slices.Contains(brokers, b) || !tokenPattern.MatchString(t) {
				return c, Invalid
			}
			if c.Source == "operator_verified_sandbox" && (b != "upstox" || !strings.HasPrefix(t, strings.Split(i.ID, ":")[0]+"_EQ|") || len(strings.Split(t, "|")) != 2 || strings.HasSuffix(t, "|")) {
				return c, Invalid
			}
			key := b + "/" + t
			if seen[key] {
				return c, Invalid
			}
			seen[key] = true
		}
	}
	return c, nil
}

type Intent = adapter.Intent

type Change struct {
	Version int    `json:"version"`
	Client  string `json:"client_id"`
	Qty     int64  `json:"quantity,omitempty"`
	Price   int64  `json:"price_paise,omitempty"`
}

func (c Catalog) convert(i Intent, day string) (string, error) {
	if i.Version != 1 || !identifier.MatchString(i.Client) || !slices.Contains(brokers, i.Broker) || (i.Side != "BUY" && i.Side != "SELL") || i.Qty <= 0 || i.Price <= 0 {
		return "", Invalid
	}
	if i.Account != c.Account || i.Qty > c.Max {
		return "", Denied
	}
	if day < c.From || day > c.Until {
		return "", Stale
	}
	if i.Product != "DELIVERY" {
		return "", Unsupported
	}
	for _, v := range c.Instruments {
		if v.ID == i.Instrument {
			if i.Qty%v.Lot != 0 || i.Price%v.Tick != 0 {
				return "", Invalid
			}
			token := v.Tokens[i.Broker]
			if token == "" {
				return "", Unsupported
			}
			return token, nil
		}
	}
	return "", Unsupported
}

type Capability = adapter.Capability
type Profile = adapter.Profile
type Order = adapter.Order
type Command = adapter.Command
type Report = adapter.Report

type Event struct {
	Version   int       `json:"version"`
	Cursor    int       `json:"cursor"`
	Mode      string    `json:"mode"`
	Source    string    `json:"source"`
	Effective string    `json:"effective_date"`
	Ingested  time.Time `json:"ingested_at"`
	Command   Command   `json:"command"`
	Order     Order     `json:"order"`
	Error     Code      `json:"error,omitempty"`
}

func (e Event) valid(mode string, cursor int) bool {
	return e.Version == 1 && e.Cursor == cursor && e.Mode == mode && e.Order.ID != "" && e.Command.OrderID == e.Order.ID && e.Command.Intent.Broker == e.Order.Intent.Broker &&
		slices.Contains(brokers, e.Order.Intent.Broker) && e.Order.Intent.Version == 1 && e.Command.Intent.Version == 1 &&
		e.Command.Intent.Account == e.Order.Intent.Account && e.Order.Intent.Client == e.Command.Intent.Client &&
		slices.Contains([]string{"place", "modify", "cancel"}, e.Command.Action) &&
		identifier.MatchString(e.Order.Intent.Account) && identifier.MatchString(e.Order.Intent.Client) && identifier.MatchString(e.Command.Client) && !e.Ingested.IsZero() && slices.Contains([]string{"UNKNOWN", "ACCEPTED", "PARTIAL", "FILLED", "CANCELLED", "CANCEL_REQUESTED", "REJECTED"}, e.Order.State)
}
func exactINR(p int64) json.Number { return json.Number(fmt.Sprintf("%d.%02d", p/100, p%100)) }
func terminal(s string) bool       { return s == "FILLED" || s == "CANCELLED" || s == "REJECTED" }
func modeValid(s string) bool {
	return slices.Contains([]string{"fixture", "paper", "sandbox", "live_read_only"}, s)
}
func fixedSource(mode string) string {
	if mode == "sandbox" {
		return "upstox_sandbox"
	}
	return "synthetic"
}
func normalizedCash(values []string, names ...string) *bool {
	if values == nil {
		return nil
	}
	for _, v := range values {
		if slices.Contains(names, strings.ToUpper(strings.TrimSpace(v))) {
			yes := true
			return &yes
		}
	}
	no := false
	return &no
}

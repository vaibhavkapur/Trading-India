// Package adapter defines the v1 broker boundary for the trading gateway.
// Conformance checks consume observations and never initiate broker requests.
package adapter

import (
	"context"
	"regexp"
	"slices"
	"time"
)

type Code string

func (c Code) Error() string { return string(c) }

const (
	Invalid     Code = "INVALID_INPUT"
	Unsupported Code = "UNSUPPORTED_CAPABILITY"
	Stale       Code = "STALE_INPUT"
	Denied      Code = "PERMISSION_DENIED"
	Missing     Code = "NOT_FOUND"
	Conflict    Code = "CONFLICT"
	Unavailable Code = "SOURCE_UNAVAILABLE"
	Unknown     Code = "UNKNOWN_OUTCOME"
	Limited     Code = "RATE_LIMITED"
	OpenCircuit Code = "CIRCUIT_OPEN"
)

type Intent struct {
	Version    int    `json:"version"`
	Client     string `json:"client_id"`
	Account    string `json:"account"`
	Broker     string `json:"broker"`
	Instrument string `json:"instrument"`
	Side       string `json:"side"`
	Qty        int64  `json:"quantity"`
	Price      int64  `json:"price_paise"`
	Product    string `json:"product"`
}
type Capability struct {
	Version int    `json:"version"`
	Broker  string `json:"broker"`
	Mode    string `json:"mode"`
	AsOf    string `json:"as_of"`
	Profile string `json:"profile"`
	Orders  string `json:"place_modify_cancel"`
	Status  string `json:"order_status"`
}
type Profile struct {
	Version  int       `json:"version"`
	Broker   string    `json:"broker"`
	Source   string    `json:"source"`
	Observed time.Time `json:"observed_at"`
	Cash     *bool     `json:"cash_enabled"`
}
type Order struct {
	ID       string    `json:"order_id"`
	Intent   Intent    `json:"intent"`
	Token    string    `json:"instrument_token"`
	State    string    `json:"state"`
	BrokerID string    `json:"broker_order_id,omitempty"`
	Filled   *int64    `json:"filled_quantity"`
	Observed time.Time `json:"observed_at,omitzero"`
}
type Command struct {
	Action  string `json:"action"`
	Client  string `json:"client_id"`
	Intent  Intent `json:"intent"`
	OrderID string `json:"order_id"`
}
type Report struct {
	Version  int       `json:"version"`
	OrderID  string    `json:"order_id"`
	BrokerID string    `json:"broker_order_id"`
	State    string    `json:"state"`
	Filled   *int64    `json:"filled_quantity"`
	Observed time.Time `json:"observed_at"`
}
type BrokerAck struct {
	Report    Report
	Ambiguous bool
}
type Adapter interface {
	Capabilities() Capability
	Profile(context.Context) (Profile, error)
	Write(context.Context, Command, Order) (BrokerAck, error)
	Status(context.Context, Order) (Report, error)
}

var brokerID = regexp.MustCompile("^[A-Za-z0-9_-]{1,40}$")

// CheckCapability validates combinations supported by the gateway's v1 modes.
func CheckCapability(c Capability) error {
	if _, e := time.Parse(time.DateOnly, c.AsOf); e != nil {
		return Invalid
	}
	if c.Version != 1 || !slices.Contains([]string{"upstox", "zerodha", "dhan", "groww"}, c.Broker) {
		return Invalid
	}
	switch c.Mode {
	case "fixture", "paper":
		if c.Profile == "simulated" && c.Orders == "simulated" && c.Status == "simulated" {
			return nil
		}
	case "live_read_only":
		if slices.Contains([]string{"remote", "unsupported"}, c.Profile) && c.Orders == "unsupported" && c.Status == "unsupported" {
			return nil
		}
	case "sandbox":
		if c.Profile == "unsupported" && c.Status == "unsupported" && (c.Orders == "unsupported" || (c.Orders == "sandbox" && c.Broker == "upstox")) {
			return nil
		}
	}
	return Unsupported
}

// CheckProfile verifies provenance and identity. A nil cash flag means unknown.
func CheckProfile(c Capability, p Profile) error {
	if e := CheckCapability(c); e != nil {
		return e
	}
	if c.Profile == "unsupported" {
		return Unsupported
	}
	if p.Version != 1 || p.Observed.IsZero() || p.Broker != c.Broker {
		return Invalid
	}
	if (c.Profile == "remote" && p.Source != "broker_profile") || (c.Profile == "simulated" && p.Source != "synthetic") {
		return Invalid
	}
	return nil
}

// CheckReport validates identifiers, state and cumulative fills against the
// order quantity. Duplicate and chronological checks require journal history.
func CheckReport(r Report, qty int64) error {
	if qty <= 0 || r.OrderID == "" || r.Version != 1 || !brokerID.MatchString(r.BrokerID) || r.Observed.IsZero() ||
		!slices.Contains([]string{"ACCEPTED", "PARTIAL", "FILLED", "CANCELLED", "CANCEL_REQUESTED", "REJECTED"}, r.State) {
		return Invalid
	}
	if r.Filled != nil && (*r.Filled < 0 || *r.Filled > qty) {
		return Invalid
	}
	switch r.State {
	case "FILLED":
		if r.Filled == nil || *r.Filled != qty {
			return Invalid
		}
	case "PARTIAL":
		if r.Filled == nil || *r.Filled <= 0 || *r.Filled >= qty {
			return Invalid
		}
	case "ACCEPTED", "REJECTED":
		if r.Filled != nil && *r.Filled != 0 {
			return Invalid
		}
	}
	return nil
}

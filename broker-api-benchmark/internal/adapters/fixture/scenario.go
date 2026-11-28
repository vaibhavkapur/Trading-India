// Package fixture is the synthetic broker environment: a scripted mock of the
// four brokers that needs no network, credentials or market data.
//
// One Mock per broker decides how each request is answered. It is driven
// either by the simulated transport (virtual time, exact and reproducible) or
// by a loopback server (real sockets, real time). Every payload is generated;
// none is a captured broker response.
package fixture

import (
	"bytes"
	"encoding/json"
	"os"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Latency describes a scripted response delay.
type Latency struct {
	Base domain.Duration `json:"base"`
	// Jitter adds a seeded uniform offset in [-Jitter, +Jitter].
	Jitter domain.Duration `json:"jitter,omitempty"`
	// TailEvery makes every N-th request slower by TailExtra, which fixes the
	// tail fraction exactly (TailEvery 50 puts 2% of requests in the tail).
	TailEvery int             `json:"tail_every,omitempty"`
	TailExtra domain.Duration `json:"tail_extra,omitempty"`
}

// REST fault kinds.
const (
	FaultExtraLatency     = "extra_latency"
	FaultRateLimited      = "rate_limited"
	FaultAuthError        = "auth_error"
	FaultPermissionDenied = "permission_denied"
	FaultServerError      = "server_error"
	FaultOmitSourceTs     = "omit_source_ts"
	FaultBadSourceTs      = "bad_source_ts"
	FaultMalformedBody    = "malformed_body"
	FaultNoData           = "no_data"
	FaultHang             = "hang"
	FaultConnectionReset  = "connection_reset"
)

// Stream fault kinds.
const (
	FaultDrop            = "drop"
	FaultStall           = "stall"
	FaultRejectHandshake = "reject_handshake"
)

// RESTFault alters responses while the run offset is in [From, To). A zero To
// means "until the end of the run".
type RESTFault struct {
	Kind string          `json:"kind"`
	From domain.Duration `json:"from"`
	To   domain.Duration `json:"to,omitempty"`
	// Operations limits the fault to some operations; empty means all.
	Operations []domain.Operation `json:"operations,omitempty"`
	// Every applies the fault to every N-th matching request only.
	Every int `json:"every,omitempty"`
	// Delay is the added latency of an extra_latency fault.
	Delay domain.Duration `json:"delay,omitempty"`
	// RetryAfter is sent with a rate_limited fault when positive.
	RetryAfter domain.Duration `json:"retry_after,omitempty"`
}

// RESTScript scripts the REST behaviour of one broker.
type RESTScript struct {
	Latency Latency `json:"latency"`
	// Connect and TLS are the handshake costs charged by the simulated
	// transport whenever it opens a connection.
	Connect domain.Duration `json:"connect,omitempty"`
	TLS     domain.Duration `json:"tls,omitempty"`
	// SourceLag is how far the source timestamp trails the mock's clock.
	SourceLag domain.Duration `json:"source_lag,omitempty"`
	Faults    []RESTFault     `json:"faults,omitempty"`
}

// StreamFault alters the tick stream. drop closes every connection at At;
// stall withholds ticks generated in [At, At+Duration); reject_handshake
// answers connection attempts in [At, At+Duration) with HTTP Status.
type StreamFault struct {
	Kind     string          `json:"kind"`
	At       domain.Duration `json:"at"`
	Duration domain.Duration `json:"duration,omitempty"`
	Status   int             `json:"status,omitempty"`
}

// StreamScript scripts the tick stream of one broker.
type StreamScript struct {
	// TickInterval is the spacing of generated ticks.
	TickInterval domain.Duration `json:"tick_interval"`
	// Delivery is the delay between generating and delivering a tick.
	Delivery Latency `json:"delivery"`
	// Connect is the handshake time charged by the simulated feed.
	Connect domain.Duration `json:"connect,omitempty"`
	// OmitSourceTs makes the feed send ticks without a source timestamp.
	OmitSourceTs bool          `json:"omit_source_ts,omitempty"`
	Faults       []StreamFault `json:"faults,omitempty"`
}

// BrokerScript scripts one broker.
type BrokerScript struct {
	REST   RESTScript   `json:"rest"`
	Stream StreamScript `json:"stream"`
}

// Scenario is a versioned fault script for a whole run.
type Scenario struct {
	SchemaVersion string                           `json:"schema_version"`
	ID            string                           `json:"id"`
	Description   string                           `json:"description"`
	Brokers       map[domain.BrokerID]BrokerScript `json:"brokers"`
}

// LoadScenario reads and validates a scenario file. Unknown fields are
// rejected so that a misspelt fault never silently does nothing.
func LoadScenario(path string) (Scenario, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return Scenario{}, domain.EF(domain.CodeSourceUnavailable, "scenario_file", "%v", err)
	}
	var s Scenario
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&s); err != nil {
		return Scenario{}, domain.EF(domain.CodeInvalidInput, "scenario_file", "%s: %v", path, err)
	}
	return s, s.Validate()
}

// Validate checks the scenario.
func (s Scenario) Validate() error {
	if s.SchemaVersion != domain.SchemaFaultScript {
		return domain.EF(domain.CodeUnsupportedSchema, "schema_version", "got %q, want %q", s.SchemaVersion, domain.SchemaFaultScript)
	}
	if !domain.ValidID(s.ID) {
		return domain.EF(domain.CodeInvalidInput, "id", "invalid scenario id %q", s.ID)
	}
	for b, bs := range s.Brokers {
		f := "brokers[" + string(b) + "]"
		if !b.Valid() {
			return domain.EF(domain.CodeInvalidInput, f, "unknown broker")
		}
		if err := bs.REST.validate(f + ".rest"); err != nil {
			return err
		}
		if err := bs.Stream.validate(f + ".stream"); err != nil {
			return err
		}
	}
	return nil
}

func (l Latency) validate(f string) error {
	if l.Base < 0 || l.Jitter < 0 || l.TailExtra < 0 || l.TailEvery < 0 {
		return domain.EF(domain.CodeInvalidInput, f, "latency values must not be negative")
	}
	if l.Jitter > l.Base {
		return domain.EF(domain.CodeInvalidInput, f+".jitter", "must not exceed base, or the delay could be negative")
	}
	return nil
}

func (r RESTScript) validate(f string) error {
	if err := r.Latency.validate(f + ".latency"); err != nil {
		return err
	}
	if r.Connect < 0 || r.TLS < 0 || r.SourceLag < 0 {
		return domain.EF(domain.CodeInvalidInput, f, "connect, tls and source_lag must not be negative")
	}
	for i, ft := range r.Faults {
		ff := f + ".faults[" + itoa(i) + "]"
		switch ft.Kind {
		case FaultExtraLatency:
			if ft.Delay <= 0 {
				return domain.EF(domain.CodeInvalidInput, ff+".delay", "extra_latency needs a positive delay")
			}
		case FaultRateLimited, FaultAuthError, FaultPermissionDenied, FaultServerError, FaultOmitSourceTs,
			FaultBadSourceTs, FaultMalformedBody, FaultNoData, FaultHang, FaultConnectionReset:
		default:
			return domain.EF(domain.CodeInvalidInput, ff+".kind", "unknown REST fault %q", ft.Kind)
		}
		if ft.From < 0 || (ft.To != 0 && ft.To <= ft.From) {
			return domain.EF(domain.CodeInvalidInput, ff, "need 0 <= from < to")
		}
		if ft.Every < 0 || ft.RetryAfter < 0 {
			return domain.EF(domain.CodeInvalidInput, ff, "every and retry_after must not be negative")
		}
		for _, op := range ft.Operations {
			if !op.Valid() || op.IsStream() {
				return domain.EF(domain.CodeInvalidInput, ff+".operations", "%q is not a REST operation", op)
			}
		}
	}
	return nil
}

func (s StreamScript) validate(f string) error {
	if s.TickInterval == 0 && len(s.Faults) == 0 && s.Delivery == (Latency{}) {
		return nil // no stream scripted for this broker
	}
	if s.TickInterval.D() < 10*time.Millisecond {
		return domain.EF(domain.CodeInvalidInput, f+".tick_interval", "must be at least 10ms")
	}
	if err := s.Delivery.validate(f + ".delivery"); err != nil {
		return err
	}
	if s.Delivery.TailEvery != 0 {
		return domain.EF(domain.CodeInvalidInput, f+".delivery", "tail_every is not supported for streams")
	}
	// Ticks must be delivered in order.
	if 2*s.Delivery.Jitter >= s.TickInterval {
		return domain.EF(domain.CodeInvalidInput, f+".delivery.jitter", "must be below half the tick interval")
	}
	if s.Connect < 0 {
		return domain.EF(domain.CodeInvalidInput, f+".connect", "must not be negative")
	}
	for i, ft := range s.Faults {
		ff := f + ".faults[" + itoa(i) + "]"
		if ft.At < 0 {
			return domain.EF(domain.CodeInvalidInput, ff+".at", "must not be negative")
		}
		switch ft.Kind {
		case FaultDrop:
		case FaultStall:
			if ft.Duration <= 0 {
				return domain.EF(domain.CodeInvalidInput, ff+".duration", "stall needs a positive duration")
			}
		case FaultRejectHandshake:
			if ft.Duration <= 0 {
				return domain.EF(domain.CodeInvalidInput, ff+".duration", "reject_handshake needs a positive duration")
			}
			if ft.Status < 400 || ft.Status > 599 {
				return domain.EF(domain.CodeInvalidInput, ff+".status", "must be an HTTP error status")
			}
		default:
			return domain.EF(domain.CodeInvalidInput, ff+".kind", "unknown stream fault %q", ft.Kind)
		}
	}
	return nil
}

func itoa(i int) string {
	b, _ := json.Marshal(i)
	return string(b)
}

// active reports whether the fault window covers the offset.
func (f RESTFault) active(offset time.Duration, op domain.Operation) bool {
	if offset < f.From.D() || (f.To != 0 && offset >= f.To.D()) {
		return false
	}
	if len(f.Operations) == 0 {
		return true
	}
	for _, o := range f.Operations {
		if o == op {
			return true
		}
	}
	return false
}

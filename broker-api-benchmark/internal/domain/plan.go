package domain

import (
	"regexp"
	"time"
)

// Limits that keep a plan bounded. They cap memory (samples are held for the
// paired analysis) and stop absurd configurations early.
const (
	MaxSlotsPerPlan = 200_000
	MinSlotInterval = 10 * time.Millisecond
	MaxProbeTimeout = 60 * time.Second
)

var idPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,63}$`)

// ValidID reports whether s is usable as a stable identifier.
func ValidID(s string) bool { return idPattern.MatchString(s) }

// Rate is "at most MaxRequests per Per". Probes are paced evenly, one every
// Per/MaxRequests, rather than sent in bursts.
type Rate struct {
	MaxRequests int      `json:"max_requests"`
	Per         Duration `json:"per"`
}

// Interval is the spacing between consecutive observation slots.
func (r Rate) Interval() time.Duration {
	if r.MaxRequests <= 0 {
		return 0
	}
	return r.Per.D() / time.Duration(r.MaxRequests)
}

// PerSecond is the rate in requests per second.
func (r Rate) PerSecond() float64 {
	if r.Per <= 0 {
		return 0
	}
	return float64(r.MaxRequests) / r.Per.D().Seconds()
}

// RateBudget is a documented provider limit: at most MaxRequests in any
// interval of length Window.
type RateBudget struct {
	MaxRequests int      `json:"max_requests"`
	Window      Duration `json:"window"`
}

// PerSecond is the long-run rate the budget allows.
func (b RateBudget) PerSecond() float64 {
	if b.Window <= 0 {
		return 0
	}
	return float64(b.MaxRequests) / b.Window.D().Seconds()
}

// Window is the observation window of a plan. Samples taken during Warmup are
// recorded but excluded from every statistic.
type Window struct {
	Duration Duration `json:"duration"`
	Warmup   Duration `json:"warmup"`
}

// ConnPolicy selects connection reuse for REST probes. Brokers are only
// compared under the same policy.
type ConnPolicy string

const (
	// ConnReuse keeps one connection alive; DNS/connect/TLS are measured only
	// when a connection is established.
	ConnReuse ConnPolicy = "reuse"
	// ConnFresh opens a new connection for every probe.
	ConnFresh ConnPolicy = "fresh"
)

// StreamPlan holds the parameters of a streaming (websocket) workload.
type StreamPlan struct {
	// StaleAfter: a connection that delivers nothing for this long is treated
	// as stalled and is closed and re-established.
	StaleAfter Duration `json:"stale_after"`
	// BackoffInitial and BackoffMax bound the exponential reconnect backoff.
	BackoffInitial Duration `json:"backoff_initial"`
	BackoffMax     Duration `json:"backoff_max"`
}

// ProbePlan is the contract ProbePlan(endpoint, rate, window): one read-only
// workload that is applied identically to every broker in the run.
type ProbePlan struct {
	SchemaVersion string    `json:"schema_version"`
	ID            string    `json:"id"`
	Endpoint      Operation `json:"endpoint"`
	// Rate is the request rate for REST plans and the maximum connection
	// attempt rate for streaming plans.
	Rate   Rate   `json:"rate"`
	Window Window `json:"window"`
	// Phase delays the first slot so plans that share a rate budget interleave.
	Phase      Duration    `json:"phase,omitempty"`
	Timeout    Duration    `json:"timeout"`
	Connection ConnPolicy  `json:"connection,omitempty"`
	Stream     *StreamPlan `json:"stream,omitempty"`
}

// Slots is the number of observation slots in warmup plus window.
func (p ProbePlan) Slots() int {
	iv := p.Rate.Interval()
	if iv <= 0 {
		return 0
	}
	return int((p.Window.Warmup.D() + p.Window.Duration.D()) / iv)
}

// Validate checks the plan in isolation. Rate budgets are checked separately
// because they depend on the brokers in the run.
func (p ProbePlan) Validate() error {
	if p.SchemaVersion != SchemaProbePlan {
		return EF(CodeUnsupportedSchema, "schema_version", "got %q, want %q", p.SchemaVersion, SchemaProbePlan)
	}
	if !ValidID(p.ID) {
		return EF(CodeInvalidInput, "id", "%q must match %s", p.ID, idPattern)
	}
	f := func(name string) string { return "plan[" + p.ID + "]." + name }
	if !p.Endpoint.Valid() {
		return EF(CodeInvalidInput, f("endpoint"), "unknown operation %q", p.Endpoint)
	}
	if p.Rate.MaxRequests < 1 {
		return EF(CodeInvalidInput, f("rate.max_requests"), "must be at least 1")
	}
	if p.Rate.Per <= 0 {
		return EF(CodeInvalidInput, f("rate.per"), "must be positive")
	}
	if iv := p.Rate.Interval(); iv < MinSlotInterval {
		return EF(CodeInvalidInput, f("rate"), "slot interval %s is below the minimum %s", iv, MinSlotInterval)
	}
	if p.Window.Duration <= 0 {
		return EF(CodeInvalidInput, f("window.duration"), "must be positive")
	}
	if p.Window.Warmup < 0 {
		return EF(CodeInvalidInput, f("window.warmup"), "must not be negative")
	}
	if p.Phase < 0 {
		return EF(CodeInvalidInput, f("phase"), "must not be negative")
	}
	if n := p.Slots(); n < 1 || n > MaxSlotsPerPlan {
		return EF(CodeInvalidInput, f("window"), "plan has %d slots, want 1..%d", n, MaxSlotsPerPlan)
	}
	if p.Timeout <= 0 || p.Timeout.D() > MaxProbeTimeout {
		return EF(CodeInvalidInput, f("timeout"), "must be in (0, %s]", MaxProbeTimeout)
	}
	if p.Endpoint.IsStream() {
		if p.Stream == nil {
			return EF(CodeInvalidInput, f("stream"), "required for %s", p.Endpoint)
		}
		if p.Connection != "" {
			return EF(CodeInvalidInput, f("connection"), "not applicable to %s", p.Endpoint)
		}
		s := p.Stream
		if s.StaleAfter <= 0 {
			return EF(CodeInvalidInput, f("stream.stale_after"), "must be positive")
		}
		if s.BackoffInitial <= 0 || s.BackoffMax < s.BackoffInitial {
			return EF(CodeInvalidInput, f("stream.backoff"), "need 0 < backoff_initial <= backoff_max")
		}
		return nil
	}
	if p.Stream != nil {
		return EF(CodeInvalidInput, f("stream"), "only valid for %s", OpWSTicks)
	}
	if p.Connection != ConnReuse && p.Connection != ConnFresh {
		return EF(CodeInvalidInput, f("connection"), "must be %q or %q", ConnReuse, ConnFresh)
	}
	return nil
}

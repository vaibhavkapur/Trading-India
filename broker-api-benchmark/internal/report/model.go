// Package report turns the raw outcome of a run into the stored summary: per
// broker coverage, error rates, percentile summaries, paired comparisons and
// the caveats needed to read them. It also renders the summary as Markdown and
// compares two stored summaries.
//
// A summary holds aggregates only. It contains no response body, credential or
// account identifier, so it can be stored and shared as is.
package report

import (
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Summary is the stored result of one run (schema benchmark_report/v1).
type Summary struct {
	SchemaVersion string             `json:"schema_version"`
	Metadata      domain.RunMetadata `json:"metadata"`
	// Caveats must be read before any number in the report is used.
	Caveats     []Caveat     `json:"caveats"`
	REST        []RESTPlan   `json:"rest"`
	Streams     []StreamPlan `json:"streams"`
	RateUsage   []RateUsage  `json:"rate_usage"`
	Assumptions []Assumption `json:"assumptions"`
}

// Caveat codes.
const (
	CaveatFixtureData        = "FIXTURE_DATA"
	CaveatSimulatedTime      = "SIMULATED_TIME"
	CaveatUnverifiedEndpoint = "UNVERIFIED_ENDPOINT"
	CaveatClockNotComparable = "CLOCK_NOT_COMPARABLE"
	CaveatRunIncomplete      = "RUN_INCOMPLETE"
	CaveatOutsideSession     = "OUTSIDE_CASH_SESSION"
	CaveatBrokerHalted       = "BROKER_HALTED"
	CaveatLowCoverage        = "LOW_COVERAGE"
	CaveatUnreliableQuantile = "UNRELIABLE_QUANTILE"
	CaveatSourceTsMissing    = "SOURCE_TIMESTAMP_MISSING"
	CaveatUnrecoveredOutage  = "UNRECOVERED_OUTAGE"
	CaveatBudgetExceeded     = "RATE_BUDGET_EXCEEDED"
)

// LowCoverageBelow is the coverage ratio under which a broker's numbers are
// flagged: the missing slots may not be missing at random.
const LowCoverageBelow = 0.95

// Caveat is a machine-readable warning attached to a report.
type Caveat struct {
	Code string `json:"code"`
	// Scope names what the caveat applies to, for example "rest-full/dhan";
	// it is empty for the whole report.
	Scope   string `json:"scope,omitempty"`
	Message string `json:"message"`
}

// Assumption is one documented assumption behind the numbers.
type Assumption struct {
	ID        string `json:"id"`
	Text      string `json:"text"`
	SourceURL string `json:"source_url,omitempty"`
	// Verification is "verified", "unverified" or "" for design decisions.
	Verification string `json:"verification,omitempty"`
	CheckedOn    string `json:"checked_on,omitempty"`
}

// Proportion is k of n with a Wilson confidence interval. Rate and the bounds
// are nil when n is zero: an unknown rate is never reported as 0.
type Proportion struct {
	Count  int64    `json:"count"`
	Total  int64    `json:"total"`
	Rate   *float64 `json:"rate"`
	CILow  *float64 `json:"ci_low"`
	CIHigh *float64 `json:"ci_high"`
}

// RESTPlan reports one REST plan across brokers.
type RESTPlan struct {
	Plan domain.ProbePlan `json:"plan"`
	// Equivalence states why the brokers' numbers may be compared and where
	// they may not.
	Equivalence []string           `json:"equivalence"`
	Brokers     []RESTBroker       `json:"brokers"`
	Comparisons []PairedComparison `json:"comparisons"`
	NotCompared []NotCompared      `json:"not_compared"`
}

// SourceTs reports how often successful responses carried a usable source
// timestamp. For an endpoint of kind "none" all three counts are zero.
type SourceTs struct {
	Kind         domain.SourceTsKind `json:"kind"`
	Field        string              `json:"field,omitempty"`
	ResolutionNs int64               `json:"resolution_ns"`
	Present      int64               `json:"present"`
	Missing      int64               `json:"missing"`
	Invalid      int64               `json:"invalid"`
}

// RESTBroker reports one broker within a REST plan. Every count and statistic
// excludes warm-up; Coverage keeps both.
type RESTBroker struct {
	Broker           domain.BrokerID `json:"broker"`
	Endpoint         string          `json:"endpoint"`
	EndpointVerified bool            `json:"endpoint_verified"`
	Coverage         domain.Coverage `json:"coverage"`
	// CoverageRatio is successful requests over scheduled slots.
	CoverageRatio *float64 `json:"coverage_ratio"`
	// StatusCounts classifies every measured request.
	StatusCounts map[domain.Status]int64 `json:"status_counts"`
	// ErrorRate is the share of measured requests that did not succeed.
	ErrorRate Proportion `json:"error_rate"`
	// RateLimited and AuthErrors are reported separately because they mean
	// different things: the first is the benchmark's load, the second its
	// credentials.
	RateLimited int64    `json:"rate_limited"`
	AuthErrors  int64    `json:"auth_errors"`
	SourceTs    SourceTs `json:"source_ts"`
	// Metrics holds rtt and ttfb (successful requests), dns, connect and tls
	// (requests where the phase was measured), quote_age (successful
	// requests with a source timestamp) and schedule_lag (all requests).
	Metrics    []domain.PercentileSummary `json:"metrics"`
	Halted     bool                       `json:"halted"`
	HaltReason string                     `json:"halt_reason,omitempty"`
}

// Metric returns the summary of one metric, or nil.
func (b RESTBroker) Metric(name string) *domain.PercentileSummary { return findMetric(b.Metrics, name) }

func findMetric(ms []domain.PercentileSummary, name string) *domain.PercentileSummary {
	for i := range ms {
		if ms[i].Metric == name {
			return &ms[i]
		}
	}
	return nil
}

// Conclusions of a paired comparison.
const (
	ConclusionALower        = "a_lower"
	ConclusionBLower        = "b_lower"
	ConclusionInconclusive  = "inconclusive"
	ConclusionTooFewPairs   = "insufficient_pairs"
	ConclusionNoCommonSlots = "no_pairs"
)

// PairedComparison compares two brokers on the slots in which both succeeded.
// The difference is A minus B.
type PairedComparison struct {
	Metric string          `json:"metric"`
	A      domain.BrokerID `json:"a"`
	B      domain.BrokerID `json:"b"`
	Pairs  int64           `json:"pairs"`
	// MedianDiffNs and its confidence interval; nil when unknown.
	MedianDiffNs    *int64  `json:"median_diff_ns"`
	CILowNs         *int64  `json:"ci_low_ns"`
	CIHighNs        *int64  `json:"ci_high_ns"`
	ConfidenceLevel float64 `json:"confidence_level"`
	ALower          int64   `json:"a_lower"`
	BLower          int64   `json:"b_lower"`
	Ties            int64   `json:"ties"`
	// Conclusion is "a_lower" or "b_lower" only when the confidence interval
	// of the median difference excludes zero.
	Conclusion string `json:"conclusion"`
}

// NotCompared records a comparison that was deliberately not made.
type NotCompared struct {
	Metric string          `json:"metric"`
	A      domain.BrokerID `json:"a"`
	B      domain.BrokerID `json:"b"`
	Reason string          `json:"reason"`
}

// StreamPlan reports one tick-stream plan across brokers.
type StreamPlan struct {
	Plan    domain.ProbePlan `json:"plan"`
	Brokers []StreamBroker   `json:"brokers"`
}

// Outage is one loss of the stream. Recovery and blackout stay nil when the
// window ended before the stream came back or no tick preceded the outage.
type Outage struct {
	Cause       string `json:"cause"`
	DetectedNs  int64  `json:"detected_ns"`
	LastTickNs  *int64 `json:"last_tick_ns"`
	RecoveredNs *int64 `json:"recovered_ns"`
	Attempts    int    `json:"attempts"`
	// RecoveryNs is detection to first tick after reconnecting.
	RecoveryNs *int64 `json:"recovery_ns"`
	// BlackoutNs is last tick before the outage to first tick after it: the
	// time a consumer of the feed had no fresh data.
	BlackoutNs *int64 `json:"blackout_ns"`
}

// StreamBroker reports one broker within a stream plan. Tick statistics
// exclude warm-up; connection attempts and outages cover the whole run.
type StreamBroker struct {
	Broker              domain.BrokerID         `json:"broker"`
	ConnectAttempts     int64                   `json:"connect_attempts"`
	ConnectStatusCounts map[domain.Status]int64 `json:"connect_status_counts"`
	Ticks               int64                   `json:"ticks"`
	TicksWithSourceTs   int64                   `json:"ticks_with_source_ts"`
	TicksNoSourceTs     int64                   `json:"ticks_without_source_ts"`
	// MissedTicks counts sequence numbers skipped between received ticks. It
	// is nil when the feed sends no sequence numbers.
	MissedTicks        *int64   `json:"missed_ticks"`
	Outages            []Outage `json:"outages"`
	UnrecoveredOutages int64    `json:"unrecovered_outages"`
	// Metrics holds tick_age, tick_gap, ws_connect, ws_recovery, ws_blackout.
	Metrics    []domain.PercentileSummary `json:"metrics"`
	Halted     bool                       `json:"halted"`
	HaltReason string                     `json:"halt_reason,omitempty"`
}

// Metric returns the summary of one metric, or nil.
func (b StreamBroker) Metric(name string) *domain.PercentileSummary {
	return findMetric(b.Metrics, name)
}

// BudgetUse compares the requests sent with one documented budget.
type BudgetUse struct {
	MaxRequests int             `json:"max_requests"`
	Window      domain.Duration `json:"window"`
	// EnforcedWindow is the stretched window the client applied to itself.
	EnforcedWindow domain.Duration `json:"enforced_window"`
	// PeakInWindow is the most requests granted in any documented window.
	PeakInWindow         int  `json:"peak_in_window"`
	PeakInEnforcedWindow int  `json:"peak_in_enforced_window"`
	Within               bool `json:"within"`
}

// RateUsage reports the use of one rate group of one broker.
type RateUsage struct {
	Broker         domain.BrokerID `json:"broker"`
	Group          string          `json:"group"`
	Requests       int64           `json:"requests"`
	BudgetVerified bool            `json:"budget_verified"`
	Budgets        []BudgetUse     `json:"budgets"`
}

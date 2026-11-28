package domain

// QuantileEstimate is one quantile of a distribution with a distribution-free
// confidence interval. Nil fields mean the value could not be estimated.
type QuantileEstimate struct {
	Quantile float64 `json:"quantile"`
	ValueNs  *int64  `json:"value_ns"`
	// CILowNs and CIHighNs bound the quantile at the summary's confidence
	// level. Either is nil when the sample is too small to attain the bound.
	CILowNs  *int64 `json:"ci_low_ns"`
	CIHighNs *int64 `json:"ci_high_ns"`
	// Reliable is false when too few samples lie beyond the quantile for the
	// estimate to be trusted; Caveat then says why.
	Reliable bool   `json:"reliable"`
	Caveat   string `json:"caveat,omitempty"`
}

// PercentileSummary is the contract PercentileSummary: p50/p95/p99 of one
// metric, computed from an HDR histogram.
type PercentileSummary struct {
	SchemaVersion string `json:"schema_version"`
	Metric        string `json:"metric"`
	Unit          string `json:"unit"`
	Count         int64  `json:"count"`
	// MinNs and MaxNs are exact; MeanNs and the quantiles carry the histogram
	// precision given by SignificantFigures.
	MinNs  *int64           `json:"min_ns"`
	MaxNs  *int64           `json:"max_ns"`
	MeanNs *int64           `json:"mean_ns"`
	P50    QuantileEstimate `json:"p50"`
	P95    QuantileEstimate `json:"p95"`
	P99    QuantileEstimate `json:"p99"`

	ConfidenceLevel    float64 `json:"confidence_level"`
	SignificantFigures int     `json:"significant_figures"`
	// ExcludedNegative and ExcludedOutOfRange count observations that could
	// not be recorded. They are reported, never clamped into range.
	ExcludedNegative   int64 `json:"excluded_negative"`
	ExcludedOutOfRange int64 `json:"excluded_out_of_range"`
}

// Metric names used in summaries.
const (
	MetricRTT         = "rtt"
	MetricTTFB        = "ttfb"
	MetricDNS         = "dns"
	MetricConnect     = "connect"
	MetricTLS         = "tls"
	MetricQuoteAge    = "quote_age"
	MetricScheduleLag = "schedule_lag"
	MetricTickAge     = "tick_age"
	MetricTickGap     = "tick_gap"
	MetricWSConnect   = "ws_connect"
	MetricWSRecovery  = "ws_recovery"
	MetricWSBlackout  = "ws_blackout"
)

// ClockQuality records what is known about the clocks behind a run. Round-trip
// times use the monotonic clock and need no synchronisation; ages compare the
// local wall clock with a source clock and are only as good as their sync.
type ClockQuality struct {
	// MonotonicSource is "go-runtime-monotonic" or "virtual".
	MonotonicSource string `json:"monotonic_source"`
	// MonotonicGranularityNs is the smallest non-zero step observed between
	// two consecutive readings; nil for the virtual clock, which is exact.
	MonotonicGranularityNs *int64 `json:"monotonic_granularity_ns"`
	// ReadOverheadNs is the mean cost of one clock reading; nil when virtual.
	ReadOverheadNs *int64 `json:"read_overhead_ns"`
	// WallSync says how the local wall clock relates to the source clock:
	// "same_clock" (fixture), "operator_declared" or "unknown".
	WallSync string `json:"wall_sync"`
	// WallOffsetBoundNs is the declared bound on |local - source| offset, nil
	// when unknown.
	WallOffsetBoundNs *int64 `json:"wall_offset_bound_ns"`
	// RequiredMaxOffsetNs is the configured requirement for age metrics.
	RequiredMaxOffsetNs int64 `json:"required_max_offset_ns"`
	// AgeComparable is true only when the offset bound is known and within
	// the requirement. Ages are still reported when false, with a caveat.
	AgeComparable bool `json:"age_comparable"`
}

// Wall-clock sync descriptions.
const (
	WallSyncSameClock        = "same_clock"
	WallSyncOperatorDeclared = "operator_declared"
	WallSyncUnknown          = "unknown"
)

// ToolInfo identifies the build and environment that produced a run.
type ToolInfo struct {
	Name      string `json:"name"`
	Version   string `json:"version"`
	GoVersion string `json:"go_version"`
	GOOS      string `json:"goos"`
	GOARCH    string `json:"goarch"`
	NumCPU    int    `json:"num_cpu"`
}

// BrokerRunInfo describes how one broker was reached. It holds the host only:
// no credential, no account identifier and no query string.
type BrokerRunInfo struct {
	Broker BrokerID `json:"broker"`
	// Host is the scheme and host probed, for example "sim://zerodha".
	Host string `json:"host"`
	// CredentialSource is "fixture" or "env"; the credential is never stored.
	CredentialSource string `json:"credential_source"`
	SessionID        string `json:"session_id,omitempty"`
}

// RunMetadata is the contract RunMetadata: everything needed to interpret and
// reproduce a run.
type RunMetadata struct {
	SchemaVersion string `json:"schema_version"`
	RunID         string `json:"run_id"`
	Mode          Mode   `json:"mode"`
	// Transport is "simulated", "loopback" or "live".
	Transport string `json:"transport"`
	Seed      uint64 `json:"seed"`
	// ConfigSHA256 is the digest of the resolved run configuration.
	ConfigSHA256 string `json:"config_sha256"`
	ScenarioID   string `json:"scenario_id,omitempty"`

	// StartedAt and FinishedAt are RFC 3339 UTC. In simulated transport they
	// are virtual times, which makes a rerun byte-identical.
	StartedAt  string `json:"started_at"`
	FinishedAt string `json:"finished_at"`
	// StartedAtIST presents the start in Asia/Kolkata for session context.
	StartedAtIST string `json:"started_at_ist"`
	// InsideCashSession reports whether the whole run fell inside the regular
	// NSE/BSE cash session (Mon-Fri 09:15-15:30 IST). Holidays are not known.
	InsideCashSession bool `json:"inside_cash_session"`

	Complete         bool   `json:"complete"`
	IncompleteReason string `json:"incomplete_reason,omitempty"`

	Tool       ToolInfo        `json:"tool"`
	Clock      ClockQuality    `json:"clock"`
	Brokers    []BrokerRunInfo `json:"brokers"`
	Plans      []ProbePlan     `json:"plans"`
	Instrument InstrumentRef   `json:"instrument"`
	// MaxBudgetUtilization is the share of each documented rate budget the
	// run was allowed to use.
	MaxBudgetUtilization float64 `json:"max_budget_utilization"`
}

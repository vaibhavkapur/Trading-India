// Package domain holds the versioned data contracts of the benchmark. It has no
// I/O and no dependency on any transport, broker adapter or clock.
package domain

import "sort"

// Schema versions. Every persisted or exchanged document carries one of these
// and is rejected at the boundary when the version is not understood.
const (
	SchemaProbePlan         = "probe_plan/v1"
	SchemaSample            = "sample/v1"
	SchemaRunMetadata       = "run_metadata/v1"
	SchemaPercentileSummary = "percentile_summary/v1"
	SchemaReport            = "benchmark_report/v1"
	SchemaComparison        = "run_comparison/v1"
	SchemaRunConfig         = "run_config/v1"
	SchemaFaultScript       = "fault_script/v1"
	SchemaInstrumentMaster  = "instrument_master/v1"
	SchemaAuthSessions      = "auth_sessions/v1"
	SchemaValidationReport  = "validation_report/v1"
	SchemaCapabilityMatrix  = "capability_matrix/v1"
)

// BrokerID identifies one of the four supported brokers.
type BrokerID string

const (
	Dhan    BrokerID = "dhan"
	Groww   BrokerID = "groww"
	Upstox  BrokerID = "upstox"
	Zerodha BrokerID = "zerodha"
)

// AllBrokers lists the known brokers in stable (alphabetical) order.
func AllBrokers() []BrokerID { return []BrokerID{Dhan, Groww, Upstox, Zerodha} }

// Valid reports whether b is a known broker.
func (b BrokerID) Valid() bool {
	switch b {
	case Dhan, Groww, Upstox, Zerodha:
		return true
	}
	return false
}

// SortBrokers returns a sorted copy.
func SortBrokers(in []BrokerID) []BrokerID {
	out := append([]BrokerID(nil), in...)
	sort.Slice(out, func(i, j int) bool { return out[i] < out[j] })
	return out
}

// Operation is a broker-neutral, read-only workload. Each broker adapter maps
// an operation to its own endpoint; only operations are compared across
// brokers, never raw endpoints.
type Operation string

const (
	// OpQuoteLTP reads the last traded price of one instrument.
	OpQuoteLTP Operation = "quote_ltp"
	// OpQuoteFull reads the full quote snapshot of one instrument.
	OpQuoteFull Operation = "quote_full"
	// OpWSTicks subscribes to a streaming tick feed for one instrument.
	OpWSTicks Operation = "ws_ticks"
)

// Valid reports whether o is a known operation.
func (o Operation) Valid() bool {
	switch o {
	case OpQuoteLTP, OpQuoteFull, OpWSTicks:
		return true
	}
	return false
}

// IsStream reports whether the operation is a streaming workload.
func (o Operation) IsStream() bool { return o == OpWSTicks }

// Mode is the execution mode from the shared engineering contract.
type Mode string

const (
	ModeFixture      Mode = "fixture"
	ModePaper        Mode = "paper"
	ModeSandbox      Mode = "sandbox"
	ModeLiveReadOnly Mode = "live_read_only"
)

// Status classifies the outcome of one probe attempt. Rate limiting and
// authentication failures are deliberately distinct classes.
type Status string

const (
	StatusOK                Status = "ok"
	StatusNoData            Status = "no_data"
	StatusRateLimited       Status = "rate_limited"
	StatusAuthError         Status = "auth_error"
	StatusPermissionDenied  Status = "permission_denied"
	StatusClientError       Status = "client_error"
	StatusServerError       Status = "server_error"
	StatusTimeout           Status = "timeout"
	StatusNetworkError      Status = "network_error"
	StatusMalformedResponse Status = "malformed_response"
	StatusCanceled          Status = "canceled"
)

// AllStatuses lists every status in report order.
func AllStatuses() []Status {
	return []Status{
		StatusOK, StatusNoData, StatusRateLimited, StatusAuthError, StatusPermissionDenied,
		StatusClientError, StatusServerError, StatusTimeout, StatusNetworkError,
		StatusMalformedResponse, StatusCanceled,
	}
}

// Valid reports whether s is a known status.
func (s Status) Valid() bool {
	for _, k := range AllStatuses() {
		if s == k {
			return true
		}
	}
	return false
}

// IsAuthFailure reports whether the status means the credential or its
// entitlement was rejected. Streams fail closed on repeated auth failures.
func (s Status) IsAuthFailure() bool {
	return s == StatusAuthError || s == StatusPermissionDenied
}

// SourceTsKind says what a source timestamp refers to. Ages computed from
// different kinds are not comparable and the report never mixes them.
type SourceTsKind string

const (
	// SourceTsNone means the endpoint does not supply a source timestamp.
	SourceTsNone SourceTsKind = "none"
	// SourceTsQuoteTime is the exchange/feed time of the quote packet.
	SourceTsQuoteTime SourceTsKind = "quote_time"
	// SourceTsLastTradeTime is the time of the last trade.
	SourceTsLastTradeTime SourceTsKind = "last_trade_time"
)

// Valid reports whether k is a known kind.
func (k SourceTsKind) Valid() bool {
	return k == SourceTsNone || k == SourceTsQuoteTime || k == SourceTsLastTradeTime
}

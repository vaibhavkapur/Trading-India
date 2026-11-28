package domain

// Phases breaks one HTTP exchange into the parts that could be measured. A nil
// field means "not measured" (for example DNS on a reused connection or for an
// IP-literal host); it never means zero.
type Phases struct {
	DNSNs      *int64 `json:"dns_ns"`
	ConnectNs  *int64 `json:"connect_ns"`
	TLSNs      *int64 `json:"tls_ns"`
	TTFBNs     *int64 `json:"ttfb_ns"`
	ConnReused *bool  `json:"conn_reused"`
}

// Sample is the contract Sample(start_ns, end_ns, source_ts, status): one
// request that was actually sent. Slots that were scheduled but not sent are
// counted in Coverage instead, so a Sample never carries invented timings.
type Sample struct {
	SchemaVersion string    `json:"schema_version"`
	RunID         string    `json:"run_id"`
	PlanID        string    `json:"plan_id"`
	Broker        BrokerID  `json:"broker"`
	Operation     Operation `json:"operation"`
	// Slot is the observation slot index; samples of different brokers with
	// the same slot form a pair.
	Slot int `json:"slot"`
	// CorrelationID is run/plan/broker/slot. It contains no account data.
	CorrelationID string `json:"correlation_id"`
	Warmup        bool   `json:"warmup"`

	// IntendedNs, StartNs and EndNs are monotonic nanoseconds since the run
	// epoch: when the slot was scheduled, when the request started and when
	// the response body had been read completely.
	IntendedNs int64 `json:"intended_ns"`
	StartNs    int64 `json:"start_ns"`
	EndNs      int64 `json:"end_ns"`
	// ObservedAtUnixNs is the local wall-clock receive time (UTC).
	ObservedAtUnixNs int64 `json:"observed_at_unix_ns"`

	// SourceTsUnixNs is the timestamp supplied by the source, or nil when the
	// source supplied none. It is never derived from local time.
	SourceTsUnixNs *int64       `json:"source_ts_unix_ns"`
	SourceTsKind   SourceTsKind `json:"source_ts_kind"`
	// SourceTsInvalid is set when the source sent a timestamp that could not
	// be parsed or was a sentinel; SourceTsUnixNs stays nil in that case.
	SourceTsInvalid bool `json:"source_ts_invalid,omitempty"`

	Status     Status `json:"status"`
	HTTPStatus *int   `json:"http_status"`
	Phases     Phases `json:"phases"`
}

// RTTNs is the round-trip time of the exchange.
func (s Sample) RTTNs() int64 { return s.EndNs - s.StartNs }

// ScheduleLagNs is how late the request started relative to its slot.
func (s Sample) ScheduleLagNs() int64 { return s.StartNs - s.IntendedNs }

// QuoteAgeNs is local receive time minus source timestamp. ok is false when
// the source supplied no usable timestamp. The value may be negative when the
// local clock is behind the source clock; callers must not clamp it.
func (s Sample) QuoteAgeNs() (age int64, ok bool) {
	if s.SourceTsUnixNs == nil {
		return 0, false
	}
	return s.ObservedAtUnixNs - *s.SourceTsUnixNs, true
}

// Validate checks the invariants of a sample at an ingestion boundary.
func (s Sample) Validate() error {
	if s.SchemaVersion != SchemaSample {
		return EF(CodeUnsupportedSchema, "schema_version", "got %q, want %q", s.SchemaVersion, SchemaSample)
	}
	if !s.Broker.Valid() {
		return EF(CodeInvalidInput, "broker", "unknown broker %q", s.Broker)
	}
	if !s.Operation.Valid() {
		return EF(CodeInvalidInput, "operation", "unknown operation %q", s.Operation)
	}
	if !s.Status.Valid() {
		return EF(CodeInvalidInput, "status", "unknown status %q", s.Status)
	}
	if s.Slot < 0 {
		return EF(CodeInvalidInput, "slot", "must not be negative")
	}
	if s.EndNs < s.StartNs {
		return EF(CodeInvalidInput, "end_ns", "end %d precedes start %d", s.EndNs, s.StartNs)
	}
	if !s.SourceTsKind.Valid() {
		return EF(CodeInvalidInput, "source_ts_kind", "unknown kind %q", s.SourceTsKind)
	}
	if s.SourceTsUnixNs != nil && s.SourceTsKind == SourceTsNone {
		return EF(CodeInvalidInput, "source_ts_kind", "a source timestamp needs a kind")
	}
	if s.SourceTsUnixNs != nil && s.SourceTsInvalid {
		return EF(CodeInvalidInput, "source_ts_invalid", "an invalid source timestamp must not be kept")
	}
	return nil
}

// Coverage accounts for every scheduled slot of one broker in one plan, so
// that omitted work is visible instead of silently missing.
type Coverage struct {
	// Scheduled is every slot in warmup plus window.
	Scheduled int64 `json:"scheduled"`
	// ScheduledMeasured is the slots after warmup.
	ScheduledMeasured int64 `json:"scheduled_measured"`
	// Sent is the requests actually sent, including warmup.
	Sent int64 `json:"sent"`
	// Measured is the requests sent after warmup.
	Measured int64 `json:"measured"`
	// OK is the measured requests that succeeded.
	OK int64 `json:"ok"`
	// SkippedOverrun: the slot had passed before it could start, because an
	// earlier probe or the rate limiter was still occupying the stream.
	SkippedOverrun int64 `json:"skipped_overrun"`
	// SkippedBackoff: the slot fell inside a rate-limit backoff.
	SkippedBackoff int64 `json:"skipped_backoff"`
	// SkippedHalted: the stream had failed closed after auth failures.
	SkippedHalted int64 `json:"skipped_halted"`
	// SkippedCanceled: the run was canceled before the slot.
	SkippedCanceled int64 `json:"skipped_canceled"`
}

// Ratio is OK divided by ScheduledMeasured, or nil when nothing was scheduled.
func (c Coverage) Ratio() *float64 {
	if c.ScheduledMeasured == 0 {
		return nil
	}
	r := float64(c.OK) / float64(c.ScheduledMeasured)
	return &r
}

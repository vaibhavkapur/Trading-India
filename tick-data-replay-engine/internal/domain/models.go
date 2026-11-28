package domain

import "time"

// ExecutionMode enforces the repository-wide mode contract.
type ExecutionMode string

const (
	ModeFixture      ExecutionMode = "fixture"
	ModePaper        ExecutionMode = "paper"
	ModeSandbox      ExecutionMode = "sandbox"
	ModeLiveReadOnly ExecutionMode = "live_read_only"
)

// DataRights classifies provenance and legal/licensing status of a recording.
type DataRights string

const (
	RightsSynthetic       DataRights = "synthetic"
	RightsLicensedPrivate DataRights = "licensed_private"
)

// TimeAxis controls which timestamp drives replay ordering and scheduling.
type TimeAxis string

const (
	AxisEventTime   TimeAxis = "event_ts"
	AxisReceiveTime TimeAxis = "receive_ts"
)

// EventKind identifies the type of recorded event.
type EventKind string

const (
	KindQuote        EventKind = "quote"
	KindTrade        EventKind = "trade"
	KindDepth        EventKind = "depth"
	KindGapMarker    EventKind = "gap_marker"
	KindSessionState EventKind = "session_state"
)

// GapReason classifies why a GapMarker was produced.
type GapReason string

const (
	GapReasonSequenceGap       GapReason = "sequence_gap"
	GapReasonTimeGap           GapReason = "time_gap"
	GapReasonSourceDisconnect  GapReason = "source_disconnect"
	GapReasonFaultInjectedDrop GapReason = "fault_injected_drop"
	GapReasonCorruptFrame      GapReason = "corrupt_frame_skipped"
)

// Provenance records data rights, licensing, and generation metadata.
type Provenance struct {
	DataRights          DataRights `json:"data_rights"`
	Synthetic           bool       `json:"synthetic"`
	LicenseRef          string     `json:"license_ref,omitempty"`
	CaptureID           string     `json:"capture_id"`
	SourceSchemaVersion string     `json:"source_schema_version,omitempty"`
	Seed                int64      `json:"seed,omitempty"`
	GeneratorVersion    string     `json:"generator_version,omitempty"`
}

// Level represents one order-book price level in exact INR paise and share units.
type Level struct {
	PricePaise     int64 `json:"price_paise"`
	QuantityShares int64 `json:"quantity_shares"`
}

// Depth holds L2 market depth levels when provided by the source.
type Depth struct {
	Bids []Level `json:"bids,omitempty"`
	Asks []Level `json:"asks,omitempty"`
}

// MarketPayload stores tick fields using pointers for optional numeric values so missing
// fields remain null rather than being coerced to zero.
type MarketPayload struct {
	Currency   string `json:"currency"`
	PriceUnit  string `json:"price_unit"`
	QtyUnit    string `json:"qty_unit"`
	LastPaise  *int64 `json:"last_paise,omitempty"`
	BidPaise   *int64 `json:"bid_paise,omitempty"`
	AskPaise   *int64 `json:"ask_paise,omitempty"`
	BidQty     *int64 `json:"bid_qty,omitempty"`
	AskQty     *int64 `json:"ask_qty,omitempty"`
	TradeQty   *int64 `json:"trade_qty,omitempty"`
	Volume     *int64 `json:"volume,omitempty"`
	Depth      *Depth `json:"depth,omitempty"`
	SessionMsg string `json:"session_msg,omitempty"`
}

// GapMarker represents an explicit discontinuity in the event stream.
type GapMarker struct {
	SchemaVersion     string    `json:"schema_version"`
	GapID             string    `json:"gap_id"`
	Source            string    `json:"source"`
	Instrument        string    `json:"instrument"`
	Reason            GapReason `json:"reason"`
	ExpectedSeq       *uint64   `json:"expected_seq,omitempty"`
	ObservedSeq       *uint64   `json:"observed_seq,omitempty"`
	MissingCount      *uint64   `json:"missing_count,omitempty"`
	GapStartTS        time.Time `json:"gap_start_ts"`
	GapEndTS          time.Time `json:"gap_end_ts"`
	DetectedAtOrdinal uint64    `json:"detected_at_ordinal"`
	Details           string    `json:"details,omitempty"`
}

// RecordedEvent is the canonical immutable event record in a replay segment.
// Required key contract: RecordedEvent(event_ts, receive_ts, source_seq?, ordinal).
type RecordedEvent struct {
	SchemaVersion string         `json:"schema_version"`
	ID            string         `json:"id"`
	Ordinal       uint64         `json:"ordinal"`
	EventTS       *time.Time     `json:"event_ts,omitempty"`
	ReceiveTS     time.Time      `json:"receive_ts"`
	IngestTS      time.Time      `json:"ingest_ts"`
	SourceSeq     *uint64        `json:"source_seq,omitempty"`
	Source        string         `json:"source"`
	Instrument    string         `json:"instrument"`
	EffectiveDate string         `json:"effective_date"`
	ExecutionMode ExecutionMode  `json:"execution_mode"`
	Kind          EventKind      `json:"event_kind"`
	Provenance    Provenance     `json:"provenance"`
	Payload       *MarketPayload `json:"payload,omitempty"`
	Gap           *GapMarker     `json:"gap,omitempty"`
	PrevHash      string         `json:"prev_hash"`
	RecordHash    string         `json:"record_hash"`
}

// EffectiveTimestamp returns the timestamp used on the requested time axis along with
// a boolean indicating whether event_ts fell back to receive_ts because event_ts was absent.
func (e RecordedEvent) EffectiveTimestamp(axis TimeAxis) (time.Time, bool) {
	if axis == AxisEventTime {
		if e.EventTS != nil && !e.EventTS.IsZero() {
			return e.EventTS.UTC(), false
		}
		return e.ReceiveTS.UTC(), true
	}
	return e.ReceiveTS.UTC(), false
}

// SegmentRef describes one immutable segment file referenced by a ReplayManifest.
type SegmentRef struct {
	ID             string     `json:"id"`
	Path           string     `json:"path"`
	Format         string     `json:"format"`
	EventCount     uint64     `json:"event_count"`
	FirstOrdinal   uint64     `json:"first_ordinal"`
	LastOrdinal    uint64     `json:"last_ordinal"`
	FirstEventTS   *time.Time `json:"first_event_ts,omitempty"`
	LastEventTS    *time.Time `json:"last_event_ts,omitempty"`
	FirstReceiveTS time.Time  `json:"first_receive_ts"`
	LastReceiveTS  time.Time  `json:"last_receive_ts"`
	ByteSize       int64      `json:"byte_size"`
	SHA256         string     `json:"sha256"`
	ChainPrevHash  string     `json:"chain_prev_hash,omitempty"`
	ChainHeadHash  string     `json:"chain_head_hash"`
	ChainTailHash  string     `json:"chain_tail_hash"`
}

// ReplayManifest is the immutable index describing a reproducible recording set.
type ReplayManifest struct {
	SchemaVersion  string        `json:"schema_version"`
	ManifestID     string        `json:"manifest_id"`
	RecordingID    string        `json:"recording_id"`
	CreatedAt      time.Time     `json:"created_at"`
	EffectiveDate  string        `json:"effective_date"`
	ExecutionMode  ExecutionMode `json:"execution_mode"`
	Provenance     Provenance    `json:"provenance"`
	Format         string        `json:"format"`
	Segments       []SegmentRef  `json:"segments"`
	Instruments    []string      `json:"instruments"`
	Sources        []string      `json:"sources"`
	TotalEvents    uint64        `json:"total_events"`
	ManifestSHA256 string        `json:"manifest_sha256"`
}

// ReplayCursor captures exact resumable replay state for zero-skip, zero-duplicate recovery.
type ReplayCursor struct {
	SchemaVersion        string            `json:"schema_version"`
	CursorID             string            `json:"cursor_id"`
	RunID                string            `json:"run_id"`
	ManifestID           string            `json:"manifest_id"`
	ManifestSHA256       string            `json:"manifest_sha256"`
	TimeAxis             TimeAxis          `json:"time_axis"`
	SpeedFactor          float64           `json:"speed_factor"`
	NextScheduleIndex    uint64            `json:"next_schedule_index"`
	LastDeliveredOrdinal uint64            `json:"last_delivered_ordinal"`
	LastDeliveredEventID string            `json:"last_delivered_event_id"`
	LastDeliveredTS      *time.Time        `json:"last_delivered_ts,omitempty"`
	DeliveredEvents      uint64            `json:"delivered_events"`
	DeliveredGaps        uint64            `json:"delivered_gaps"`
	SkippedDuplicates    uint64            `json:"skipped_duplicates"`
	FaultsInjected       uint64            `json:"faults_injected"`
	RunningStreamSHA256  string            `json:"running_stream_sha256"`
	SourceSeqState       map[string]uint64 `json:"source_seq_state"`
	SeenDedupKeys        []string          `json:"seen_dedup_keys"`
	SavedAt              time.Time         `json:"saved_at"`
	CursorSHA256         string            `json:"cursor_sha256"`
}

// DeliveredItem is emitted to a downstream strategy/gateway consumer during replay.
// Exactly one of Event or Gap is non-nil.
type DeliveredItem struct {
	DeliverySeq       uint64         `json:"delivery_seq"`
	ScheduledTS       time.Time      `json:"scheduled_ts"`
	VirtualClockTS    time.Time      `json:"virtual_clock_ts"`
	UsedReceiveFallbk bool           `json:"used_receive_fallback,omitempty"`
	InjectedFault     string         `json:"injected_fault,omitempty"`
	Event             *RecordedEvent `json:"event,omitempty"`
	Gap               *GapMarker     `json:"gap,omitempty"`
}

// PtrInt64 returns a pointer to v (helper for constructing exact paise/qty fields).
func PtrInt64(v int64) *int64 { return &v }

// PtrUint64 returns a pointer to v (helper for optional sequence numbers).
func PtrUint64(v uint64) *uint64 { return &v }

// PtrTime returns a pointer to a UTC copy of t.
func PtrTime(t time.Time) *time.Time {
	u := t.UTC()
	return &u
}

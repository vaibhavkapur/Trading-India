// Package obs provides structured redacted logging, correlation IDs, and replay metrics.
package obs

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"sync"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// LogEntry is a single structured, redacted log line.
type LogEntry struct {
	Timestamp     time.Time         `json:"ts"`
	Level         string            `json:"level"`
	CorrelationID string            `json:"correlation_id"`
	Event         string            `json:"event"`
	Message       string            `json:"message"`
	Fields        map[string]string `json:"fields,omitempty"`
}

// Logger writes structured JSON logs with automatic redaction and no account identifiers.
type Logger struct {
	mu            sync.Mutex
	out           io.Writer
	correlationID string
	entries       []LogEntry
	recordMemory  bool
}

// NewLogger constructs a structured redacted logger. If out is nil, entries are buffered in memory only.
func NewLogger(out io.Writer, correlationID string, recordMemory bool) *Logger {
	return &Logger{
		out:           out,
		correlationID: domain.Redact(correlationID),
		recordMemory:  recordMemory,
	}
}

// CorrelationID derives a safe, opaque correlation ID without account identifiers or payloads.
func CorrelationID(manifestID string, seed int64, salt string) string {
	sum := sha256.Sum256([]byte(fmt.Sprintf("%s|%d|%s", manifestID, seed, salt)))
	return "corr_" + hex.EncodeToString(sum[:8])
}

func (l *Logger) log(level, event, msg string, fields map[string]string) {
	if l == nil {
		return
	}
	safeFields := map[string]string(nil)
	if len(fields) > 0 {
		safeFields = make(map[string]string, len(fields))
		for k, v := range fields {
			safeFields[domain.Redact(k)] = domain.Redact(v)
		}
	}
	entry := LogEntry{
		Timestamp:     time.Now().UTC(),
		Level:         level,
		CorrelationID: l.correlationID,
		Event:         event,
		Message:       domain.Redact(msg),
		Fields:        safeFields,
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.recordMemory {
		l.entries = append(l.entries, entry)
	}
	if l.out != nil {
		if b, err := json.Marshal(entry); err == nil {
			_, _ = l.out.Write(append(b, '\n'))
		}
	}
}

func (l *Logger) Info(event, msg string, fields map[string]string) {
	l.log("info", event, msg, fields)
}
func (l *Logger) Warn(event, msg string, fields map[string]string) {
	l.log("warn", event, msg, fields)
}
func (l *Logger) Error(event, msg string, fields map[string]string) {
	l.log("error", event, msg, fields)
}

func (l *Logger) Entries() []LogEntry {
	if l == nil {
		return nil
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	out := make([]LogEntry, len(l.entries))
	copy(out, l.entries)
	return out
}

// SourceCoverage summarizes per-source event volume, freshness lag, and gaps.
type SourceCoverage struct {
	EventsDelivered   uint64 `json:"events_delivered"`
	DuplicatesSkipped uint64 `json:"duplicates_skipped"`
	GapsEmitted       uint64 `json:"gaps_emitted"`
	MaxIngestLagMS    int64  `json:"max_ingest_lag_ms"`
	FallbackToRecvTS  uint64 `json:"fallback_to_receive_ts"`
}

// RunMetrics captures observability counters for a replay job.
type RunMetrics struct {
	CorrelationID      string                    `json:"correlation_id"`
	RunID              string                    `json:"run_id"`
	ManifestID         string                    `json:"manifest_id"`
	ExecutionMode      domain.ExecutionMode      `json:"execution_mode"`
	TimeAxis           domain.TimeAxis           `json:"time_axis"`
	SpeedFactor        float64                   `json:"speed_factor"`
	TotalInputEvents   uint64                    `json:"total_input_events"`
	EventsDelivered    uint64                    `json:"events_delivered"`
	GapsEmitted        uint64                    `json:"gaps_emitted"`
	DuplicatesSkipped  uint64                    `json:"duplicates_skipped"`
	FaultsInjected     uint64                    `json:"faults_injected"`
	StaleEventsFlagged uint64                    `json:"stale_events_flagged"`
	QueueHighWatermark int                       `json:"queue_high_watermark"`
	ErrorCounts        map[string]uint64         `json:"error_counts"`
	SourceCoverage     map[string]SourceCoverage `json:"source_coverage"`
	VirtualElapsedMS   int64                     `json:"virtual_elapsed_ms"`
	WallElapsedNS      int64                     `json:"wall_elapsed_ns"`
	StreamSHA256       string                    `json:"stream_sha256"`
	Completed          bool                      `json:"completed"`
	Paused             bool                      `json:"paused"`
}

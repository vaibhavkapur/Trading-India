package observability

import (
	"encoding/json"
	"io"
	"strings"
	"sync"
	"time"

	"trading-india/paper-trading-platform/internal/domain"
)

var sensitiveKeys = []string{
	"token", "secret", "password", "api_key", "apikey", "authorization", "cookie", "credential", "private_key", "account_number",
}

// LogEntry is a structured, redacted log event with correlation ID.
type LogEntry struct {
	TimestampUTC  string         `json:"timestamp_utc"`
	Level         string         `json:"level"`
	Event         string         `json:"event"`
	CorrelationID string         `json:"correlation_id,omitempty"`
	Fields        map[string]any `json:"fields,omitempty"`
}

// Logger writes structured JSON logs while automatically redacting sensitive keys/values.
type Logger struct {
	mu      sync.Mutex
	out     io.Writer
	records []LogEntry
	maxKeep int
}

func NewLogger(out io.Writer, maxKeep int) *Logger {
	if maxKeep <= 0 {
		maxKeep = 200
	}
	return &Logger{
		out:     out,
		records: make([]LogEntry, 0, maxKeep),
		maxKeep: maxKeep,
	}
}

// RedactMap returns a sanitized shallow copy of fields with secrets replaced by "[REDACTED]".
func RedactMap(fields map[string]any) map[string]any {
	if len(fields) == 0 {
		return nil
	}
	clean := make(map[string]any, len(fields))
	for k, v := range fields {
		lk := strings.ToLower(k)
		redacted := false
		for _, sk := range sensitiveKeys {
			if strings.Contains(lk, sk) {
				clean[k] = "[REDACTED]"
				redacted = true
				break
			}
		}
		if redacted {
			continue
		}
		if s, ok := v.(string); ok {
			ls := strings.ToLower(s)
			if strings.HasPrefix(ls, "bearer ") || strings.Contains(ls, "-----begin") {
				clean[k] = "[REDACTED]"
				continue
			}
		}
		clean[k] = v
	}
	return clean
}

func (l *Logger) Log(tsUTC time.Time, level, event, correlationID string, fields map[string]any) {
	entry := LogEntry{
		TimestampUTC:  tsUTC.UTC().Format(time.RFC3339Nano),
		Level:         level,
		Event:         event,
		CorrelationID: correlationID,
		Fields:        RedactMap(fields),
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if len(l.records) >= l.maxKeep {
		l.records = l.records[1:]
	}
	l.records = append(l.records, entry)
	if l.out != nil {
		if raw, err := json.Marshal(entry); err == nil {
			_, _ = l.out.Write(append(raw, '\n'))
		}
	}
}

func (l *Logger) Recent() []LogEntry {
	l.mu.Lock()
	defer l.mu.Unlock()
	out := make([]LogEntry, len(l.records))
	copy(out, l.records)
	return out
}

// FeedFreshness tracks per-instrument market data freshness and stale-guard status.
type FeedFreshness struct {
	InstrumentID  string    `json:"instrument_id"`
	Source        string    `json:"source"`
	ObservedAtUTC time.Time `json:"observed_at_utc"`
	IngestedAtUTC time.Time `json:"ingested_at_utc"`
	AgeMs         int64     `json:"age_ms"`
	Stale         bool      `json:"stale"`
	Reason        string    `json:"reason,omitempty"`
}

// MetricsSnapshot is a point-in-time operational snapshot exposed via CLI report and /api/metrics.
type MetricsSnapshot struct {
	OrdersSubmitted    int64                    `json:"orders_submitted"`
	OrdersAccepted     int64                    `json:"orders_accepted"`
	OrdersRejected     int64                    `json:"orders_rejected"`
	OrdersCancelled    int64                    `json:"orders_cancelled"`
	FillsTotal         int64                    `json:"fills_total"`
	PartialFillsTotal  int64                    `json:"partial_fills_total"`
	QuotesProcessed    int64                    `json:"quotes_processed"`
	StalePausesTotal   int64                    `json:"stale_pauses_total"`
	SessionBlocksTotal int64                    `json:"session_blocks_total"`
	ErrorsByCode       map[string]int64         `json:"errors_by_code"`
	FeedFreshness      map[string]FeedFreshness `json:"feed_freshness"`
	MatchOpsCount      int64                    `json:"match_ops_count"`
	MatchTotalNs       int64                    `json:"match_total_ns"`
	MatchMaxNs         int64                    `json:"match_max_ns"`
}

// Metrics safely accumulates engine telemetry.
type Metrics struct {
	mu                 sync.RWMutex
	ordersSubmitted    int64
	ordersAccepted     int64
	ordersRejected     int64
	ordersCancelled    int64
	fillsTotal         int64
	partialFillsTotal  int64
	quotesProcessed    int64
	stalePausesTotal   int64
	sessionBlocksTotal int64
	errorsByCode       map[string]int64
	freshness          map[string]FeedFreshness
	matchOpsCount      int64
	matchTotalNs       int64
	matchMaxNs         int64
}

func NewMetrics() *Metrics {
	return &Metrics{
		errorsByCode: make(map[string]int64),
		freshness:    make(map[string]FeedFreshness),
	}
}

func (m *Metrics) IncOrderSubmitted() {
	m.mu.Lock()
	m.ordersSubmitted++
	m.mu.Unlock()
}

func (m *Metrics) IncOrderAccepted() {
	m.mu.Lock()
	m.ordersAccepted++
	m.mu.Unlock()
}

func (m *Metrics) IncOrderRejected(code domain.ErrorCode) {
	m.mu.Lock()
	m.ordersRejected++
	m.errorsByCode[string(code)]++
	if code == domain.ErrCodeMarketClosed {
		m.sessionBlocksTotal++
	}
	m.mu.Unlock()
}

func (m *Metrics) IncOrderCancelled() {
	m.mu.Lock()
	m.ordersCancelled++
	m.mu.Unlock()
}

func (m *Metrics) IncFill(partial bool) {
	m.mu.Lock()
	m.fillsTotal++
	if partial {
		m.partialFillsTotal++
	}
	m.mu.Unlock()
}

func (m *Metrics) IncQuoteProcessed() {
	m.mu.Lock()
	m.quotesProcessed++
	m.mu.Unlock()
}

func (m *Metrics) IncStalePause() {
	m.mu.Lock()
	m.stalePausesTotal++
	m.errorsByCode[string(domain.ErrCodeStaleMarketData)]++
	m.mu.Unlock()
}

func (m *Metrics) RecordError(code domain.ErrorCode) {
	m.mu.Lock()
	m.errorsByCode[string(code)]++
	m.mu.Unlock()
}

func (m *Metrics) UpdateFreshness(f FeedFreshness) {
	m.mu.Lock()
	m.freshness[f.InstrumentID] = f
	m.mu.Unlock()
}

func (m *Metrics) ObserveMatchDuration(d time.Duration) {
	ns := d.Nanoseconds()
	m.mu.Lock()
	m.matchOpsCount++
	m.matchTotalNs += ns
	if ns > m.matchMaxNs {
		m.matchMaxNs = ns
	}
	m.mu.Unlock()
}

func (m *Metrics) Snapshot() MetricsSnapshot {
	m.mu.RLock()
	defer m.mu.RUnlock()
	errs := make(map[string]int64, len(m.errorsByCode))
	for k, v := range m.errorsByCode {
		errs[k] = v
	}
	fresh := make(map[string]FeedFreshness, len(m.freshness))
	for k, v := range m.freshness {
		fresh[k] = v
	}
	return MetricsSnapshot{
		OrdersSubmitted:    m.ordersSubmitted,
		OrdersAccepted:     m.ordersAccepted,
		OrdersRejected:     m.ordersRejected,
		OrdersCancelled:    m.ordersCancelled,
		FillsTotal:         m.fillsTotal,
		PartialFillsTotal:  m.partialFillsTotal,
		QuotesProcessed:    m.quotesProcessed,
		StalePausesTotal:   m.stalePausesTotal,
		SessionBlocksTotal: m.sessionBlocksTotal,
		ErrorsByCode:       errs,
		FeedFreshness:      fresh,
		MatchOpsCount:      m.matchOpsCount,
		MatchTotalNs:       m.matchTotalNs,
		MatchMaxNs:         m.matchMaxNs,
	}
}

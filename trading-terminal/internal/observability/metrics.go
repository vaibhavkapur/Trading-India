package observability

import (
	"encoding/json"
	"io"
	"sort"
	"strings"
	"sync"
	"time"

	"trading-india/trading-terminal/internal/domain"
)

const maxLatencySamples = 256

// RouteStats captures bounded request and latency metrics for one HTTP/WS route.
type RouteStats struct {
	Count     int64   `json:"count"`
	Success   int64   `json:"success"`
	Failure   int64   `json:"failure"`
	MinMs     float64 `json:"min_ms"`
	AvgMs     float64 `json:"avg_ms"`
	P95Ms     float64 `json:"p95_ms"`
	MaxMs     float64 `json:"max_ms"`
	samples   []float64
	totalMs   float64
	sampleIdx int
}

// MetricsSnapshot is the JSON payload served by /api/v1/metrics and embedded in make report.
type MetricsSnapshot struct {
	SchemaVersion     string                 `json:"schema_version"`
	GeneratedAt       string                 `json:"generated_at"`
	RequestsTotal     int64                  `json:"requests_total"`
	Routes            map[string]*RouteStats `json:"routes"`
	FailuresByCode    map[string]int64       `json:"failures_by_code"`
	CorrectnessBlocks map[string]int64       `json:"correctness_blocks"`
	FreshnessCoverage map[string]int64       `json:"freshness_coverage"`
	WSActiveClients   int64                  `json:"ws_active_clients"`
	WSReconnectCount  int64                  `json:"ws_reconnect_count"`
	WSSnapshotsSent   int64                  `json:"ws_snapshots_sent"`
}

// Registry provides concurrency-safe operational and correctness instrumentation.
type Registry struct {
	mu                sync.Mutex
	requestsTotal     int64
	routes            map[string]*RouteStats
	failuresByCode    map[string]int64
	correctnessBlocks map[string]int64
	freshnessCoverage map[string]int64
	wsActiveClients   int64
	wsReconnectCount  int64
	wsSnapshotsSent   int64
	logWriter         io.Writer
}

func NewRegistry(logWriter io.Writer) *Registry {
	return &Registry{
		routes:            make(map[string]*RouteStats),
		failuresByCode:    make(map[string]int64),
		correctnessBlocks: make(map[string]int64),
		freshnessCoverage: make(map[string]int64),
		logWriter:         logWriter,
	}
}

func (r *Registry) RecordRequest(route string, status int, dur time.Duration) {
	ms := float64(dur.Microseconds()) / 1000.0
	r.mu.Lock()
	defer r.mu.Unlock()
	r.requestsTotal++
	st, ok := r.routes[route]
	if !ok {
		st = &RouteStats{MinMs: ms, MaxMs: ms}
		r.routes[route] = st
	}
	st.Count++
	if status >= 200 && status < 400 {
		st.Success++
	} else {
		st.Failure++
	}
	st.totalMs += ms
	if ms < st.MinMs {
		st.MinMs = ms
	}
	if ms > st.MaxMs {
		st.MaxMs = ms
	}
	if len(st.samples) < maxLatencySamples {
		st.samples = append(st.samples, ms)
	} else {
		st.samples[st.sampleIdx%maxLatencySamples] = ms
		st.sampleIdx++
	}
}

func (r *Registry) RecordFailure(code domain.ErrorCode) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.failuresByCode[string(code)]++
}

func (r *Registry) RecordCorrectnessBlock(category string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.correctnessBlocks[category]++
}

func (r *Registry) RecordFreshnessSnapshot(quotes []domain.QuoteView) {
	r.mu.Lock()
	defer r.mu.Unlock()
	counts := map[string]int64{
		string(domain.FreshnessFresh):   0,
		string(domain.FreshnessDelayed): 0,
		string(domain.FreshnessStale):   0,
		string(domain.FreshnessUnknown): 0,
	}
	for _, q := range quotes {
		counts[string(q.Freshness)]++
	}
	r.freshnessCoverage = counts
}

func (r *Registry) RecordWSConnect(reconnect bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.wsActiveClients++
	if reconnect {
		r.wsReconnectCount++
	}
}

func (r *Registry) RecordWSDisconnect() {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.wsActiveClients > 0 {
		r.wsActiveClients--
	}
}

func (r *Registry) RecordWSSnapshot() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.wsSnapshotsSent++
}

func (r *Registry) Snapshot(now time.Time) MetricsSnapshot {
	r.mu.Lock()
	defer r.mu.Unlock()

	routesCopy := make(map[string]*RouteStats, len(r.routes))
	for k, v := range r.routes {
		cp := &RouteStats{
			Count:   v.Count,
			Success: v.Success,
			Failure: v.Failure,
			MinMs:   v.MinMs,
			MaxMs:   v.MaxMs,
		}
		if v.Count > 0 {
			cp.AvgMs = v.totalMs / float64(v.Count)
		}
		if len(v.samples) > 0 {
			sorted := append([]float64(nil), v.samples...)
			sort.Float64s(sorted)
			idx := int(float64(len(sorted)-1) * 0.95)
			cp.P95Ms = sorted[idx]
		}
		routesCopy[k] = cp
	}

	failCopy := make(map[string]int64, len(r.failuresByCode))
	for k, v := range r.failuresByCode {
		failCopy[k] = v
	}
	blockCopy := make(map[string]int64, len(r.correctnessBlocks))
	for k, v := range r.correctnessBlocks {
		blockCopy[k] = v
	}
	freshCopy := make(map[string]int64, len(r.freshnessCoverage))
	for k, v := range r.freshnessCoverage {
		freshCopy[k] = v
	}

	return MetricsSnapshot{
		SchemaVersion:     domain.SchemaVersionV1,
		GeneratedAt:       now.UTC().Format(time.RFC3339),
		RequestsTotal:     r.requestsTotal,
		Routes:            routesCopy,
		FailuresByCode:    failCopy,
		CorrectnessBlocks: blockCopy,
		FreshnessCoverage: freshCopy,
		WSActiveClients:   r.wsActiveClients,
		WSReconnectCount:  r.wsReconnectCount,
		WSSnapshotsSent:   r.wsSnapshotsSent,
	}
}

// LogEntry is emitted as structured JSON with sensitive values redacted.
type LogEntry struct {
	Timestamp     string            `json:"ts"`
	Level         string            `json:"level"`
	Event         string            `json:"event"`
	CorrelationID string            `json:"correlation_id,omitempty"`
	AccountRef    string            `json:"account_ref,omitempty"`
	Fields        map[string]string `json:"fields,omitempty"`
}

// Log emits a structured, redacted JSON log line if a writer is configured.
func (r *Registry) Log(level, event, correlationID, accountID string, fields map[string]string) {
	if r.logWriter == nil {
		return
	}
	entry := LogEntry{
		Timestamp:     time.Now().UTC().Format(time.RFC3339),
		Level:         level,
		Event:         event,
		CorrelationID: correlationID,
	}
	if accountID != "" {
		entry.AccountRef = domain.RedactAccountRef(accountID)
	}
	if len(fields) > 0 {
		redacted := make(map[string]string, len(fields))
		for k, v := range fields {
			redacted[k] = RedactValue(k, v)
		}
		entry.Fields = redacted
	}
	raw, err := json.Marshal(entry)
	if err != nil {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	_, _ = r.logWriter.Write(append(raw, '\n'))
}

// RedactValue strips secrets, bearer tokens, and raw account/client identifiers from log fields.
func RedactValue(key, val string) string {
	lk := strings.ToLower(key)
	for _, sensitive := range []string{"token", "secret", "password", "authorization", "api_key", "cookie", "client_code", "account_id", "pan"} {
		if strings.Contains(lk, sensitive) {
			return "[REDACTED]"
		}
	}
	if strings.HasPrefix(strings.ToLower(strings.TrimSpace(val)), "bearer ") {
		return "[REDACTED]"
	}
	return val
}

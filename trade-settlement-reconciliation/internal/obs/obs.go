package obs

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"regexp"
	"sort"
	"sync"
	"time"
)

var (
	panPattern    = regexp.MustCompile(`\b[A-Z]{5}[0-9]{4}[A-Z]\b`)
	emailPattern  = regexp.MustCompile(`\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b`)
	phonePattern  = regexp.MustCompile(`\b(?:\+91[-\s]?)?[6-9][0-9]{9}\b`)
	secretPattern = regexp.MustCompile(`(?i)\b(access_token|api_secret|api_key|password|authorization|bearer)\s*[:=]\s*[^\s,;"]+`)
	acctPattern   = regexp.MustCompile(`(?i)\b(client_id|account_no|demat_id|dp_id|bo_id)\s*[:=]\s*[A-Za-z0-9\-]+`)
)

// RedactString scrubs sensitive Indian PII (PAN, phone, email) and credentials from logs/messages.
func RedactString(s string) string {
	s = secretPattern.ReplaceAllString(s, "$1=[REDACTED]")
	s = acctPattern.ReplaceAllString(s, "$1=[REDACTED]")
	s = panPattern.ReplaceAllString(s, "[REDACTED_PAN]")
	s = emailPattern.ReplaceAllString(s, "[REDACTED_EMAIL]")
	s = phonePattern.ReplaceAllString(s, "[REDACTED_PHONE]")
	return s
}

// ContainsSensitivePII reports whether raw text contains unredacted PAN, email, phone, or credential tokens.
func ContainsSensitivePII(s string) (bool, string) {
	if secretPattern.MatchString(s) {
		return true, "credential_token"
	}
	if panPattern.MatchString(s) {
		return true, "indian_pan"
	}
	if emailPattern.MatchString(s) {
		return true, "email_address"
	}
	if phonePattern.MatchString(s) {
		return true, "indian_phone"
	}
	return false, ""
}

// NewCorrelationID generates a random correlation ID containing no account IDs or private payloads.
func NewCorrelationID(prefix string) string {
	buf := make([]byte, 8)
	if _, err := rand.Read(buf); err != nil {
		return prefix + "-fallback"
	}
	return prefix + "-" + hex.EncodeToString(buf)
}

// Logger emits structured JSON log lines with automatic redaction.
type Logger struct {
	mu  sync.Mutex
	out io.Writer
}

// NewLogger creates a structured JSON logger writing to out (defaults to os.Stderr).
func NewLogger(out io.Writer) *Logger {
	if out == nil {
		out = os.Stderr
	}
	return &Logger{out: out}
}

// Log emits a redacted structured JSON record.
func (l *Logger) Log(level, correlationID, event string, fields map[string]any) {
	rec := map[string]any{
		"ts_utc":         time.Now().UTC().Format(time.RFC3339Nano),
		"level":          level,
		"correlation_id": correlationID,
		"event":          RedactString(event),
	}
	for k, v := range fields {
		if isSensitiveKey(k) {
			rec[k] = "[REDACTED]"
			continue
		}
		switch val := v.(type) {
		case string:
			rec[k] = RedactString(val)
		default:
			rec[k] = v
		}
	}
	b, err := json.Marshal(rec)
	if err != nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = l.out.Write(append(b, '\n'))
}

func isSensitiveKey(k string) bool {
	switch k {
	case "account_id", "client_id", "pan", "password", "api_key", "api_secret", "access_token", "authorization", "raw_payload":
		return true
	default:
		return false
	}
}

// Metrics collects in-process operational and correctness telemetry.
type Metrics struct {
	mu                 sync.Mutex
	RequestsTotal      map[string]int64     `json:"requests_total"`
	FailuresByCategory map[string]int64     `json:"failures_by_category"`
	BreaksByCategory   map[string]int64     `json:"breaks_by_category"`
	SourceFreshnessUTC map[string]time.Time `json:"source_freshness_utc"`
	JobDurationsMS     map[string][]float64 `json:"job_durations_ms"`
	DuplicateImports   int64                `json:"duplicate_imports_idempotent"`
	LastRunID          string               `json:"last_run_id,omitempty"`
	LastRunCompleted   time.Time            `json:"last_run_completed_utc,omitempty"`
}

// NewMetrics creates an initialized Metrics registry.
func NewMetrics() *Metrics {
	return &Metrics{
		RequestsTotal:      make(map[string]int64),
		FailuresByCategory: make(map[string]int64),
		BreaksByCategory:   make(map[string]int64),
		SourceFreshnessUTC: make(map[string]time.Time),
		JobDurationsMS:     make(map[string][]float64),
	}
}

func (m *Metrics) IncRequest(op string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.RequestsTotal[op]++
}

func (m *Metrics) IncFailure(category string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.FailuresByCategory[category]++
}

func (m *Metrics) IncDuplicateImport() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.DuplicateImports++
}

func (m *Metrics) RecordDuration(op string, d time.Duration) {
	m.mu.Lock()
	defer m.mu.Unlock()
	list := m.JobDurationsMS[op]
	// Bounded history window (last 200 samples per operation)
	if len(list) >= 200 {
		list = list[1:]
	}
	list = append(list, float64(d.Microseconds())/1000.0)
	m.JobDurationsMS[op] = list
}

func (m *Metrics) RecordSourceFreshness(sourceType string, ts time.Time) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if cur, ok := m.SourceFreshnessUTC[sourceType]; !ok || ts.After(cur) {
		m.SourceFreshnessUTC[sourceType] = ts.UTC()
	}
}

func (m *Metrics) RecordRunSummary(runID string, completed time.Time, breaks map[string]int) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.LastRunID = runID
	m.LastRunCompleted = completed.UTC()
	for k, v := range breaks {
		m.BreaksByCategory[k] += int64(v)
	}
}

// MetricsSnapshot is a thread-safe serializable view of Metrics.
type MetricsSnapshot struct {
	RequestsTotal      map[string]int64   `json:"requests_total"`
	FailuresByCategory map[string]int64   `json:"failures_by_category"`
	BreaksByCategory   map[string]int64   `json:"breaks_by_category"`
	SourceFreshnessUTC map[string]string  `json:"source_freshness_utc"`
	AvgDurationMS      map[string]float64 `json:"avg_duration_ms"`
	DuplicateImports   int64              `json:"duplicate_imports_idempotent"`
	LastRunID          string             `json:"last_run_id,omitempty"`
	LastRunCompleted   string             `json:"last_run_completed_utc,omitempty"`
}

func (m *Metrics) Snapshot() MetricsSnapshot {
	m.mu.Lock()
	defer m.mu.Unlock()
	snap := MetricsSnapshot{
		RequestsTotal:      make(map[string]int64, len(m.RequestsTotal)),
		FailuresByCategory: make(map[string]int64, len(m.FailuresByCategory)),
		BreaksByCategory:   make(map[string]int64, len(m.BreaksByCategory)),
		SourceFreshnessUTC: make(map[string]string, len(m.SourceFreshnessUTC)),
		AvgDurationMS:      make(map[string]float64, len(m.JobDurationsMS)),
		DuplicateImports:   m.DuplicateImports,
		LastRunID:          m.LastRunID,
	}
	if !m.LastRunCompleted.IsZero() {
		snap.LastRunCompleted = m.LastRunCompleted.Format(time.RFC3339)
	}
	for k, v := range m.RequestsTotal {
		snap.RequestsTotal[k] = v
	}
	for k, v := range m.FailuresByCategory {
		snap.FailuresByCategory[k] = v
	}
	for k, v := range m.BreaksByCategory {
		snap.BreaksByCategory[k] = v
	}
	for k, v := range m.SourceFreshnessUTC {
		snap.SourceFreshnessUTC[k] = v.Format(time.RFC3339)
	}
	keys := make([]string, 0, len(m.JobDurationsMS))
	for k := range m.JobDurationsMS {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		vals := m.JobDurationsMS[k]
		if len(vals) == 0 {
			continue
		}
		var sum float64
		for _, x := range vals {
			sum += x
		}
		snap.AvgDurationMS[k] = sum / float64(len(vals))
	}
	return snap
}

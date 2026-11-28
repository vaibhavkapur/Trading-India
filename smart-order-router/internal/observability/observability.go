package observability

import (
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"strings"
	"sync"
	"time"

	"trading-india/smart-order-router/internal/domain"
)

// Metrics collects Prometheus-compatible counters and summary stats without account IDs or PII.
type Metrics struct {
	mu                  sync.Mutex
	routeRequestsTotal  int64
	decisionsByStatus   map[string]int64
	errorCounts         map[string]int64
	dispatchByState     map[string]int64
	ambiguousAckLocks   int64
	rateLimitBlocks     int64
	durationSumMicros   int64
	durationCount       int64
	maxQuoteAgeObserved int64
	quoteFreshnessSumMs int64
	quoteFreshnessCount int64
}

func NewMetrics() *Metrics {
	return &Metrics{
		decisionsByStatus: make(map[string]int64),
		errorCounts:       make(map[string]int64),
		dispatchByState:   make(map[string]int64),
	}
}

func (m *Metrics) ObserveDecision(dec domain.RouteDecision, duration time.Duration) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.routeRequestsTotal++
	m.decisionsByStatus[string(dec.Status)]++
	if dec.ErrorCode != "" {
		m.errorCounts[string(dec.ErrorCode)]++
		if dec.ErrorCode == domain.ErrRateLimitExceeded || dec.ErrorCode == domain.ErrRateLimitEvasionBlocked {
			m.rateLimitBlocks++
		}
	}
	m.durationSumMicros += duration.Microseconds()
	m.durationCount++

	if dec.SelectedRoute != nil {
		age := dec.SelectedRoute.QuoteAgeMs
		m.quoteFreshnessSumMs += age
		m.quoteFreshnessCount++
		if age > m.maxQuoteAgeObserved {
			m.maxQuoteAgeObserved = age
		}
	}
}

func (m *Metrics) ObserveDispatch(rep domain.ExecutionReport) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.dispatchByState[string(rep.FinalState)]++
	if rep.AmbiguousLocked {
		m.ambiguousAckLocks++
	}
	if rep.ErrorCode != "" {
		m.errorCounts[string(rep.ErrorCode)]++
	}
}

// RenderPrometheus outputs standard Prometheus text exposition format (0.0.4).
func (m *Metrics) RenderPrometheus() string {
	m.mu.Lock()
	defer m.mu.Unlock()

	var b strings.Builder
	b.WriteString("# HELP sor_route_requests_total Total routing requests evaluated.\n")
	b.WriteString("# TYPE sor_route_requests_total counter\n")
	fmt.Fprintf(&b, "sor_route_requests_total %d\n", m.routeRequestsTotal)

	b.WriteString("# HELP sor_route_decisions_total Route decisions grouped by outcome status.\n")
	b.WriteString("# TYPE sor_route_decisions_total counter\n")
	for _, k := range sortedKeys(m.decisionsByStatus) {
		fmt.Fprintf(&b, "sor_route_decisions_total{status=%q} %d\n", k, m.decisionsByStatus[k])
	}

	b.WriteString("# HELP sor_errors_total Failures grouped by explicit error code.\n")
	b.WriteString("# TYPE sor_errors_total counter\n")
	for _, k := range sortedKeys(m.errorCounts) {
		fmt.Fprintf(&b, "sor_errors_total{code=%q} %d\n", k, m.errorCounts[k])
	}

	b.WriteString("# HELP sor_dispatch_outcomes_total Paper/sandbox dispatch outcomes grouped by final state.\n")
	b.WriteString("# TYPE sor_dispatch_outcomes_total counter\n")
	for _, k := range sortedKeys(m.dispatchByState) {
		fmt.Fprintf(&b, "sor_dispatch_outcomes_total{state=%q} %d\n", k, m.dispatchByState[k])
	}

	b.WriteString("# HELP sor_ambiguous_ack_locks_total Orders locked in UNKNOWN_PENDING_RECONCILIATION.\n")
	b.WriteString("# TYPE sor_ambiguous_ack_locks_total counter\n")
	fmt.Fprintf(&b, "sor_ambiguous_ack_locks_total %d\n", m.ambiguousAckLocks)

	b.WriteString("# HELP sor_rate_limit_blocks_total Route rejections caused by per-broker or global entity rate limits.\n")
	b.WriteString("# TYPE sor_rate_limit_blocks_total counter\n")
	fmt.Fprintf(&b, "sor_rate_limit_blocks_total %d\n", m.rateLimitBlocks)

	b.WriteString("# HELP sor_route_duration_microseconds_sum Cumulative routing evaluation duration in microseconds.\n")
	b.WriteString("# TYPE sor_route_duration_microseconds_sum counter\n")
	fmt.Fprintf(&b, "sor_route_duration_microseconds_sum %d\n", m.durationSumMicros)

	b.WriteString("# HELP sor_route_duration_microseconds_count Total routing evaluations timed.\n")
	b.WriteString("# TYPE sor_route_duration_microseconds_count counter\n")
	fmt.Fprintf(&b, "sor_route_duration_microseconds_count %d\n", m.durationCount)

	b.WriteString("# HELP sor_quote_freshness_ms_max Maximum observed selected quote age in milliseconds.\n")
	b.WriteString("# TYPE sor_quote_freshness_ms_max gauge\n")
	fmt.Fprintf(&b, "sor_quote_freshness_ms_max %d\n", m.maxQuoteAgeObserved)

	return b.String()
}

// RedactedLogger emits structured JSON logs stripping sensitive keys (account_id, tokens, secrets).
type RedactedLogger struct {
	mu  sync.Mutex
	out io.Writer
}

func NewRedactedLogger(w io.Writer) *RedactedLogger {
	return &RedactedLogger{out: w}
}

var sensitiveKeys = map[string]bool{
	"account_id":    true,
	"access_token":  true,
	"api_key":       true,
	"api_secret":    true,
	"authorization": true,
	"password":      true,
	"secret":        true,
	"token":         true,
}

func (l *RedactedLogger) Info(correlationID, event string, fields map[string]any) {
	l.write("INFO", correlationID, event, fields)
}

func (l *RedactedLogger) Warn(correlationID, event string, fields map[string]any) {
	l.write("WARN", correlationID, event, fields)
}

func (l *RedactedLogger) write(level, correlationID, event string, fields map[string]any) {
	if l == nil || l.out == nil {
		return
	}
	entry := map[string]any{
		"ts_utc":         time.Now().UTC().Format(time.RFC3339Nano),
		"level":          level,
		"correlation_id": correlationID,
		"event":          event,
	}
	for k, v := range fields {
		lower := strings.ToLower(k)
		if sensitiveKeys[lower] || strings.Contains(lower, "token") || strings.Contains(lower, "secret") || strings.Contains(lower, "password") || strings.Contains(lower, "account_id") {
			entry[k] = "[REDACTED]"
		} else {
			entry[k] = v
		}
	}
	raw, err := json.Marshal(entry)
	if err != nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = l.out.Write(append(raw, '\n'))
}

func sortedKeys(m map[string]int64) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

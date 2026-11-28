// Package metrics exposes Prometheus text exposition metrics without external
// dependencies. Metric labels strictly exclude account IDs and private payloads.
package metrics

import (
	"fmt"
	"math"
	"net/http"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
)

var durationBuckets = []float64{0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0}

// Registry tracks compliance engine operational metrics.
type Registry struct {
	mu                   sync.Mutex
	evalCounts           map[string]int64
	denialCodes          map[domain.ErrorCode]int64
	bucketCounts         []int64
	durationSumSeconds   float64
	durationTotalCount   int64
	sourceFreshnessRatio float64
	policyAgeSeconds     float64
	killSwitchActive     int
	auditRecordsTotal    int64
}

// NewRegistry returns an initialized metrics registry.
func NewRegistry() *Registry {
	return &Registry{
		evalCounts:   make(map[string]int64),
		denialCodes:  make(map[domain.ErrorCode]int64),
		bucketCounts: make([]int64, len(durationBuckets)+1),
	}
}

// RecordEvaluation updates counters and latency histogram for one evaluation.
func (r *Registry) RecordEvaluation(mode domain.Mode, broker domain.Broker, action domain.OrderAction, verdict domain.Verdict, codes []domain.ErrorCode, dur time.Duration) {
	r.mu.Lock()
	defer r.mu.Unlock()

	key := fmt.Sprintf(`mode=%q,broker=%q,action=%q,verdict=%q`, mode, broker, action, verdict)
	r.evalCounts[key]++
	for _, c := range codes {
		r.denialCodes[c]++
	}
	sec := dur.Seconds()
	r.durationSumSeconds += sec
	r.durationTotalCount++
	for i, bound := range durationBuckets {
		if sec <= bound {
			r.bucketCounts[i]++
		}
	}
	r.bucketCounts[len(durationBuckets)]++ // +Inf bucket
}

// SetHealthGauges updates freshness, policy age, kill switch, and audit count gauges.
func (r *Registry) SetHealthGauges(sourceFreshnessRatio, policyAgeSeconds float64, killSwitchActive bool, auditTotal int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.sourceFreshnessRatio = sourceFreshnessRatio
	r.policyAgeSeconds = math.Max(0, policyAgeSeconds)
	if killSwitchActive {
		r.killSwitchActive = 1
	} else {
		r.killSwitchActive = 0
	}
	r.auditRecordsTotal = auditTotal
}

// RenderPrometheus renders all metrics in Prometheus text exposition format (0.0.4).
func (r *Registry) RenderPrometheus() string {
	r.mu.Lock()
	defer r.mu.Unlock()

	var b strings.Builder

	b.WriteString("# HELP compliance_evaluations_total Total compliance evaluations by mode, broker, action, and verdict.\n")
	b.WriteString("# TYPE compliance_evaluations_total counter\n")
	evalKeys := make([]string, 0, len(r.evalCounts))
	for k := range r.evalCounts {
		evalKeys = append(evalKeys, k)
	}
	sort.Strings(evalKeys)
	for _, k := range evalKeys {
		fmt.Fprintf(&b, "compliance_evaluations_total{%s} %d\n", k, r.evalCounts[k])
	}

	b.WriteString("# HELP compliance_denials_by_code_total Total compliance denials grouped by stable error code.\n")
	b.WriteString("# TYPE compliance_denials_by_code_total counter\n")
	codeKeys := make([]string, 0, len(r.denialCodes))
	for k := range r.denialCodes {
		codeKeys = append(codeKeys, string(k))
	}
	sort.Strings(codeKeys)
	for _, c := range codeKeys {
		fmt.Fprintf(&b, "compliance_denials_by_code_total{code=%q} %d\n", c, r.denialCodes[domain.ErrorCode(c)])
	}

	b.WriteString("# HELP compliance_evaluation_duration_seconds Latency of compliance evaluations in seconds.\n")
	b.WriteString("# TYPE compliance_evaluation_duration_seconds histogram\n")
	for i, bound := range durationBuckets {
		fmt.Fprintf(&b, "compliance_evaluation_duration_seconds_bucket{le=\"%g\"} %d\n", bound, r.bucketCounts[i])
	}
	fmt.Fprintf(&b, "compliance_evaluation_duration_seconds_bucket{le=\"+Inf\"} %d\n", r.bucketCounts[len(durationBuckets)])
	fmt.Fprintf(&b, "compliance_evaluation_duration_seconds_sum %.9f\n", r.durationSumSeconds)
	fmt.Fprintf(&b, "compliance_evaluation_duration_seconds_count %d\n", r.durationTotalCount)

	b.WriteString("# HELP compliance_source_freshness_ratio Fraction of source register entries within freshness window.\n")
	b.WriteString("# TYPE compliance_source_freshness_ratio gauge\n")
	fmt.Fprintf(&b, "compliance_source_freshness_ratio %.4f\n", r.sourceFreshnessRatio)

	b.WriteString("# HELP compliance_policy_age_seconds Age in seconds of the most recently evaluated policy.\n")
	b.WriteString("# TYPE compliance_policy_age_seconds gauge\n")
	fmt.Fprintf(&b, "compliance_policy_age_seconds %.2f\n", r.policyAgeSeconds)

	b.WriteString("# HELP compliance_kill_switch_active 1 if global kill switch is active, 0 otherwise.\n")
	b.WriteString("# TYPE compliance_kill_switch_active gauge\n")
	fmt.Fprintf(&b, "compliance_kill_switch_active %d\n", r.killSwitchActive)

	b.WriteString("# HELP compliance_audit_records_total Total immutable audit records written.\n")
	b.WriteString("# TYPE compliance_audit_records_total gauge\n")
	fmt.Fprintf(&b, "compliance_audit_records_total %d\n", r.auditRecordsTotal)

	return b.String()
}

// Handler serves /metrics in Prometheus exposition format.
func (r *Registry) Handler() http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		_, _ = w.Write([]byte(r.RenderPrometheus()))
	}
}

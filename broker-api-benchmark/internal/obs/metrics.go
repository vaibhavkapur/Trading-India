// Package obs holds the benchmark's own observability: Prometheus metrics,
// structured logs with redaction, and a small HTTP endpoint for scraping.
package obs

import (
	"bytes"
	"context"
	"errors"
	"net"
	"net/http"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/prometheus/common/expfmt"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Metric names. The Grafana dashboard in deploy/ is tested against this list.
const (
	MetricRequests        = "brokerbench_requests_total"
	MetricRequestDuration = "brokerbench_request_duration_seconds"
	MetricQuoteAge        = "brokerbench_quote_age_seconds"
	MetricSourceTsMissing = "brokerbench_source_timestamp_missing_total"
	MetricSlotsSkipped    = "brokerbench_slots_skipped_total"
	MetricStreamTicks     = "brokerbench_stream_ticks_total"
	MetricTickAge         = "brokerbench_tick_age_seconds"
	MetricStreamConnects  = "brokerbench_stream_connects_total"
	MetricStreamOutages   = "brokerbench_stream_outages_total"
	MetricRunInfo         = "brokerbench_run_info"
)

// MetricNames lists every metric the benchmark exports.
func MetricNames() []string {
	return []string{
		MetricRequests, MetricRequestDuration, MetricQuoteAge, MetricSourceTsMissing, MetricSlotsSkipped,
		MetricStreamTicks, MetricTickAge, MetricStreamConnects, MetricStreamOutages, MetricRunInfo,
	}
}

// Buckets cover 1 ms to 10 s for latencies. Percentiles in reports come from
// the HDR histograms, not from these coarse buckets; the buckets exist for
// live dashboards.
var latencyBuckets = []float64{.001, .0025, .005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10}

var ageBuckets = []float64{.01, .05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 300}

// Metrics implements engine.Observer on a private registry, so nothing but
// the benchmark's own series is exported.
type Metrics struct {
	reg       *prometheus.Registry
	requests  *prometheus.CounterVec
	duration  *prometheus.HistogramVec
	quoteAge  *prometheus.HistogramVec
	tsMissing *prometheus.CounterVec
	skipped   *prometheus.CounterVec
	ticks     *prometheus.CounterVec
	tickAge   *prometheus.HistogramVec
	connects  *prometheus.CounterVec
	outages   *prometheus.CounterVec
	runInfo   *prometheus.GaugeVec
}

// NewMetrics creates the metric set for one run. Labels are low-cardinality
// identifiers only: broker, plan, operation, status. No account data.
func NewMetrics(runID string, mode domain.Mode, transport string) *Metrics {
	m := &Metrics{reg: prometheus.NewRegistry()}
	m.requests = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricRequests, Help: "Requests sent, by outcome. Warm-up requests are included.",
	}, []string{"broker", "plan", "operation", "status"})
	m.duration = prometheus.NewHistogramVec(prometheus.HistogramOpts{
		Name: MetricRequestDuration, Help: "Round-trip time of successful requests.", Buckets: latencyBuckets,
	}, []string{"broker", "plan", "operation"})
	m.quoteAge = prometheus.NewHistogramVec(prometheus.HistogramOpts{
		Name: MetricQuoteAge, Help: "Receive time minus source timestamp of successful responses that carried one.", Buckets: ageBuckets,
	}, []string{"broker", "plan", "kind"})
	m.tsMissing = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricSourceTsMissing, Help: "Successful responses without a usable source timestamp.",
	}, []string{"broker", "plan"})
	m.skipped = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricSlotsSkipped, Help: "Scheduled slots that were not sent, by reason.",
	}, []string{"broker", "plan", "reason"})
	m.ticks = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricStreamTicks, Help: "Ticks received, by whether they carried a source timestamp.",
	}, []string{"broker", "plan", "source_ts"})
	m.tickAge = prometheus.NewHistogramVec(prometheus.HistogramOpts{
		Name: MetricTickAge, Help: "Receive time minus source timestamp of ticks that carried one.", Buckets: ageBuckets,
	}, []string{"broker", "plan"})
	m.connects = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricStreamConnects, Help: "Stream connection attempts, by outcome.",
	}, []string{"broker", "plan", "status"})
	m.outages = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: MetricStreamOutages, Help: "Stream outages detected, by cause.",
	}, []string{"broker", "plan", "cause"})
	m.runInfo = prometheus.NewGaugeVec(prometheus.GaugeOpts{
		Name: MetricRunInfo, Help: "Constant 1, labelled with the run.",
	}, []string{"run_id", "mode", "transport"})
	m.reg.MustRegister(m.requests, m.duration, m.quoteAge, m.tsMissing, m.skipped, m.ticks, m.tickAge, m.connects, m.outages, m.runInfo)
	m.runInfo.WithLabelValues(runID, string(mode), transport).Set(1)
	return m
}

// Sample implements engine.Observer.
func (m *Metrics) Sample(s domain.Sample) {
	b, op := string(s.Broker), string(s.Operation)
	m.requests.WithLabelValues(b, s.PlanID, op, string(s.Status)).Inc()
	if s.Status != domain.StatusOK {
		return
	}
	m.duration.WithLabelValues(b, s.PlanID, op).Observe(float64(s.RTTNs()) / 1e9)
	if age, ok := s.QuoteAgeNs(); ok {
		m.quoteAge.WithLabelValues(b, s.PlanID, string(s.SourceTsKind)).Observe(float64(age) / 1e9)
	} else {
		m.tsMissing.WithLabelValues(b, s.PlanID).Inc()
	}
}

// Skipped implements engine.Observer.
func (m *Metrics) Skipped(b domain.BrokerID, plan, reason string) {
	m.skipped.WithLabelValues(string(b), plan, reason).Inc()
}

// Tick implements engine.Observer.
func (m *Metrics) Tick(b domain.BrokerID, plan string, hasSourceTs bool, ageNs int64) {
	if !hasSourceTs {
		m.ticks.WithLabelValues(string(b), plan, "missing").Inc()
		return
	}
	m.ticks.WithLabelValues(string(b), plan, "present").Inc()
	m.tickAge.WithLabelValues(string(b), plan).Observe(float64(ageNs) / 1e9)
}

// StreamConnect implements engine.Observer.
func (m *Metrics) StreamConnect(b domain.BrokerID, plan string, status domain.Status) {
	m.connects.WithLabelValues(string(b), plan, string(status)).Inc()
}

// Outage implements engine.Observer.
func (m *Metrics) Outage(b domain.BrokerID, plan, cause string) {
	m.outages.WithLabelValues(string(b), plan, cause).Inc()
}

// Text renders the registry in the Prometheus text exposition format.
func (m *Metrics) Text() ([]byte, error) {
	families, err := m.reg.Gather()
	if err != nil {
		return nil, err
	}
	var buf bytes.Buffer
	enc := expfmt.NewEncoder(&buf, expfmt.NewFormat(expfmt.TypeTextPlain))
	for _, f := range families {
		if err := enc.Encode(f); err != nil {
			return nil, err
		}
	}
	return buf.Bytes(), nil
}

// Handler serves /metrics and /healthz.
func (m *Metrics) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.Handle("GET /metrics", promhttp.HandlerFor(m.reg, promhttp.HandlerOpts{}))
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		_, _ = w.Write([]byte("ok\n"))
	})
	return mux
}

// Serve exposes the handler on addr until ctx ends. It returns the address
// actually bound, which matters when addr asks for port 0.
func (m *Metrics) Serve(ctx context.Context, addr string) (string, error) {
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		return "", domain.EF(domain.CodeSourceUnavailable, "metrics_addr", "%v", err)
	}
	srv := &http.Server{Handler: m.Handler(), ReadHeaderTimeout: 5 * time.Second}
	go func() {
		<-ctx.Done()
		sctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = srv.Shutdown(sctx)
	}()
	go func() {
		if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
			_ = ln.Close()
		}
	}()
	return ln.Addr().String(), nil
}

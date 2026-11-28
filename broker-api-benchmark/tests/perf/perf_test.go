// Package perf_test holds the benchmarks behind "make bench". They measure
// the benchmark tool itself, on this machine, against local synthetic
// targets. They say nothing about any broker.
package perf_test

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/stats"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/testkit"
)

// Cost of recording one latency sample.
func BenchmarkRecorderRecord(b *testing.B) {
	r := stats.NewRecorder(domain.MetricRTT, int64(time.Minute))
	b.ReportAllocs()
	for i := 0; b.Loop(); i++ {
		r.Record(int64(20*time.Millisecond) + int64(i%5000)*int64(time.Microsecond))
	}
}

// Cost of summarising 100,000 samples into p50/p95/p99 with intervals.
func BenchmarkRecorderSummary(b *testing.B) {
	r := stats.NewRecorder(domain.MetricRTT, int64(time.Minute))
	for i := range 100_000 {
		r.Record(int64(20*time.Millisecond) + int64(i%5000)*int64(time.Microsecond))
	}
	b.ReportAllocs()
	for b.Loop() {
		if s := r.Summary(); s.Count != 100_000 {
			b.Fatal("count")
		}
	}
}

// Cost of one rate-limiter grant when the budget is not exhausted.
func BenchmarkLimiterWaitUncontended(b *testing.B) {
	l, err := ratelimit.New(clock.NewReal(),
		ratelimit.Budget{Max: 1 << 30, Window: time.Millisecond}, ratelimit.Budget{Max: 1 << 30, Window: 10 * time.Millisecond})
	if err != nil {
		b.Fatal(err)
	}
	ctx := context.Background()
	b.ReportAllocs()
	for b.Loop() {
		if _, err := l.Wait(ctx); err != nil {
			b.Fatal(err)
		}
	}
}

// A response shaped like the documented Upstox full quote, for a generated
// instrument. Written by hand; not a broker response.
const quoteBody = `{"status":"success","data":{"NSE_EQ:SYNTHA":{"instrument_token":"NSE_EQ|INE000S01011","timestamp":"2026-11-27T10:15:07.123+05:30","last_price":101.5}}}`

func newProber(b *testing.B, fresh bool) *probe.HTTP {
	b.Helper()
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, quoteBody)
	}))
	b.Cleanup(srv.Close)
	tr := srv.Client().Transport.(*http.Transport).Clone()
	tr.DisableKeepAlives = fresh
	b.Cleanup(tr.CloseIdleConnections)
	a, err := brokers.Get(domain.Upstox)
	if err != nil {
		b.Fatal(err)
	}
	g, err := probe.NewGuard(tr, srv.URL, a.Profile())
	if err != nil {
		b.Fatal(err)
	}
	return &probe.HTTP{
		Clock: clock.NewReal(), Client: probe.NewClient(g), Adapter: a, BaseURL: srv.URL,
		Cred: brokers.Credential{"access_token": "fixture-upstox-access_token"}, Inst: testkit.Instrument(), Epoch: time.Now(), RunID: "bench",
	}
}

func benchProbe(b *testing.B, fresh bool) {
	h := newProber(b, fresh)
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, time.Second, 0, time.Minute)
	ctx := context.Background()
	if _, err := h.Probe(ctx, plan, 0, time.Now(), true); err != nil {
		b.Fatal(err)
	}
	rec := stats.NewRecorder(domain.MetricRTT, int64(time.Minute))
	b.ReportAllocs()
	for i := 0; b.Loop(); i++ {
		res, err := h.Probe(ctx, plan, i, time.Now(), false)
		if err != nil || res.Sample.Status != domain.StatusOK {
			b.Fatalf("probe: %v %s", err, res.Sample.Status)
		}
		rec.Record(res.Sample.RTTNs())
	}
	s := rec.Summary()
	b.ReportMetric(float64(*s.P50.ValueNs)/1e3, "p50-µs")
	b.ReportMetric(float64(*s.P99.ValueNs)/1e3, "p99-µs")
}

// The measurement floor: the round trip the tool reports for a server on
// 127.0.0.1 that answers at once, over TLS on a kept-alive connection. No
// latency below this can be resolved on this machine.
func BenchmarkProbeFloorLoopbackTLSReuse(b *testing.B) { benchProbe(b, false) }

// The same with a TCP and TLS handshake for every request.
func BenchmarkProbeFloorLoopbackTLSFresh(b *testing.B) { benchProbe(b, true) }

// A complete simulated run: four brokers, two REST plans and a tick stream
// over 44 minutes of virtual time, including the report.
func BenchmarkSimulatedBaselineRun(b *testing.B) {
	cfg := filepath.Join("..", "..", "fixtures", "runs", "baseline.json")
	fixtureMode := func(string) string { return "" }
	var samples int64
	for b.Loop() {
		out, err := app.Run(context.Background(), app.Options{ConfigPath: cfg, Getenv: fixtureMode})
		if err != nil {
			b.Fatal(err)
		}
		samples = 0
		for _, p := range out.Summary.REST {
			for _, br := range p.Brokers {
				samples += br.Coverage.Sent
			}
		}
		for _, p := range out.Summary.Streams {
			for _, br := range p.Brokers {
				samples += br.Ticks
			}
		}
	}
	b.ReportMetric(float64(samples), "observations/run")
	b.ReportMetric(float64(samples)*float64(b.N)/b.Elapsed().Seconds(), "observations/s")
}

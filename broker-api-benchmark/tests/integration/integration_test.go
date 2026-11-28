//go:build integration

// Package integration_test exercises the real network stack: TLS and
// websocket connections to mock brokers listening on 127.0.0.1, in real
// time. Nothing leaves the machine. Run with "make integration-test".
package integration_test

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/acceptance"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/obs"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

const fixtures = "../../fixtures"

func fixtureMode(string) string { return "" }

// The loopback acceptance check: a 100 ms delay injected at one mock broker
// is recovered from two real-time runs within the loopback tolerance.
func TestLoopbackDelayIsDetected(t *testing.T) {
	rep := acceptance.Run(context.Background(), acceptance.Options{FixturesDir: fixtures, Loopback: true})
	for _, c := range rep.Checks {
		if c.Status != acceptance.StatusPass {
			t.Errorf("%s: %s: %s", c.ID, c.Status, c.Detail)
		}
		if c.Environment == "loopback" {
			for _, kv := range c.Evidence {
				t.Logf("%s: %s", kv.Key, kv.Value)
			}
		}
	}
}

type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func freeAddr(t *testing.T) string {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().String()
}

// One real-time run end to end: sockets, live metrics endpoint, storage.
func TestLoopbackRunEndToEnd(t *testing.T) {
	out := t.TempDir()
	addr := freeAddr(t)
	var logs syncBuffer

	// Scrape the metrics endpoint while the run is in flight.
	scraped := make(chan string, 1)
	go func() {
		deadline := time.Now().Add(10 * time.Second)
		for time.Now().Before(deadline) {
			time.Sleep(500 * time.Millisecond)
			resp, err := http.Get("http://" + addr + "/metrics")
			if err != nil {
				continue
			}
			body, _ := io.ReadAll(resp.Body)
			resp.Body.Close()
			if strings.Contains(string(body), obs.MetricRequests+"{") {
				scraped <- string(body)
				return
			}
		}
		scraped <- ""
	}()

	res, err := app.Run(context.Background(), app.Options{
		ConfigPath: filepath.Join(fixtures, "runs", "loopback-baseline.json"), OutDir: out,
		Getenv: fixtureMode, Log: obs.NewLogger(&logs, slog.LevelInfo), MetricsAddr: addr,
	})
	if err != nil {
		t.Fatal(err)
	}
	if body := <-scraped; body == "" {
		t.Error("the metrics endpoint served no request counters during the run")
	}

	m := res.Summary.Metadata
	if !m.Complete || m.Transport != "loopback" || m.Mode != domain.ModeFixture {
		t.Fatalf("metadata %+v", m)
	}
	// Real time: the monotonic clock was characterised, and the mock shares
	// the wall clock, so ages are comparable.
	if m.Clock.MonotonicGranularityNs == nil || m.Clock.ReadOverheadNs == nil || !m.Clock.AgeComparable {
		t.Fatalf("clock quality %+v", m.Clock)
	}
	for _, b := range m.Brokers {
		if !strings.HasPrefix(b.Host, "https://127.0.0.1:") {
			t.Fatalf("broker %s was reached at %s; only 127.0.0.1 is allowed here", b.Broker, b.Host)
		}
	}

	for _, p := range res.Summary.REST {
		for _, b := range p.Brokers {
			if b.Coverage.OK != b.Coverage.ScheduledMeasured || b.Coverage.OK == 0 {
				t.Errorf("%s/%s coverage %+v", p.Plan.ID, b.Broker, b.Coverage)
			}
			rtt, ttfb := b.Metric(domain.MetricRTT), b.Metric(domain.MetricTTFB)
			if rtt.Count != b.Coverage.OK || ttfb.Count != b.Coverage.OK || *ttfb.P50.ValueNs > *rtt.P50.ValueNs {
				t.Errorf("%s/%s rtt %+v ttfb %+v", p.Plan.ID, b.Broker, rtt, ttfb)
			}
			conn, tls := b.Metric(domain.MetricConnect), b.Metric(domain.MetricTLS)
			switch p.Plan.Connection {
			case domain.ConnFresh:
				// Every request dials: both phases are measured each time.
				if conn.Count != b.Coverage.OK || tls.Count != b.Coverage.OK {
					t.Errorf("%s/%s fresh connections: connect n=%d tls n=%d, want %d", p.Plan.ID, b.Broker, conn.Count, tls.Count, b.Coverage.OK)
				}
			case domain.ConnReuse:
				// The handshake happened during warm-up: unknown, not zero.
				if conn.Count != 0 || conn.P50.ValueNs != nil || tls.Count != 0 {
					t.Errorf("%s/%s reused connections must not report handshakes: %+v", p.Plan.ID, b.Broker, conn)
				}
			}
			// No DNS lookup happens for an IP literal: unknown, not zero.
			if dns := b.Metric(domain.MetricDNS); dns.Count != 0 || dns.P50.ValueNs != nil {
				t.Errorf("%s/%s dns %+v", p.Plan.ID, b.Broker, dns)
			}
		}
	}
	for _, p := range res.Summary.Streams {
		for _, b := range p.Brokers {
			if b.Ticks == 0 || len(b.Outages) != 0 || b.Metric(domain.MetricTickAge).Count == 0 {
				t.Errorf("stream %s: %d ticks, %d outages", b.Broker, b.Ticks, len(b.Outages))
			}
		}
	}
	// The mock brokers saw no budget violation, and the client says the same.
	for b, a := range res.Audit {
		if a.BudgetViolations != 0 || a.Requests == 0 {
			t.Errorf("%s audit %+v", b, a)
		}
	}
	for _, c := range res.Summary.Caveats {
		if c.Code == report.CaveatBudgetExceeded {
			t.Errorf("budget exceeded: %s", c.Message)
		}
	}

	// What was stored loads back, and neither it nor the log holds a credential.
	if _, err := store.Load(res.Dir); err != nil {
		t.Fatal(err)
	}
	text := logs.String()
	for _, name := range []string{store.SummaryFile, store.ReportFile, store.MetricsFile} {
		raw, err := os.ReadFile(filepath.Join(res.Dir, name))
		if err != nil {
			t.Fatal(err)
		}
		text += string(raw)
	}
	for _, forbidden := range []string{"fixture-groww-", "fixture-upstox-", "Bearer ", "Authorization"} {
		if strings.Contains(text, forbidden) {
			t.Errorf("%q appears in the stored run or the log", forbidden)
		}
	}
	if !strings.Contains(logs.String(), `"msg":"run starting"`) {
		t.Error("the run was not logged")
	}
}

// A run interrupted half way is stored as incomplete, not passed off as whole.
func TestInterruptedRunIsMarkedIncomplete(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	res, err := app.Run(ctx, app.Options{ConfigPath: filepath.Join(fixtures, "runs", "loopback-baseline.json"), Getenv: fixtureMode})
	if err != nil {
		t.Fatal(err)
	}
	m := res.Summary.Metadata
	if m.Complete || m.IncompleteReason == "" {
		t.Fatalf("metadata %+v", m)
	}
	found := false
	for _, c := range res.Summary.Caveats {
		found = found || c.Code == report.CaveatRunIncomplete
	}
	if !found {
		t.Fatal("an interrupted run must carry the RUN_INCOMPLETE caveat")
	}
	for _, p := range res.Summary.REST {
		for _, b := range p.Brokers {
			if b.Coverage.SkippedCanceled == 0 || b.Coverage.OK == 0 {
				t.Errorf("%s/%s coverage %+v", p.Plan.ID, b.Broker, b.Coverage)
			}
		}
	}
}

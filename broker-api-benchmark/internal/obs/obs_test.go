package obs_test

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/obs"
)

func TestLoggerRedacts(t *testing.T) {
	var buf bytes.Buffer
	log := obs.NewLogger(&buf, slog.LevelInfo)
	log.Info("request", "broker", "zerodha", "Authorization", "token key:s3cr3t-A", "access_token", "s3cr3t-B",
		"cred", brokers.Secret("s3cr3t-C"), slog.Group("headers", "api_key", "s3cr3t-D", "x-api-secret", "s3cr3t-E"),
		"correlation_id", "r/full/zerodha/3")
	out := buf.String()
	if strings.Contains(out, "s3cr3t") {
		t.Fatalf("a secret reached the log: %s", out)
	}
	for _, want := range []string{`"broker":"zerodha"`, `"correlation_id":"r/full/zerodha/3"`, obs.Redacted} {
		if !strings.Contains(out, want) {
			t.Errorf("log lacks %s: %s", want, out)
		}
	}
	log.Debug("hidden")
	if strings.Contains(buf.String(), "hidden") {
		t.Error("debug line logged at info level")
	}
}

func sample(st domain.Status, src *int64) domain.Sample {
	s := domain.Sample{
		Broker: domain.Groww, PlanID: "full", Operation: domain.OpQuoteFull, Status: st, StartNs: 0, EndNs: 40_000_000,
		ObservedAtUnixNs: 2_000_000_000, SourceTsUnixNs: src, SourceTsKind: domain.SourceTsNone,
	}
	if src != nil {
		s.SourceTsKind = domain.SourceTsLastTradeTime
	}
	return s
}

func TestMetrics(t *testing.T) {
	m := obs.NewMetrics("r", domain.ModeFixture, "simulated")
	src := int64(1_700_000_000)
	m.Sample(sample(domain.StatusOK, &src))
	m.Sample(sample(domain.StatusOK, nil))
	m.Sample(sample(domain.StatusRateLimited, nil))
	m.Sample(sample(domain.StatusAuthError, nil))
	m.Skipped(domain.Groww, "full", "backoff")
	m.Tick(domain.Groww, "ticks", true, 20_000_000)
	m.Tick(domain.Groww, "ticks", false, 0)
	m.StreamConnect(domain.Groww, "ticks", domain.StatusOK)
	m.Outage(domain.Groww, "ticks", "closed")
	raw, err := m.Text()
	if err != nil {
		t.Fatal(err)
	}
	text := string(raw)
	for _, want := range []string{
		`brokerbench_requests_total{broker="groww",operation="quote_full",plan="full",status="ok"} 2`,
		`brokerbench_requests_total{broker="groww",operation="quote_full",plan="full",status="rate_limited"} 1`,
		`brokerbench_requests_total{broker="groww",operation="quote_full",plan="full",status="auth_error"} 1`,
		// Only successful requests are timed; only one carried a timestamp.
		`brokerbench_request_duration_seconds_count{broker="groww",operation="quote_full",plan="full"} 2`,
		`brokerbench_quote_age_seconds_count{broker="groww",kind="last_trade_time",plan="full"} 1`,
		`brokerbench_quote_age_seconds_sum{broker="groww",kind="last_trade_time",plan="full"} 0.3`,
		`brokerbench_source_timestamp_missing_total{broker="groww",plan="full"} 1`,
		`brokerbench_slots_skipped_total{broker="groww",plan="full",reason="backoff"} 1`,
		`brokerbench_stream_ticks_total{broker="groww",plan="ticks",source_ts="present"} 1`,
		`brokerbench_stream_ticks_total{broker="groww",plan="ticks",source_ts="missing"} 1`,
		`brokerbench_tick_age_seconds_count{broker="groww",plan="ticks"} 1`,
		`brokerbench_stream_connects_total{broker="groww",plan="ticks",status="ok"} 1`,
		`brokerbench_stream_outages_total{broker="groww",cause="closed",plan="ticks"} 1`,
		`brokerbench_run_info{mode="fixture",run_id="r",transport="simulated"} 1`,
	} {
		if !strings.Contains(text, want) {
			t.Errorf("metrics lack %s", want)
		}
	}
	for _, name := range obs.MetricNames() {
		if !strings.Contains(text, "# TYPE "+name+" ") {
			t.Errorf("metric %s is not exported", name)
		}
	}
	if strings.Contains(text, "go_goroutines") || strings.Contains(text, "process_") {
		t.Error("the registry exports more than the benchmark's own series")
	}
}

func TestServe(t *testing.T) {
	m := obs.NewMetrics("r", domain.ModeFixture, "loopback")
	ctx, cancel := context.WithCancel(context.Background())
	addr, err := m.Serve(ctx, "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	get := func(path string) (int, string) {
		resp, err := http.Get("http://" + addr + path)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(resp.Body)
		return resp.StatusCode, string(body)
	}
	if code, body := get("/healthz"); code != 200 || body != "ok\n" {
		t.Fatalf("healthz: %d %q", code, body)
	}
	if code, body := get("/metrics"); code != 200 || !strings.Contains(body, obs.MetricRunInfo) {
		t.Fatalf("metrics: %d", code)
	}
	if code, _ := get("/debug/pprof/"); code != 404 {
		t.Fatalf("unexpected endpoint served: %d", code)
	}
	cancel()
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := http.Get("http://" + addr + "/healthz"); err != nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the endpoint kept serving after the context ended")
		}
		time.Sleep(20 * time.Millisecond)
	}
	if _, err := m.Serve(context.Background(), "256.0.0.1:1"); domain.CodeOf(err) != domain.CodeSourceUnavailable {
		t.Fatalf("bad address: %v", err)
	}
}

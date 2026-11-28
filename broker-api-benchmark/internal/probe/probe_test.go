package probe

import (
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net/http"
	"net/http/httptrace"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

var epoch = time.Date(2026, 11, 27, 4, 45, 0, 0, time.UTC)

func instrument() domain.InstrumentRef {
	return domain.InstrumentRef{
		InstrumentID: "SYN-NSE-EQ-0001", Exchange: "NSE", Segment: "CASH", Symbol: "SYNTHA", TickSizePaise: 5, Synthetic: true,
		EffectiveFrom: "2026-01-01",
		BrokerKeys:    map[domain.BrokerID]map[string]string{domain.Zerodha: {"exchange_tradingsymbol": "NSE:SYNTHA"}},
	}
}

type rtFunc func(*http.Request) (*http.Response, error)

func (f rtFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func respond(code int, body string) *http.Response {
	return &http.Response{StatusCode: code, Header: http.Header{}, Body: io.NopCloser(strings.NewReader(body))}
}

func prober(t *testing.T, clk clock.Clock, rt http.RoundTripper) *HTTP {
	t.Helper()
	a, _ := brokers.Get(domain.Zerodha)
	g, err := NewGuard(rt, "https://zerodha.fixture.invalid", a.Profile())
	if err != nil {
		t.Fatal(err)
	}
	return &HTTP{
		Clock: clk, Client: NewClient(g), Adapter: a, BaseURL: "https://zerodha.fixture.invalid",
		Cred: brokers.Credential{"api_key": "k", "access_token": "t"}, Inst: instrument(), Epoch: epoch, RunID: "r",
	}
}

func plan() domain.ProbePlan {
	return domain.ProbePlan{
		SchemaVersion: domain.SchemaProbePlan, ID: "full", Endpoint: domain.OpQuoteFull,
		Rate: domain.Rate{MaxRequests: 1, Per: domain.Duration(2 * time.Second)}, Window: domain.Window{Duration: domain.Duration(time.Minute)},
		Timeout: domain.Duration(time.Second), Connection: domain.ConnReuse,
	}
}

func TestGuardRefusesEverythingButAllowlistedReads(t *testing.T) {
	a, _ := brokers.Get(domain.Zerodha)
	calls := 0
	g, err := NewGuard(rtFunc(func(*http.Request) (*http.Response, error) {
		calls++
		return respond(200, "{}"), nil
	}), "https://api.kite.trade", a.Profile())
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		method, url string
		want        domain.ErrorCode
	}{
		{"GET", "https://api.kite.trade/quote?i=NSE:SYNTHA", ""},
		{"GET", "https://api.kite.trade/quote/ltp?i=NSE:SYNTHA", ""},
		{"POST", "https://api.kite.trade/orders/regular", domain.CodeWriteBlocked},
		{"PUT", "https://api.kite.trade/orders/regular/1", domain.CodeWriteBlocked},
		{"DELETE", "https://api.kite.trade/orders/regular/1", domain.CodeWriteBlocked},
		{"POST", "https://api.kite.trade/quote", domain.CodeWriteBlocked},
		{"GET", "https://api.kite.trade/quote/../orders", domain.CodeWriteBlocked},
		{"GET", "https://api.kite.trade/user/margins", domain.CodeWriteBlocked},
		{"GET", "https://api.kite.trade.evil.invalid/quote", domain.CodeHostNotAllowed},
		{"GET", "https://api.kite.trade:8443/quote", domain.CodeHostNotAllowed},
		{"GET", "http://api.kite.trade/quote", domain.CodeHostNotAllowed},
	}
	allowed := 0
	for _, tc := range cases {
		req, err := http.NewRequest(tc.method, tc.url, nil)
		if err != nil {
			t.Fatal(err)
		}
		_, err = g.RoundTrip(req)
		if got := domain.CodeOf(err); got != tc.want {
			t.Errorf("%s %s: code %q, want %q", tc.method, tc.url, got, tc.want)
		}
		if tc.want == "" {
			allowed++
		}
	}
	if calls != allowed {
		t.Fatalf("%d requests reached the transport, want only the %d allowed ones", calls, allowed)
	}
	if _, err := NewGuard(nil, "not a url", a.Profile()); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Errorf("invalid base URL: %v", err)
	}
}

func TestClientDoesNotFollowRedirects(t *testing.T) {
	calls := 0
	p := prober(t, clock.NewVirtual(epoch), rtFunc(func(*http.Request) (*http.Response, error) {
		calls++
		r := respond(302, "")
		r.Header.Set("Location", "https://elsewhere.invalid/quote")
		return r, nil
	}))
	res, err := p.Probe(context.Background(), plan(), 0, epoch, false)
	if err != nil {
		t.Fatal(err)
	}
	if calls != 1 || res.Sample.Status != domain.StatusMalformedResponse || *res.Sample.HTTPStatus != 302 {
		t.Fatalf("calls=%d status=%s: a redirect must be recorded, not followed", calls, res.Sample.Status)
	}
}

func TestProbeRecordsOneSamplePerAttempt(t *testing.T) {
	clk := clock.NewVirtual(epoch)
	calls := 0
	p := prober(t, clk, rtFunc(func(r *http.Request) (*http.Response, error) {
		calls++
		_ = clk.Sleep(r.Context(), 40*time.Millisecond)
		return respond(500, `{"status":"error","error_type":"GeneralException"}`), nil
	}))
	intended := epoch.Add(-10 * time.Millisecond)
	res, err := p.Probe(context.Background(), plan(), 7, intended, true)
	if err != nil {
		t.Fatal(err)
	}
	s := res.Sample
	if calls != 1 {
		t.Fatalf("%d attempts: a failed probe must not be retried", calls)
	}
	if s.Status != domain.StatusServerError || s.RTTNs() != (40*time.Millisecond).Nanoseconds() || s.ScheduleLagNs() != (10*time.Millisecond).Nanoseconds() {
		t.Fatalf("sample %+v", s)
	}
	if s.Slot != 7 || !s.Warmup || s.CorrelationID != "r/full/zerodha/7" || s.SchemaVersion != domain.SchemaSample {
		t.Fatalf("identity %+v", s)
	}
	if s.SourceTsUnixNs != nil || s.SourceTsKind != domain.SourceTsNone {
		t.Fatal("a failed response has no source timestamp")
	}
	if err := s.Validate(); err != nil {
		t.Fatal(err)
	}
}

func TestProbeLeavesMissingSourceTimestampUnknown(t *testing.T) {
	clk := clock.NewVirtual(epoch)
	body := `{"status":"success","data":{"NSE:SYNTHA":{"last_price":101.5}}}`
	p := prober(t, clk, rtFunc(func(*http.Request) (*http.Response, error) { return respond(200, body), nil }))
	res, err := p.Probe(context.Background(), plan(), 0, epoch, false)
	if err != nil {
		t.Fatal(err)
	}
	s := res.Sample
	if s.Status != domain.StatusOK || s.SourceTsUnixNs != nil || s.SourceTsInvalid || s.SourceTsKind != domain.SourceTsNone {
		t.Fatalf("sample %+v: the timestamp must stay nil", s)
	}
	if _, ok := s.QuoteAgeNs(); ok {
		t.Fatal("a quote age was computed without a source timestamp")
	}
	// Phases that did not happen are unknown, not zero.
	if s.Phases.DNSNs != nil || s.Phases.ConnectNs != nil || s.Phases.TLSNs != nil || s.Phases.TTFBNs != nil || s.Phases.ConnReused != nil {
		t.Fatalf("phases %+v: nothing was traced", s.Phases)
	}
}

func TestProbeClassifiesTransportFailures(t *testing.T) {
	clk := clock.NewVirtual(epoch)
	reset := rtFunc(func(*http.Request) (*http.Response, error) { return nil, errors.New("connection reset by peer") })
	res, err := prober(t, clk, reset).Probe(context.Background(), plan(), 0, epoch, false)
	if err != nil || res.Sample.Status != domain.StatusNetworkError || res.Sample.HTTPStatus != nil {
		t.Fatalf("reset: %v %+v", err, res.Sample)
	}
	deadline := rtFunc(func(*http.Request) (*http.Response, error) { return nil, context.DeadlineExceeded })
	res, err = prober(t, clk, deadline).Probe(context.Background(), plan(), 0, epoch, false)
	if err != nil || res.Sample.Status != domain.StatusTimeout {
		t.Fatalf("timeout: %v %+v", err, res.Sample)
	}
	big := rtFunc(func(*http.Request) (*http.Response, error) { return respond(200, strings.Repeat("x", maxBody+10)), nil })
	res, err = prober(t, clk, big).Probe(context.Background(), plan(), 0, epoch, false)
	if err != nil || res.Sample.Status != domain.StatusMalformedResponse {
		t.Fatalf("oversized body: %v %+v", err, res.Sample)
	}
	// A refusal by a safety boundary aborts instead of becoming a sample.
	capped := rtFunc(func(*http.Request) (*http.Response, error) {
		return nil, domain.E(domain.CodeRateBudgetExceeded, "request cap reached")
	})
	if _, err = prober(t, clk, capped).Probe(context.Background(), plan(), 0, epoch, false); domain.CodeOf(err) != domain.CodeRateBudgetExceeded {
		t.Fatalf("cap: %v", err)
	}
}

// The tracer turns httptrace events into phase durations and reports a phase
// only when both its start and its successful end were seen.
func TestTracerPhases(t *testing.T) {
	clk := clock.NewVirtual(epoch)
	step := func(d time.Duration) { _ = clk.Sleep(context.Background(), d) }
	tr := &tracer{clk: clk}
	h := tr.hooks()
	start := clk.Now()
	h.DNSStart(httptrace.DNSStartInfo{})
	step(3 * time.Millisecond)
	h.DNSDone(httptrace.DNSDoneInfo{})
	h.ConnectStart("tcp", "192.0.2.1:443")
	step(5 * time.Millisecond)
	h.ConnectDone("tcp", "192.0.2.1:443", nil)
	h.TLSHandshakeStart()
	step(11 * time.Millisecond)
	h.TLSHandshakeDone(tls.ConnectionState{}, nil)
	h.GotConn(httptrace.GotConnInfo{Reused: false})
	step(40 * time.Millisecond)
	h.GotFirstResponseByte()
	p := tr.phases(start)
	ms := int64(time.Millisecond)
	if *p.DNSNs != 3*ms || *p.ConnectNs != 5*ms || *p.TLSNs != 11*ms || *p.TTFBNs != 59*ms || *p.ConnReused {
		t.Fatalf("phases dns=%d connect=%d tls=%d ttfb=%d reused=%v", *p.DNSNs, *p.ConnectNs, *p.TLSNs, *p.TTFBNs, *p.ConnReused)
	}

	// A reused connection: only GotConn and the first byte.
	tr = &tracer{clk: clk}
	h = tr.hooks()
	start = clk.Now()
	h.GotConn(httptrace.GotConnInfo{Reused: true})
	step(20 * time.Millisecond)
	h.GotFirstResponseByte()
	p = tr.phases(start)
	if p.DNSNs != nil || p.ConnectNs != nil || p.TLSNs != nil || !*p.ConnReused || *p.TTFBNs != 20*ms {
		t.Fatalf("reused connection phases %+v", p)
	}

	// A failed handshake is not a measured phase.
	tr = &tracer{clk: clk}
	h = tr.hooks()
	h.DNSStart(httptrace.DNSStartInfo{})
	h.DNSDone(httptrace.DNSDoneInfo{Err: errors.New("no such host")})
	h.ConnectStart("tcp", "x")
	h.ConnectDone("tcp", "x", errors.New("refused"))
	h.TLSHandshakeStart()
	h.TLSHandshakeDone(tls.ConnectionState{}, errors.New("bad certificate"))
	p = tr.phases(clk.Now())
	if p.DNSNs != nil || p.ConnectNs != nil || p.TLSNs != nil || p.TTFBNs != nil || p.ConnReused != nil {
		t.Fatalf("failed phases must stay unknown: %+v", p)
	}
}

func TestWireTickKeepsMissingTimestampNil(t *testing.T) {
	seq, ms := int64(4), int64(1795754707123)
	tk := WireTick{Seq: &seq, SourceTsUnixMs: &ms}.ToTick()
	if tk.SourceTs == nil || tk.SourceTs.UnixMilli() != ms || *tk.Seq != 4 {
		t.Fatalf("tick %+v", tk)
	}
	if tk = (WireTick{Seq: &seq}).ToTick(); tk.SourceTs != nil {
		t.Fatal("a tick without a source timestamp must not get one")
	}
}

package broker

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// stubRT is an in-memory broker: no test in this package opens a socket.
type stubRT struct {
	mu    sync.Mutex
	reqs  []*http.Request
	bodys []string
	fn    func(n int, r *http.Request, body string) (*http.Response, error)
}

func (s *stubRT) RoundTrip(r *http.Request) (*http.Response, error) {
	var body string
	if r.Body != nil {
		b, _ := io.ReadAll(r.Body)
		body = string(b)
	}
	s.mu.Lock()
	s.reqs = append(s.reqs, r)
	s.bodys = append(s.bodys, body)
	n := len(s.reqs)
	s.mu.Unlock()
	return s.fn(n, r, body)
}

func (s *stubRT) count() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.reqs)
}

func reply(status int, body string) (*http.Response, error) {
	return &http.Response{StatusCode: status, Header: http.Header{"Content-Type": {"application/json"}}, Body: io.NopCloser(strings.NewReader(body))}, nil
}

func always(status int, body string) func(int, *http.Request, string) (*http.Response, error) {
	return func(int, *http.Request, string) (*http.Response, error) { return reply(status, body) }
}

const fxHost = "127.0.0.1:8787"

func fxClient(rt http.RoundTripper) *Client {
	c := NewClient(HostPolicy{Mode: contract.ModeFixture, Hosts: []string{fxHost}}, rt)
	c.Sleep = func(context.Context, time.Duration) error { return nil }
	return c
}

func mustURL(t testing.TB, raw string) *url.URL {
	t.Helper()
	u, err := url.Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	return u
}

func TestHostPolicy(t *testing.T) {
	live := HostPolicy{Mode: contract.ModeLiveReadOnly, Hosts: []string{"api.upstox.com"}}
	sandbox := HostPolicy{Mode: contract.ModeSandbox, Hosts: []string{"api-sandbox.upstox.com"}}
	fixture := HostPolicy{Mode: contract.ModeFixture, Hosts: []string{fxHost, "api.upstox.com"}} // a misconfigured allowlist
	paper := HostPolicy{Mode: contract.ModePaper, Hosts: []string{fxHost}}
	cases := []struct {
		name string
		p    HostPolicy
		url  string
		ok   bool
	}{
		{"live allowed", live, "https://api.upstox.com/v2/user/profile", true},
		{"live other host", live, "https://api-hft.upstox.com/v2/order/place", false},
		{"live lookalike suffix", live, "https://api.upstox.com.evil.example/v2", false},
		{"live lookalike prefix", live, "https://evil-api.upstox.com/v2", false},
		{"live with port", live, "https://api.upstox.com:8443/v2", false},
		{"live plain http", live, "http://api.upstox.com/v2", false},
		{"live userinfo", live, "https://user:pw@api.upstox.com/v2", false},
		{"live userinfo trick", live, "https://api.upstox.com@evil.example/v2", false},
		{"live other scheme", live, "ftp://api.upstox.com/v2", false},
		{"live no host", live, "/v2/user/profile", false},
		{"sandbox allowed", sandbox, "https://api-sandbox.upstox.com/v2/order/place", true},
		{"sandbox to production", sandbox, "https://api.upstox.com/v2/order/place", false},
		{"sandbox to production hft", sandbox, "https://api-hft.upstox.com/v2/order/place", false},
		{"fixture loopback http", fixture, "http://127.0.0.1:8787/fixture-broker/upstox/v2", true},
		{"fixture other loopback port", fixture, "http://127.0.0.1:9999/x", false},
		{"fixture production even if allowlisted", fixture, "https://api.upstox.com/v2/user/profile", false},
		{"paper production", paper, "https://api.kite.trade/user/profile", false},
		{"paper loopback", paper, "http://127.0.0.1:8787/x", true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			err := c.p.Check(mustURL(t, c.url))
			if c.ok && err != nil {
				t.Fatalf("refused: %v", err)
			}
			if !c.ok && !contract.IsCode(err, contract.CodeHostNotAllowed) {
				t.Fatalf("got %v, want HOST_NOT_ALLOWED", err)
			}
		})
	}
	if err := live.Check(nil); !contract.IsCode(err, contract.CodeHostNotAllowed) {
		t.Fatalf("nil URL: %v", err)
	}
	for host, want := range map[string]bool{"127.0.0.1": true, "127.0.0.1:80": true, "localhost:1": true, "[::1]:8787": true, "::1": true,
		"127.0.0.1.evil.example": false, "localhost.evil.example": false, "0.0.0.0": false, "192.168.1.10:80": false, "": false} {
		if got := IsLoopbackHost(host); got != want {
			t.Errorf("IsLoopbackHost(%q) = %v", host, got)
		}
	}
}

func TestClientRefusesDisallowedHostBeforeSending(t *testing.T) {
	rt := &stubRT{fn: always(200, `{}`)}
	c := fxClient(rt)
	req, _ := http.NewRequest(http.MethodGet, "https://api.upstox.com/v2/user/profile", nil)
	var obs []Observation
	c.Observe = func(o Observation) { obs = append(obs, o) }
	if _, err := c.Do(context.Background(), "op", req, true); !contract.IsCode(err, contract.CodeHostNotAllowed) {
		t.Fatalf("got %v", err)
	}
	if rt.count() != 0 {
		t.Fatal("a request to a disallowed host reached the transport")
	}
	if len(obs) != 1 || obs[0].Attempts != 0 || obs[0].Err == nil {
		t.Fatalf("observation = %+v", obs)
	}
}

func TestClientRetriesOnlySafeReads(t *testing.T) {
	const u = "http://" + fxHost + "/x"
	cases := []struct {
		name     string
		method   string
		body     string
		safeRead bool
		statuses []int // one per attempt; 0 means a transport error
		wantSent int
		wantCode contract.Code
		wantHTTP int
	}{
		{"safe GET retried on 503 then ok", "GET", "", true, []int{503, 200}, 2, "", 200},
		{"safe GET retried on 502, 504 then ok", "GET", "", true, []int{502, 504, 200}, 3, "", 200},
		{"safe GET retried on transport error", "GET", "", true, []int{0, 200}, 2, "", 200},
		{"safe GET gives up after max retries", "GET", "", true, []int{503, 503, 503, 200}, 3, "", 503},
		{"safe GET transport errors exhaust", "GET", "", true, []int{0, 0, 0, 200}, 3, contract.CodeSourceUnavailable, 0},
		{"safe GET not retried on 500", "GET", "", true, []int{500, 200}, 1, "", 500},
		{"safe GET not retried on 429", "GET", "", true, []int{429, 200}, 1, "", 429},
		{"safe GET not retried on 401", "GET", "", true, []int{401, 200}, 1, "", 401},
		{"GET not flagged safe is sent once", "GET", "", false, []int{503, 200}, 1, "", 503},
		{"GET not flagged safe, transport error", "GET", "", false, []int{0, 200}, 1, contract.CodeSourceUnavailable, 0},
		{"POST is never retried even if flagged", "POST", "a=b", true, []int{503, 200}, 1, "", 503},
		{"POST transport error is never retried", "POST", "a=b", true, []int{0, 200}, 1, contract.CodeSourceUnavailable, 0},
		{"DELETE is never retried", "DELETE", "", true, []int{502, 200}, 1, "", 502},
		{"PUT is never retried", "PUT", "x", true, []int{504, 200}, 1, "", 504},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			rt := &stubRT{fn: func(n int, _ *http.Request, _ string) (*http.Response, error) {
				st := c.statuses[n-1]
				if st == 0 {
					return nil, &net.OpError{Op: "dial", Err: errors.New("connection refused")}
				}
				return reply(st, `{}`)
			}}
			cl := fxClient(rt)
			var slept []time.Duration
			cl.Sleep = func(_ context.Context, d time.Duration) error { slept = append(slept, d); return nil }
			var obs Observation
			cl.Observe = func(o Observation) { obs = o }
			var body io.Reader
			if c.body != "" {
				body = strings.NewReader(c.body)
			}
			req, _ := http.NewRequest(c.method, u, body)
			resp, err := cl.Do(context.Background(), "op", req, c.safeRead)
			if rt.count() != c.wantSent {
				t.Fatalf("sent %d requests, want %d", rt.count(), c.wantSent)
			}
			if contract.CodeOf(err) != c.wantCode {
				t.Fatalf("err = %v, want code %q", err, c.wantCode)
			}
			if c.wantHTTP != 0 && (resp == nil || resp.Status != c.wantHTTP) {
				t.Fatalf("resp = %+v, want HTTP %d", resp, c.wantHTTP)
			}
			if obs.Attempts != c.wantSent || obs.Op != "op" {
				t.Fatalf("observation = %+v", obs)
			}
			if len(slept) != c.wantSent-1 {
				t.Fatalf("slept %v between %d attempts", slept, c.wantSent)
			}
			for i, d := range slept {
				if want := cl.Backoff << i; d != want {
					t.Errorf("backoff %d = %v, want %v", i, d, want)
				}
			}
		})
	}
}

func TestClientBoundsResponseSize(t *testing.T) {
	big := strings.Repeat("x", 2048)
	rt := &stubRT{fn: always(200, big)}
	c := fxClient(rt)
	c.MaxBody = 1024
	req, _ := http.NewRequest(http.MethodGet, "http://"+fxHost+"/x", nil)
	if _, err := c.Do(context.Background(), "op", req, false); !contract.IsCode(err, contract.CodeSourceUnavailable) {
		t.Fatalf("oversized body: %v", err)
	}
	c.MaxBody = 2048
	if resp, err := c.Do(context.Background(), "op", req, false); err != nil || len(resp.Body) != 2048 {
		t.Fatalf("body at the limit: %v", err)
	}
}

func TestClientNeverFollowsRedirects(t *testing.T) {
	// The stub would serve the redirect target if asked; it must not be asked.
	rt := &stubRT{fn: func(n int, r *http.Request, _ string) (*http.Response, error) {
		resp, _ := reply(302, "")
		resp.Header.Set("Location", "https://api.upstox.com/v2/user/profile")
		return resp, nil
	}}
	c := fxClient(rt)
	req, _ := http.NewRequest(http.MethodGet, "http://"+fxHost+"/x", nil)
	req.Header.Set("Authorization", "Bearer synthetic-token-0123456789abcdef")
	resp, err := c.Do(context.Background(), "op", req, true)
	if err != nil || resp.Status != 302 {
		t.Fatalf("resp = %+v, err = %v", resp, err)
	}
	if rt.count() != 1 {
		t.Fatalf("the client followed a redirect (%d requests)", rt.count())
	}
}

func TestClientTimeoutAndCancellation(t *testing.T) {
	rt := &stubRT{fn: func(_ int, r *http.Request, _ string) (*http.Response, error) {
		<-r.Context().Done()
		return nil, r.Context().Err()
	}}
	c := fxClient(rt)
	c.Timeout = 20 * time.Millisecond
	c.MaxRetries = 1
	req, _ := http.NewRequest(http.MethodGet, "http://"+fxHost+"/slow?access_token=synthetic-query-secret-value", nil)
	_, err := c.Do(context.Background(), "op", req, true)
	if !contract.IsCode(err, contract.CodeSourceUnavailable) || !strings.Contains(err.Error(), "timed out") {
		t.Fatalf("got %v", err)
	}
	if strings.Contains(err.Error(), "synthetic-query-secret-value") || strings.Contains(err.Error(), "/slow") {
		t.Fatalf("the error exposes the request URL: %v", err)
	}
	var ce *contract.Error
	if !errors.As(err, &ce) || !ce.Retryable {
		t.Fatalf("a timeout must be marked retryable: %+v", ce)
	}
	if rt.count() != 2 {
		t.Fatalf("sent %d, want 2 (one retry)", rt.count())
	}

	// A cancelled caller stops retries at once.
	rt2 := &stubRT{fn: func(_ int, r *http.Request, _ string) (*http.Response, error) { return nil, context.Canceled }}
	c2 := fxClient(rt2)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := c2.Do(ctx, "op", req, true); err == nil {
		t.Fatal("cancelled call succeeded")
	}
	if rt2.count() > 1 {
		t.Fatalf("retried %d times after cancellation", rt2.count())
	}
}

// Go's *url.Error prints the whole URL. Kite's logout and Dhan's consent calls
// carry credentials in the query string, so the URL must never reach an error.
func TestTransportErrorsDoNotCarryTheURL(t *testing.T) {
	const secret = "synthetic-access-token-in-query"
	target := "http://" + fxHost + "/session/token?api_key=synthetic-key&access_token=" + secret
	for name, cause := range map[string]error{
		"url.Error":   &url.Error{Op: "Delete", URL: target, Err: errors.New("EOF")},
		"net.OpError": &net.OpError{Op: "read", Err: fmt.Errorf("reset while reading %s", target)},
		"plain":       fmt.Errorf("something about %s", target),
	} {
		t.Run(name, func(t *testing.T) {
			rt := &stubRT{fn: func(int, *http.Request, string) (*http.Response, error) { return nil, cause }}
			req, _ := http.NewRequest(http.MethodDelete, target, nil)
			_, err := fxClient(rt).Do(context.Background(), "logout", req, false)
			if err == nil {
				t.Fatal("no error")
			}
			for _, leak := range []string{secret, "synthetic-key", "access_token", "/session/token"} {
				if strings.Contains(err.Error(), leak) {
					t.Fatalf("error exposes %q: %v", leak, err)
				}
			}
			if errors.Unwrap(err) != nil {
				t.Fatalf("the raw transport error is still reachable through Unwrap: %v", errors.Unwrap(err))
			}
		})
	}
}

func TestDefaultTransportIgnoresAmbientProxy(t *testing.T) {
	c := NewClient(HostPolicy{Mode: contract.ModeLiveReadOnly}, nil)
	tr, ok := c.HTTP.Transport.(*http.Transport)
	if !ok {
		t.Fatalf("transport is %T", c.HTTP.Transport)
	}
	if tr.Proxy != nil {
		t.Fatal("the broker client would route credentials through HTTP(S)_PROXY")
	}
	if c.Timeout <= 0 || c.Timeout > 30*time.Second || c.MaxRetries < 1 || c.MaxRetries > 3 || c.MaxBody <= 0 {
		t.Fatalf("defaults are not bounded: %+v", c)
	}
}

type fakeTime struct {
	mu    sync.Mutex
	now   time.Time
	slept []time.Duration
}

func (f *fakeTime) Now() time.Time {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.now
}

func (f *fakeTime) Sleep(_ context.Context, d time.Duration) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.slept = append(f.slept, d)
	f.now = f.now.Add(d)
	return nil
}

func TestLimiter(t *testing.T) {
	ft := &fakeTime{now: time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)}
	l := NewLimiter(2, 3) // 2 a second, burst of 3
	l.Now, l.Sleep = ft.Now, ft.Sleep
	ctx := context.Background()
	for i := 0; i < 3; i++ {
		if err := l.Wait(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if len(ft.slept) != 0 {
		t.Fatalf("the burst was paced: %v", ft.slept)
	}
	start := ft.Now()
	for i := 0; i < 4; i++ {
		if err := l.Wait(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if got := ft.Now().Sub(start); got < 1990*time.Millisecond || got > 2010*time.Millisecond {
		t.Fatalf("4 requests beyond the burst at 2/s took %v, want about 2s", got)
	}
	// Idle time refills the bucket, but never beyond the burst.
	ft.mu.Lock()
	ft.now = ft.now.Add(time.Hour)
	ft.slept = nil
	ft.mu.Unlock()
	for i := 0; i < 3; i++ {
		_ = l.Wait(ctx)
	}
	if len(ft.slept) != 0 {
		t.Fatalf("burst after idle was paced: %v", ft.slept)
	}
	_ = l.Wait(ctx)
	if len(ft.slept) == 0 {
		t.Fatal("an hour of idle time allowed more than the burst")
	}
	// A clock that steps backwards must not hand out or destroy capacity.
	ft.mu.Lock()
	ft.now = ft.now.Add(-time.Hour)
	ft.slept = nil
	ft.mu.Unlock()
	if err := l.Wait(ctx); err != nil {
		t.Fatal(err)
	}
	if n := len(ft.slept); n != 1 || ft.slept[0] > time.Second {
		t.Fatalf("after a backwards clock step the limiter slept %v", ft.slept)
	}

	var nilLimiter *Limiter
	if err := nilLimiter.Wait(ctx); err != nil {
		t.Fatalf("nil limiter: %v", err)
	}
	if d := NewLimiter(0, 0); d.rate != DefaultRatePerSecond || d.burst != 1 {
		t.Fatalf("defaults = %+v", d)
	}
}

func TestLimiterCancellation(t *testing.T) {
	l := NewLimiter(0.001, 1)
	ctx, cancel := context.WithCancel(context.Background())
	if err := l.Wait(ctx); err != nil {
		t.Fatal(err)
	}
	cancel()
	if err := l.Wait(ctx); !contract.IsCode(err, contract.CodeSourceUnavailable) {
		t.Fatalf("got %v", err)
	}
}

func TestClientUsesLimiterForEveryAttempt(t *testing.T) {
	ft := &fakeTime{now: time.Unix(1_800_000_000, 0)}
	l := NewLimiter(1, 1)
	l.Now, l.Sleep = ft.Now, ft.Sleep
	rt := &stubRT{fn: always(503, `{}`)}
	c := fxClient(rt)
	c.Limiter = l
	req, _ := http.NewRequest(http.MethodGet, "http://"+fxHost+"/x", nil)
	if _, err := c.Do(context.Background(), "op", req, true); err != nil {
		t.Fatal(err)
	}
	if rt.count() != 3 {
		t.Fatalf("sent %d", rt.count())
	}
	if len(ft.slept) != 2 {
		t.Fatalf("3 attempts at 1/s with burst 1 must wait twice, waited %v", ft.slept)
	}
}

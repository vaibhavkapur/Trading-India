package gateway

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

const testBaseURL = "http://127.0.0.1:8787"

// fakeClock is a manually advanced clock shared by the gateway and the
// fixture broker.
type fakeClock struct {
	mu sync.Mutex
	t  time.Time
}

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t
}

func (c *fakeClock) Advance(d time.Duration) {
	c.mu.Lock()
	c.t = c.t.Add(d)
	c.mu.Unlock()
}

func (c *fakeClock) Set(t time.Time) {
	c.mu.Lock()
	c.t = t
	c.mu.Unlock()
}

// syncBuffer is a goroutine-safe log sink.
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

// env is a fixture-mode gateway with a controllable clock and captured logs.
type env struct {
	t     testing.TB
	gw    *Gateway
	clock *fakeClock
	logs  *syncBuffer
	root  string
	ctx   context.Context
}

// fixtureStart is 09:30 IST on a synthetic trading day.
var fixtureStart = time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)

func newEnv(t testing.TB) *env {
	t.Helper()
	e := &env{t: t, clock: &fakeClock{t: fixtureStart}, logs: &syncBuffer{}, root: t.TempDir(), ctx: context.Background()}
	e.open()
	return e
}

func (e *env) config() Config {
	return Config{
		Mode:          contract.ModeFixture,
		DataDir:       e.root,
		PublicBaseURL: testBaseURL,
		Clock:         e.clock.Now,
		Logger:        slog.New(slog.NewJSONHandler(e.logs, &slog.HandlerOptions{Level: slog.LevelDebug})),
	}
}

func (e *env) open() {
	e.t.Helper()
	gw, err := Open(e.ctx, e.config())
	if err != nil {
		e.t.Fatalf("open gateway: %v", err)
	}
	e.gw = gw
	e.t.Cleanup(func() { _ = gw.Close() })
}

// reopen closes the gateway and opens it again on the same data directory, as
// a process restart would.
func (e *env) reopen() {
	e.t.Helper()
	if err := e.gw.Close(); err != nil {
		e.t.Fatalf("close: %v", err)
	}
	e.open()
}

func (e *env) account(b contract.Broker, label string) contract.BrokerAccountRef {
	e.t.Helper()
	a, err := e.gw.RegisterAccount(e.ctx, b, label)
	if err != nil {
		e.t.Fatalf("register %s: %v", b, err)
	}
	return a
}

// callbackFor starts a login and plays the user approving (or denying) on the
// synthetic broker's page. It returns the callback query the broker would send
// the browser back with, and the ticket holding the nonce cookie value.
func (e *env) callbackFor(acct contract.BrokerAccountRef, approve bool) (url.Values, LoginTicket) {
	e.t.Helper()
	ticket, err := e.gw.StartLogin(e.ctx, acct.ID)
	if err != nil {
		e.t.Fatalf("start login %s: %v", acct.Broker, err)
	}
	redirect, err := e.gw.FixtureConsent(ticket.AuthURL.Reveal(), approve)
	if err != nil {
		e.t.Fatalf("fixture consent %s: %v", acct.Broker, err)
	}
	u, err := url.Parse(redirect)
	if err != nil {
		e.t.Fatal(err)
	}
	if want := "/callback/" + string(acct.Broker); u.Path != want || !strings.HasPrefix(redirect, testBaseURL) {
		e.t.Fatalf("broker redirected to %s%s, want %s%s", u.Host, u.Path, testBaseURL, want)
	}
	return u.Query(), ticket
}

// login runs a complete, approved login for the broker's supported flow.
func (e *env) login(acct contract.BrokerAccountRef) contract.TokenMetadata {
	e.t.Helper()
	if acct.Broker == contract.BrokerGroww {
		tok, err := e.gw.KeyLogin(e.ctx, acct.ID)
		if err != nil {
			e.t.Fatalf("groww key login: %v", err)
		}
		return tok
	}
	q, ticket := e.callbackFor(acct, true)
	tok, err := e.gw.CompleteLogin(e.ctx, acct.Broker, q, ticket.Nonce.Reveal())
	if err != nil {
		e.t.Fatalf("complete login %s: %v", acct.Broker, err)
	}
	return tok
}

func (e *env) handle(acct contract.BrokerAccountRef, consumer string, scopes ...contract.Scope) contract.ScopedHandle {
	e.t.Helper()
	h, err := e.gw.GrantHandle(e.ctx, acct.ID, consumer, scopes, 0)
	if err != nil {
		e.t.Fatalf("grant handle: %v", err)
	}
	return h
}

// apiURL is the broker API URL a consumer would call.
func apiURL(b contract.Broker, path string) string {
	return testBaseURL + FixtureBrokerPath + "/" + string(b) + path
}

// call makes a consumer request through a handle. It returns the HTTP status
// (0 when the gateway refused the request) and the gateway's error code.
func (e *env) call(h contract.ScopedHandle, ar AccessRequest, method, rawURL string) (int, contract.Code) {
	e.t.Helper()
	req, err := http.NewRequestWithContext(e.ctx, method, rawURL, nil)
	if err != nil {
		e.t.Fatal(err)
	}
	// A consumer trying to smuggle its own credential must not succeed.
	req.Header.Set("Authorization", "Bearer synthetic-consumer-credential-000000")
	resp, err := e.gw.Client(h.ID, ar).Do(req)
	if err != nil {
		return 0, contract.CodeOf(err)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode, ""
}

func fixtureAR(consumer string) AccessRequest {
	return AccessRequest{Mode: contract.ModeFixture, Consumer: consumer}
}

func wantCode(t testing.TB, err error, code contract.Code) {
	t.Helper()
	if !contract.IsCode(err, code) {
		t.Fatalf("got error %v, want code %s", err, code)
	}
}

// auditCount counts audit events matching an action and error code.
func (e *env) auditCount(action string, code contract.Code) int {
	e.t.Helper()
	evs, err := e.gw.Audit(e.ctx, 0, 1000)
	if err != nil {
		e.t.Fatal(err)
	}
	n := 0
	for _, ev := range evs {
		if ev.Action == action && ev.ErrorCode == code {
			n++
		}
	}
	return n
}

// readTree returns every file under root, keyed by relative path.
func readTree(t testing.TB, root string) map[string][]byte {
	t.Helper()
	out := map[string][]byte{}
	err := filepath.WalkDir(root, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(root, p)
		out[rel] = b
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return out
}

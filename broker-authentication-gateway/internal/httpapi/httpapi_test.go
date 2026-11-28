package httpapi_test

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/httpapi"
)

const (
	base       = "http://127.0.0.1:8787"
	host       = "127.0.0.1:8787"
	adminToken = "synthetic-admin-token-0123456789abcdef-0123"
)

var start = time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)

type lockedBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

type server struct {
	t    *testing.T
	gw   *gateway.Gateway
	h    http.Handler
	logs *lockedBuffer
	now  *time.Time
}

func newServer(t *testing.T, admin string) *server {
	t.Helper()
	now := start
	logs := &lockedBuffer{}
	gw, err := gateway.Open(context.Background(), gateway.Config{
		Mode: contract.ModeFixture, DataDir: t.TempDir(), PublicBaseURL: base,
		Clock:  func() time.Time { return now },
		Logger: slog.New(slog.NewJSONHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug})),
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = gw.Close() })
	h, err := gw.Handler(gateway.HandlerOptions{AdminToken: gateway.NewSecret(admin)})
	if err != nil {
		t.Fatal(err)
	}
	return &server{t: t, gw: gw, h: h, logs: logs, now: &now}
}

type reqOpt func(*http.Request)

func withAdmin(r *http.Request)        { r.Header.Set("Authorization", "Bearer "+adminToken) }
func withCookie(c *http.Cookie) reqOpt { return func(r *http.Request) { r.AddCookie(c) } }
func withHost(h string) reqOpt         { return func(r *http.Request) { r.Host = h } }
func withHeader(k, v string) reqOpt    { return func(r *http.Request) { r.Header.Set(k, v) } }
func withForm(r *http.Request)         { r.Header.Set("Content-Type", "application/x-www-form-urlencoded") }
func jsonBody(v any) string            { b, _ := json.Marshal(v); return string(b) }
func decodeInto(t *testing.T, b []byte, v any) {
	t.Helper()
	if err := json.Unmarshal(b, v); err != nil {
		t.Fatalf("response is not JSON: %v\n%s", err, b)
	}
}

func (s *server) do(method, target, body string, opts ...reqOpt) *httptest.ResponseRecorder {
	s.t.Helper()
	var rd io.Reader
	if body != "" {
		rd = strings.NewReader(body)
	}
	req := httptest.NewRequest(method, base+target, rd)
	for _, o := range opts {
		o(req)
	}
	rec := httptest.NewRecorder()
	s.h.ServeHTTP(rec, req)
	return rec
}

func errCode(t *testing.T, rec *httptest.ResponseRecorder) contract.Code {
	t.Helper()
	var body struct {
		Error struct {
			Code    contract.Code `json:"code"`
			Message string        `json:"message"`
		} `json:"error"`
	}
	decodeInto(t, rec.Body.Bytes(), &body)
	return body.Error.Code
}

func (s *server) account(b contract.Broker) string {
	s.t.Helper()
	rec := s.do("POST", "/v1/accounts", jsonBody(map[string]string{"broker": string(b), "label": "main"}), withAdmin)
	if rec.Code != 200 {
		s.t.Fatalf("create account: %d %s", rec.Code, rec.Body)
	}
	var out struct {
		Account  contract.BrokerAccountRef `json:"account"`
		LoginURL string                    `json:"login_url"`
	}
	decodeInto(s.t, rec.Body.Bytes(), &out)
	if out.LoginURL != base+"/v1/login/start?account="+out.Account.ID {
		s.t.Fatalf("login_url = %q", out.LoginURL)
	}
	return out.Account.ID
}

var formRE = regexp.MustCompile(`<form method="post" action="([^"]+)">\s*<input type="hidden" name="req" value="([^"]+)">`)

// browserLogin walks the flow exactly as a browser would: the gateway's
// redirect, the broker's login page, the form post, and the redirect back.
// It returns the final callback response.
func (s *server) browserLogin(accountID string, approve bool) (*httptest.ResponseRecorder, *http.Cookie, string) {
	s.t.Helper()
	rec := s.do("GET", "/v1/login/start?account="+accountID, "")
	if rec.Code != http.StatusFound {
		s.t.Fatalf("login start: %d %s", rec.Code, rec.Body)
	}
	if rec.Body.Len() != 0 {
		s.t.Fatalf("the redirect has a body, which would repeat the state value: %q", rec.Body)
	}
	cookies := rec.Result().Cookies()
	if len(cookies) != 1 {
		s.t.Fatalf("cookies = %v", cookies)
	}
	loc, err := url.Parse(rec.Header().Get("Location"))
	if err != nil || loc.Host != host {
		s.t.Fatalf("Location = %q", rec.Header().Get("Location"))
	}
	pageRec := s.do("GET", loc.RequestURI(), "")
	if pageRec.Code != 200 {
		s.t.Fatalf("broker login page: %d %s", pageRec.Code, pageRec.Body)
	}
	m := formRE.FindStringSubmatch(pageRec.Body.String())
	if m == nil {
		s.t.Fatalf("no consent form on the broker page:\n%s", pageRec.Body)
	}
	decision := "deny"
	if approve {
		decision = "approve"
	}
	post := s.do("POST", m[1], url.Values{"req": {m[2]}, "decision": {decision}}.Encode(), withForm)
	if post.Code != http.StatusFound {
		s.t.Fatalf("consent form post to %s: %d %s", m[1], post.Code, post.Body)
	}
	back, err := url.Parse(post.Header().Get("Location"))
	if err != nil || back.Host != host || !strings.HasPrefix(back.Path, "/callback/") {
		s.t.Fatalf("broker redirected to %q", post.Header().Get("Location"))
	}
	return s.do("GET", back.RequestURI(), "", withCookie(cookies[0])), cookies[0], back.RequestURI()
}

func TestBrowserLoginFlow(t *testing.T) {
	for _, b := range []contract.Broker{contract.BrokerUpstox, contract.BrokerZerodha, contract.BrokerDhan} {
		t.Run(string(b), func(t *testing.T) {
			s := newServer(t, adminToken)
			id := s.account(b)
			rec, cookie, callbackURI := s.browserLogin(id, true)
			if rec.Code != 200 || !strings.Contains(rec.Body.String(), "Authorization complete") {
				t.Fatalf("callback: %d %s", rec.Code, rec.Body)
			}

			// The login cookie is locked down and scoped to this callback.
			if !cookie.HttpOnly || cookie.SameSite != http.SameSiteLaxMode || cookie.Path != "/callback/"+string(b) ||
				cookie.Name != httpapi.NonceCookie || len(cookie.Value) < 32 || cookie.Expires.IsZero() {
				t.Errorf("login cookie = %+v", cookie)
			}
			// And it is cleared by the callback.
			cleared := rec.Result().Cookies()
			if len(cleared) != 1 || cleared[0].Name != httpapi.NonceCookie || cleared[0].MaxAge >= 0 || cleared[0].Value != "" {
				t.Errorf("callback did not clear the cookie: %+v", cleared)
			}
			// The page is inert: no script, nothing external, and no secret.
			csp := rec.Header().Get("Content-Security-Policy")
			if !strings.Contains(csp, "default-src 'none'") || !strings.Contains(csp, "frame-ancestors 'none'") {
				t.Errorf("CSP = %q", csp)
			}
			for _, secret := range s.gw.KnownSecrets() {
				if strings.Contains(rec.Body.String(), secret) {
					t.Errorf("the completion page contains a credential")
				}
			}

			tok := s.do("GET", "/v1/accounts/"+id+"/token", "", withAdmin)
			var meta contract.TokenMetadata
			decodeInto(t, tok.Body.Bytes(), &meta)
			if tok.Code != 200 || meta.Status != contract.TokenActive || meta.Source != contract.SourceRedirectCallback || meta.ExpiresAt == nil {
				t.Fatalf("token metadata: %d %+v", tok.Code, meta)
			}

			// Replaying the same callback, cookie and all, is refused.
			replay := s.do("GET", callbackURI, "", withCookie(cookie))
			if replay.Code != http.StatusBadRequest || !strings.Contains(replay.Body.String(), "No access was granted") {
				t.Fatalf("replayed callback: %d %s", replay.Code, replay.Body)
			}
		})
	}
}

func TestCallbackRejections(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)

	t.Run("user denies", func(t *testing.T) {
		rec, _, _ := s.browserLogin(id, false)
		if rec.Code != http.StatusForbidden || !strings.Contains(rec.Body.String(), "CALLBACK_DENIED") {
			t.Fatalf("denied login: %d %s", rec.Code, rec.Body)
		}
	})
	t.Run("forged state", func(t *testing.T) {
		rec := s.do("GET", "/callback/upstox?code=synthetic-forged-code&state=synthetic-forged-state", "")
		if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), "INVALID_STATE") {
			t.Fatalf("forged state: %d %s", rec.Code, rec.Body)
		}
		if strings.Contains(rec.Body.String(), "synthetic-forged") {
			t.Fatal("the error page reflects attacker-supplied values")
		}
	})
	t.Run("no cookie", func(t *testing.T) {
		// A real state, delivered to a browser that never started the login.
		start := s.do("GET", "/v1/login/start?account="+id, "")
		loc, _ := url.Parse(start.Header().Get("Location"))
		rec := s.do("GET", "/callback/upstox?code=synthetic-code&state="+url.QueryEscape(loc.Query().Get("state")), "")
		if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), "NONCE_MISMATCH") {
			t.Fatalf("callback without the cookie: %d %s", rec.Code, rec.Body)
		}
	})
	t.Run("unknown broker", func(t *testing.T) {
		rec := s.do("GET", "/callback/robinhood?code=x&state=y", "")
		if rec.Code != http.StatusBadRequest {
			t.Fatalf("unknown broker: %d %s", rec.Code, rec.Body)
		}
	})
	t.Run("markup in the path is escaped", func(t *testing.T) {
		rec := s.do("GET", "/callback/%3Cscript%3Ealert(1)%3C%2Fscript%3E?code=x&state=y", "")
		if strings.Contains(rec.Body.String(), "<script>") {
			t.Fatalf("unescaped markup in the page: %s", rec.Body)
		}
	})
	t.Run("login start for an unknown account", func(t *testing.T) {
		rec := s.do("GET", "/v1/login/start?account=acct_doesnotexist", "")
		if rec.Code != http.StatusNotFound || rec.Header().Get("Location") != "" || len(rec.Result().Cookies()) != 0 {
			t.Fatalf("unknown account: %d", rec.Code)
		}
	})
	if tok := s.do("GET", "/v1/accounts/"+id+"/token", "", withAdmin); tok.Code != http.StatusNotFound && tok.Code != http.StatusUnauthorized {
		t.Fatalf("a token exists after only failed logins: %d %s", tok.Code, tok.Body)
	}
}

func TestHostAllowlist(t *testing.T) {
	s := newServer(t, adminToken)
	for _, h := range []string{"evil.example", "127.0.0.1:9999", "localhost:8787", "127.0.0.1", "127.0.0.1:8787.evil.example", ""} {
		rec := s.do("GET", "/healthz", "", withHost(h))
		if rec.Code != http.StatusForbidden || errCode(t, rec) != contract.CodeHostNotAllowed {
			t.Errorf("Host %q: %d %s", h, rec.Code, rec.Body)
		}
	}
	// Even with the admin token, a rebinding request is refused.
	rec := s.do("GET", "/v1/accounts", "", withAdmin, withHost("evil.example"))
	if rec.Code != http.StatusForbidden {
		t.Fatalf("admin request with a foreign Host: %d", rec.Code)
	}
	if rec := s.do("GET", "/healthz", ""); rec.Code != 200 {
		t.Fatalf("expected Host refused: %d", rec.Code)
	}
	// ExtraHosts adds exactly what it names.
	h, err := s.gw.Handler(gateway.HandlerOptions{ExtraHosts: []string{"localhost:8787", ""}})
	if err != nil {
		t.Fatal(err)
	}
	for hostHeader, want := range map[string]int{"localhost:8787": 200, host: 200, "localhost:9999": 403, "": 403} {
		req := httptest.NewRequest("GET", base+"/healthz", nil)
		req.Host = hostHeader
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != want {
			t.Errorf("Host %q with ExtraHosts: %d, want %d", hostHeader, rec.Code, want)
		}
	}
}

func TestAdminAuthentication(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)
	adminRoutes := []struct{ method, path, body string }{
		{"GET", "/v1/accounts", ""},
		{"POST", "/v1/accounts", `{"broker":"upstox","label":"other"}`},
		{"GET", "/v1/accounts/" + id + "/token", ""},
		{"POST", "/v1/accounts/" + id + "/key-login", ""},
		{"POST", "/v1/accounts/" + id + "/token-import", `{"token":"synthetic-imported-token-000000"}`},
		{"POST", "/v1/accounts/" + id + "/revoke", ""},
		{"GET", "/v1/accounts/" + id + "/capabilities", ""},
		{"POST", "/v1/accounts/" + id + "/capabilities/refresh", ""},
		{"POST", "/v1/accounts/" + id + "/static-ip-attestation", `{"configured":true}`},
		{"GET", "/v1/accounts/" + id + "/handles", ""},
		{"POST", "/v1/accounts/" + id + "/handles", `{"consumer":"reader","scopes":["profile.read"]}`},
		{"DELETE", "/v1/handles/hnd_x", ""},
		{"POST", "/v1/handles/hnd_x/check", `{}`},
		{"GET", "/v1/audit", ""},
		{"POST", "/v1/sweep", ""},
	}
	bad := map[string]reqOpt{
		"no header":      func(*http.Request) {},
		"wrong token":    withHeader("Authorization", "Bearer synthetic-wrong-admin-token-0000000000000"),
		"prefix of real": withHeader("Authorization", "Bearer "+adminToken[:len(adminToken)-1]),
		"real plus more": withHeader("Authorization", "Bearer "+adminToken+"x"),
		"basic scheme":   withHeader("Authorization", "Basic "+adminToken),
		"no scheme":      withHeader("Authorization", adminToken),
		"lower scheme":   withHeader("Authorization", "bearer "+adminToken),
		"empty bearer":   withHeader("Authorization", "Bearer "),
		"in a cookie":    withCookie(&http.Cookie{Name: "Authorization", Value: adminToken}),
		"in the query":   func(r *http.Request) { r.URL.RawQuery = "access_token=" + adminToken },
	}
	before, _ := s.gw.Audit(context.Background(), 0, 1000)
	for _, rt := range adminRoutes {
		for name, opt := range bad {
			rec := s.do(rt.method, rt.path, rt.body, opt)
			if rec.Code != http.StatusForbidden || errCode(t, rec) != contract.CodePermissionDenied {
				t.Errorf("%s %s with %s: %d %s", rt.method, rt.path, name, rec.Code, rec.Body)
			}
			if name != "no header" && name != "in a cookie" && name != "in the query" && rec.Header().Get("WWW-Authenticate") != "Bearer" {
				t.Errorf("%s %s with %s: no WWW-Authenticate header", rt.method, rt.path, name)
			}
		}
	}
	// None of that changed anything.
	after, _ := s.gw.Audit(context.Background(), 0, 1000)
	if len(after) != len(before) {
		t.Errorf("unauthenticated requests produced %d audit events; they must not reach the service", len(after)-len(before))
	}
	accts, _ := s.gw.Accounts(context.Background())
	if len(accts) != 1 {
		t.Errorf("an unauthenticated request created an account: %v", accts)
	}

	// With no admin token configured, the endpoints are off, whatever is sent.
	off := newServer(t, "")
	for _, rt := range adminRoutes {
		for _, opt := range []reqOpt{withAdmin, withHeader("Authorization", "Bearer "), func(*http.Request) {}} {
			rec := off.do(rt.method, rt.path, rt.body, opt)
			if rec.Code != http.StatusForbidden || errCode(t, rec) != contract.CodePermissionDenied {
				t.Errorf("admin disabled: %s %s: %d %s", rt.method, rt.path, rec.Code, rec.Body)
			}
		}
	}
	// A short admin token is refused at start-up rather than accepted weakly.
	if _, err := s.gw.Handler(gateway.HandlerOptions{AdminToken: gateway.NewSecret("synthetic-short")}); !contract.IsCode(err, contract.CodeConfigInvalid) {
		t.Fatalf("short admin token: %v", err)
	}
}

func TestPublicEndpoints(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)

	rec := s.do("GET", "/healthz", "")
	if rec.Code != 200 || strings.TrimSpace(rec.Body.String()) != "{\n  \"status\": \"ok\"\n}" {
		t.Fatalf("healthz: %d %q", rec.Code, rec.Body)
	}
	for k, want := range map[string]string{"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Frame-Options": "DENY"} {
		if got := rec.Header().Get(k); got != want {
			t.Errorf("%s = %q", k, got)
		}
	}

	rec = s.do("GET", "/v1/health", "")
	var hr contract.HealthReport
	decodeInto(t, rec.Body.Bytes(), &hr)
	if rec.Code != 200 || hr.SchemaVersion != contract.SchemaHealthReport || hr.Status != "ok" || hr.Mode != contract.ModeFixture || len(hr.Accounts) != 1 {
		t.Fatalf("health: %d %+v", rec.Code, hr)
	}
	if a := hr.Accounts[0]; a.AccountRefID != id || a.AuthState != "not_authorized" || a.ExpiresAt != nil || a.SecondsToExpiry != nil || a.CapabilityAgeSeconds != nil {
		t.Fatalf("account health = %+v; unknown values must be null", a)
	}

	rec = s.do("GET", "/metrics", "")
	if rec.Code != 200 || !strings.HasPrefix(rec.Header().Get("Content-Type"), "text/plain") || !strings.Contains(rec.Body.String(), "authgw_") {
		t.Fatalf("metrics: %d %s", rec.Code, rec.Body)
	}
	if strings.Contains(rec.Body.String(), id) {
		t.Error("metrics carry an account reference as a label; health and metrics are unauthenticated")
	}

	rec = s.do("GET", "/v1/brokers", "")
	var bs struct {
		Mode    contract.Mode `json:"mode"`
		Brokers []struct {
			Broker    contract.Broker `json:"broker"`
			CheckedOn string          `json:"docs_checked_on"`
			Available bool            `json:"available_in_this_gateway"`
			Sources   []string        `json:"sources"`
		} `json:"brokers"`
	}
	decodeInto(t, rec.Body.Bytes(), &bs)
	if rec.Code != 200 || len(bs.Brokers) != 4 || bs.Mode != contract.ModeFixture {
		t.Fatalf("brokers: %d %s", rec.Code, rec.Body)
	}
	for _, b := range bs.Brokers {
		if !b.Available || b.CheckedOn == "" || len(b.Sources) == 0 {
			t.Errorf("broker entry = %+v", b)
		}
	}

	// Correlation IDs: a well-formed one is echoed, anything else is replaced
	// or dropped, never reflected.
	rec = s.do("GET", "/healthz", "", withHeader("X-Correlation-ID", "client-cid-12345678"))
	if rec.Header().Get("X-Correlation-ID") != "client-cid-12345678" {
		t.Errorf("correlation ID not echoed: %q", rec.Header().Get("X-Correlation-ID"))
	}
	// Without one, the gateway makes one up, and the audit event of the
	// request carries the same ID as the response.
	rec = s.do("POST", "/v1/accounts", `{"broker":"zerodha","label":"cid"}`, withAdmin)
	cid := rec.Header().Get("X-Correlation-ID")
	if !strings.HasPrefix(cid, "cid_") {
		t.Errorf("no correlation ID was generated: %q", cid)
	}
	evs, err := s.gw.Audit(context.Background(), 0, 1000)
	if err != nil {
		t.Fatal(err)
	}
	if last := evs[len(evs)-1]; last.Action != "account.register" || last.CorrelationID != cid {
		t.Errorf("audit event %s has correlation ID %q, response has %q", last.Action, last.CorrelationID, cid)
	}
	rec = s.do("GET", "/healthz", "", withHeader("X-Correlation-ID", "bad id\twith <markup>"))
	if strings.Contains(rec.Header().Get("X-Correlation-ID"), "markup") {
		t.Errorf("malformed correlation ID reflected: %q", rec.Header().Get("X-Correlation-ID"))
	}

	for _, c := range []struct {
		method, path string
		want         int
	}{{"POST", "/healthz", 405}, {"GET", "/v1/nope", 404}, {"DELETE", "/v1/accounts", 405}, {"GET", "/", 404}, {"POST", "/callback/upstox", 405}} {
		if rec := s.do(c.method, c.path, "", withAdmin); rec.Code != c.want {
			t.Errorf("%s %s = %d, want %d", c.method, c.path, rec.Code, c.want)
		}
	}
}

func TestAdminWorkflow(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)
	if rec, _, _ := s.browserLogin(id, true); rec.Code != 200 {
		t.Fatalf("login: %d", rec.Code)
	}

	rec := s.do("GET", "/v1/accounts", "", withAdmin)
	var accts struct {
		Accounts []contract.BrokerAccountRef `json:"accounts"`
	}
	decodeInto(t, rec.Body.Bytes(), &accts)
	if rec.Code != 200 || len(accts.Accounts) != 1 || accts.Accounts[0].ID != id {
		t.Fatalf("accounts: %d %s", rec.Code, rec.Body)
	}

	rec = s.do("POST", "/v1/accounts/"+id+"/handles", jsonBody(map[string]any{"consumer": "reader", "scopes": []string{"profile.read", "portfolio.read"}, "ttl_seconds": 3600}), withAdmin)
	var h contract.ScopedHandle
	decodeInto(t, rec.Body.Bytes(), &h)
	if rec.Code != 200 || h.Status != contract.HandleActive || h.ExpiresAt == nil || !h.ExpiresAt.Equal(start.Add(time.Hour)) || len(h.Scopes) != 2 {
		t.Fatalf("grant handle: %d %s", rec.Code, rec.Body)
	}
	rec = s.do("GET", "/v1/accounts/"+id+"/handles", "", withAdmin)
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), h.ID) {
		t.Fatalf("list handles: %d %s", rec.Code, rec.Body)
	}

	check := func(consumer, method, path string) (bool, contract.Code) {
		t.Helper()
		rec := s.do("POST", "/v1/handles/"+h.ID+"/check", jsonBody(map[string]string{
			"mode": "fixture", "consumer": consumer, "method": method, "url": base + gateway.FixtureBrokerPath + "/upstox" + path}), withAdmin)
		var d gateway.Decision
		decodeInto(t, rec.Body.Bytes(), &d)
		if rec.Code != 200 {
			t.Fatalf("check: %d %s", rec.Code, rec.Body)
		}
		return d.Allowed, d.Code
	}
	if ok, code := check("reader", "get", "/v2/user/profile"); !ok {
		t.Fatalf("permitted read denied: %s", code)
	}
	for _, c := range []struct {
		consumer, method, path string
		want                   contract.Code
	}{
		{"reader", "GET", "/v2/order/retrieve-all", contract.CodeScopeDenied},
		{"reader", "POST", "/v2/order/place", contract.CodeScopeDenied},
		{"someone-else", "GET", "/v2/user/profile", contract.CodePermissionDenied},
		{"reader", "DELETE", "/v2/logout", contract.CodeWriteBlocked},
	} {
		if ok, code := check(c.consumer, c.method, c.path); ok || code != c.want {
			t.Errorf("check %s %s %s = %v %s, want denial %s", c.consumer, c.method, c.path, ok, code, c.want)
		}
	}

	rec = s.do("GET", "/v1/accounts/"+id+"/capabilities", "", withAdmin)
	if rec.Code != http.StatusConflict || errCode(t, rec) != contract.CodeStaleInput {
		t.Fatalf("capabilities before any probe: %d %s", rec.Code, rec.Body)
	}
	rec = s.do("POST", "/v1/accounts/"+id+"/capabilities/refresh", "", withAdmin)
	var snap contract.CapabilitySnapshot
	decodeInto(t, rec.Body.Bytes(), &snap)
	if rec.Code != 200 || snap.SchemaVersion != contract.SchemaCapabilitySnapshot || len(snap.Capabilities) == 0 || snap.AccountRefID != id {
		t.Fatalf("capability refresh: %d %s", rec.Code, rec.Body)
	}
	if rec = s.do("GET", "/v1/accounts/"+id+"/capabilities", "", withAdmin); rec.Code != 200 {
		t.Fatalf("capabilities after a probe: %d %s", rec.Code, rec.Body)
	}

	rec = s.do("POST", "/v1/accounts/"+id+"/static-ip-attestation", jsonBody(map[string]any{"configured": true, "ip": "203.0.113.10", "reference": "developer console, checked today"}), withAdmin)
	if rec.Code != 200 || strings.Contains(rec.Body.String(), "203.0.113.10") || !strings.Contains(rec.Body.String(), "203.0.x.x") {
		t.Fatalf("static-IP attestation: %d %s", rec.Code, rec.Body)
	}

	rec = s.do("POST", "/v1/sweep", "", withAdmin)
	if rec.Code != 200 {
		t.Fatalf("sweep: %d %s", rec.Code, rec.Body)
	}

	rec = s.do("POST", "/v1/accounts/"+id+"/revoke", jsonBody(map[string]string{"reason": "test"}), withAdmin)
	var rr gateway.RevokeResult
	decodeInto(t, rec.Body.Bytes(), &rr)
	if rec.Code != 200 || rr.HandlesRevoked != 1 || !rr.SecretPurged || rr.BrokerRevocation != "confirmed" {
		t.Fatalf("revoke: %d %s", rec.Code, rec.Body)
	}
	if ok, code := check("reader", "GET", "/v2/user/profile"); ok || code != contract.CodeAuthRevoked {
		t.Fatalf("check after revocation = %v %s", ok, code)
	}
	if rec = s.do("DELETE", "/v1/handles/"+h.ID, "", withAdmin); rec.Code != 200 && rec.Code != http.StatusConflict {
		t.Fatalf("revoking an already revoked handle: %d %s", rec.Code, rec.Body)
	}
	if rec = s.do("DELETE", "/v1/handles/hnd_missing", "", withAdmin); rec.Code != http.StatusNotFound {
		t.Fatalf("revoking a missing handle: %d %s", rec.Code, rec.Body)
	}

	rec = s.do("GET", "/v1/audit?after=0&limit=500", "", withAdmin)
	var audit struct {
		Events []contract.AuditEvent `json:"events"`
	}
	decodeInto(t, rec.Body.Bytes(), &audit)
	actions := map[string]int{}
	for _, e := range audit.Events {
		actions[e.Action]++
		if e.CorrelationID == "" || e.Mode != contract.ModeFixture {
			t.Errorf("audit event %d has no correlation ID or mode: %+v", e.Seq, e)
		}
	}
	for _, want := range []string{"account.register", "login.start", "token.install", "access.deny", "handle.grant", "capability.refresh", "account.revoke"} {
		if actions[want] == 0 {
			t.Errorf("audit trail has no %q event (have %v)", want, actions)
		}
	}
	// Nothing the API returned or logged carries a credential.
	out := rec.Body.String() + s.logs.String()
	secrets := s.gw.KnownSecrets()
	if len(secrets) < 3 {
		t.Fatalf("only %d known secrets; the check would be weak", len(secrets))
	}
	for _, secret := range secrets {
		if strings.Contains(out, secret) {
			t.Errorf("audit output or logs contain a credential")
		}
	}
	if strings.Contains(s.logs.String(), "state=") || strings.Contains(s.logs.String(), "code=") {
		t.Error("access logs include a query string")
	}
}

func TestTokenImportAndKeyLoginOverHTTP(t *testing.T) {
	s := newServer(t, adminToken)
	groww := s.account(contract.BrokerGroww)
	rec := s.do("POST", "/v1/accounts/"+groww+"/key-login", "", withAdmin)
	var meta contract.TokenMetadata
	decodeInto(t, rec.Body.Bytes(), &meta)
	if rec.Code != 200 || meta.Source != contract.SourceKeyApproval || meta.Status != contract.TokenActive {
		t.Fatalf("key login: %d %s", rec.Code, rec.Body)
	}
	// Groww has no redirect flow.
	if rec = s.do("GET", "/v1/login/start?account="+groww, ""); rec.Code != http.StatusUnprocessableEntity || !strings.Contains(rec.Body.String(), "UNSUPPORTED_CAPABILITY") {
		t.Fatalf("groww redirect login: %d %s", rec.Code, rec.Body)
	}

	dhan := s.account(contract.BrokerDhan)
	imported := s.gw.Fixture().IssueToken(contract.BrokerDhan, start.Add(6*time.Hour))
	rec = s.do("POST", "/v1/accounts/"+dhan+"/token-import", jsonBody(map[string]any{"token": imported, "expires_at": start.Add(6 * time.Hour)}), withAdmin)
	decodeInto(t, rec.Body.Bytes(), &meta)
	if rec.Code != 200 || meta.Source != contract.SourceManualImport || meta.ExpiresAt == nil || meta.ExpiresAt.After(start.Add(6*time.Hour)) {
		t.Fatalf("token import: %d %s", rec.Code, rec.Body)
	}
	if strings.Contains(rec.Body.String(), imported) || strings.Contains(s.logs.String(), imported) {
		t.Fatal("the imported token came back in the response or the logs")
	}
	// Kite tokens only come from the login flow.
	zerodha := s.account(contract.BrokerZerodha)
	rec = s.do("POST", "/v1/accounts/"+zerodha+"/token-import", jsonBody(map[string]any{"token": "synthetic-imported-token-000000"}), withAdmin)
	if rec.Code != http.StatusUnprocessableEntity || errCode(t, rec) != contract.CodeUnsupportedCapability {
		t.Fatalf("zerodha import: %d %s", rec.Code, rec.Body)
	}
}

func TestRequestValidation(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)
	cases := []struct {
		name, method, path, body string
		status                   int
		code                     contract.Code
	}{
		{"malformed JSON", "POST", "/v1/accounts", `{"broker":`, 400, contract.CodeInvalidInput},
		{"unknown field", "POST", "/v1/accounts", `{"broker":"upstox","label":"x","client_id":"FXU0001"}`, 400, contract.CodeInvalidInput},
		{"trailing data", "POST", "/v1/accounts", `{"broker":"upstox","label":"x"} {}`, 400, contract.CodeInvalidInput},
		{"empty body", "POST", "/v1/accounts", ``, 400, contract.CodeInvalidInput},
		{"unknown broker", "POST", "/v1/accounts", `{"broker":"robinhood","label":"x"}`, 400, contract.CodeUnknownBroker},
		{"bad label", "POST", "/v1/accounts", `{"broker":"upstox","label":"My Account!"}`, 400, contract.CodeInvalidInput},
		{"unknown scope", "POST", "/v1/accounts/" + id + "/handles", `{"consumer":"reader","scopes":["funds.withdraw"]}`, 400, contract.CodeInvalidInput},
		{"no scopes", "POST", "/v1/accounts/" + id + "/handles", `{"consumer":"reader","scopes":[]}`, 400, contract.CodeInvalidInput},
		{"unknown account", "GET", "/v1/accounts/acct_missing/token", ``, 404, contract.CodeNotFound},
		{"unknown account handles", "GET", "/v1/accounts/acct_missing/handles", ``, 404, contract.CodeNotFound},
		{"empty token import", "POST", "/v1/accounts/" + id + "/token-import", `{"token":""}`, 400, contract.CodeInvalidInput},
		{"oversized body", "POST", "/v1/accounts", `{"broker":"upstox","label":"` + strings.Repeat("a", 70<<10) + `"}`, 400, contract.CodeInvalidInput},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			rec := s.do(c.method, c.path, c.body, withAdmin)
			if rec.Code != c.status || errCode(t, rec) != c.code {
				t.Fatalf("%d %s, want %d %s", rec.Code, rec.Body, c.status, c.code)
			}
			if !strings.HasPrefix(rec.Header().Get("Content-Type"), "application/json") {
				t.Errorf("Content-Type = %q", rec.Header().Get("Content-Type"))
			}
		})
	}
}

// A handle may be granted before the user has authorized, so an adapter can be
// wired up in advance, but it authorizes nothing until they do.
func TestHandleGrantedBeforeLoginAuthorizesNothing(t *testing.T) {
	s := newServer(t, adminToken)
	id := s.account(contract.BrokerUpstox)
	rec := s.do("POST", "/v1/accounts/"+id+"/handles", `{"consumer":"reader","scopes":["profile.read"]}`, withAdmin)
	var h contract.ScopedHandle
	decodeInto(t, rec.Body.Bytes(), &h)
	if rec.Code != 200 {
		t.Fatalf("grant: %d %s", rec.Code, rec.Body)
	}
	check := func() gateway.Decision {
		rec := s.do("POST", "/v1/handles/"+h.ID+"/check", jsonBody(map[string]string{
			"mode": "fixture", "consumer": "reader", "method": "GET", "url": base + gateway.FixtureBrokerPath + "/upstox/v2/user/profile"}), withAdmin)
		var d gateway.Decision
		decodeInto(t, rec.Body.Bytes(), &d)
		return d
	}
	if d := check(); d.Allowed || d.Code != contract.CodeAuthRequired {
		t.Fatalf("decision before login = %+v, want AUTH_REQUIRED", d)
	}
	if hits := s.gw.Fixture().TotalHits(contract.BrokerUpstox); hits != 0 {
		t.Fatalf("the broker was contacted %d times before any login", hits)
	}
	if rec, _, _ := s.browserLogin(id, true); rec.Code != 200 {
		t.Fatalf("login: %d", rec.Code)
	}
	if d := check(); !d.Allowed {
		t.Fatalf("decision after login = %+v", d)
	}
}

func TestStatusFor(t *testing.T) {
	want := map[contract.Code]int{
		contract.CodeInvalidInput: 400, contract.CodeInvalidState: 400, contract.CodeNonceMismatch: 400, contract.CodeSessionReplayed: 400,
		contract.CodeAuthRequired: 401, contract.CodeAuthExpired: 401, contract.CodeAuthRevoked: 401, contract.CodeExpiryUnknown: 401,
		contract.CodeScopeDenied: 403, contract.CodeWriteBlocked: 403, contract.CodeModeMismatch: 403, contract.CodeHostNotAllowed: 403,
		contract.CodePermissionDenied: 403, contract.CodeNotFound: 404, contract.CodeConflict: 409, contract.CodeStaleInput: 409,
		contract.CodeUnsupportedCapability: 422, contract.CodeModeUnsupported: 422, contract.CodeTooManySessions: 429,
		contract.CodeTokenExchangeFailed: 502, contract.CodeSourceUnavailable: 503,
		contract.CodeInternal: 500, contract.CodeVault: 500, contract.CodeConfigInvalid: 500, "SOMETHING_NEW": 500,
	}
	for code, status := range want {
		if got := httpapi.StatusFor(code); got != status {
			t.Errorf("StatusFor(%s) = %d, want %d", code, got, status)
		}
	}
}

func TestNewValidatesOptions(t *testing.T) {
	if _, err := httpapi.New(httpapi.Options{PublicBaseURL: base}); !contract.IsCode(err, contract.CodeConfigInvalid) {
		t.Fatalf("no service: %v", err)
	}
	s := newServer(t, adminToken)
	if _, err := httpapi.New(httpapi.Options{Service: s.gw.Service, PublicBaseURL: "not a url"}); !contract.IsCode(err, contract.CodeConfigInvalid) {
		t.Fatalf("bad base URL: %v", err)
	}
}

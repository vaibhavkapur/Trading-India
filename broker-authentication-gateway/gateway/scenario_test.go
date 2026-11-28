package gateway

// The five scenarios plan.md requires. Each test name starts with
// TestScenario_ so that `make report` can find and record its result.
//
// Every scenario runs offline against the synthetic fixture broker (or, for
// the sandbox/live separation scenario, an in-memory stand-in for the real
// host names). None of this has been run against a live broker.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/fixturebroker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

const (
	hitUpstoxToken   = "upstox POST /v2/login/authorization/token"
	hitUpstoxProfile = "upstox GET /v2/user/profile"
)

// Scenario 1: Invalid OAuth state rejected.
func TestScenario_InvalidOAuthStateRejected(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	upstox := e.account(contract.BrokerUpstox, "main")
	zerodha := e.account(contract.BrokerZerodha, "main")
	dhan := e.account(contract.BrokerDhan, "main")

	noToken := func(t *testing.T, acct contract.BrokerAccountRef) {
		t.Helper()
		if _, err := e.gw.Token(e.ctx, acct.ID); !contract.IsCode(err, contract.CodeNotFound) {
			t.Fatalf("a token exists after a rejected callback (err=%v)", err)
		}
	}

	t.Run("forged state is rejected before any token exchange", func(t *testing.T) {
		q, ticket := e.callbackFor(upstox, true)
		forged := url.Values{"code": q["code"], "state": {"forged-state-value-forged-state-value-0000"}}
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, forged, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeInvalidState)
		if n := fx.Hits(hitUpstoxToken); n != 0 {
			t.Fatalf("token endpoint was called %d times for a forged state", n)
		}
		noToken(t, upstox)
	})

	t.Run("missing state is rejected", func(t *testing.T) {
		q, ticket := e.callbackFor(upstox, true)
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, url.Values{"code": q["code"]}, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeInvalidState)
		noToken(t, upstox)
	})

	t.Run("state from another broker's login is rejected", func(t *testing.T) {
		q, ticket := e.callbackFor(upstox, true)
		// Present the Upstox state at the Zerodha callback.
		cross := url.Values{"request_token": q["code"], "status": {"success"}, "state": q["state"]}
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerZerodha, cross, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeInvalidState)
		noToken(t, zerodha)
	})

	t.Run("valid state without the browser nonce is rejected and does not burn the login", func(t *testing.T) {
		q, ticket := e.callbackFor(upstox, true)
		for _, nonce := range []string{"", "some-other-browser-nonce-value-000000000000"} {
			_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, q, nonce)
			wantCode(t, err, contract.CodeNonceMismatch)
		}
		if n := fx.Hits(hitUpstoxToken); n != 0 {
			t.Fatalf("token endpoint was called %d times without a valid nonce", n)
		}
		noToken(t, upstox)
		// The genuine browser can still finish.
		tok, err := e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, q, ticket.Nonce.Reveal())
		if err != nil || tok.Status != contract.TokenActive {
			t.Fatalf("genuine callback failed after an attacker's attempt: %v", err)
		}

		// Replaying the same, now used, callback fails and exchanges nothing.
		before := fx.Hits(hitUpstoxToken)
		_, err = e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, q, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeSessionReplayed)
		if fx.Hits(hitUpstoxToken) != before {
			t.Fatal("a replayed callback reached the token endpoint")
		}
	})

	t.Run("expired login attempt is rejected", func(t *testing.T) {
		q, ticket := e.callbackFor(zerodha, true)
		e.clock.Advance(11 * time.Minute)
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerZerodha, q, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeSessionExpired)
		noToken(t, zerodha)
	})

	t.Run("zerodha state carried in redirect_params is enforced", func(t *testing.T) {
		q, ticket := e.callbackFor(zerodha, true)
		tampered := url.Values{}
		for k, v := range q {
			tampered[k] = v
		}
		tampered.Set("state", q.Get("state")+"x")
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerZerodha, tampered, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeInvalidState)
		noToken(t, zerodha)
		if _, err := e.gw.CompleteLogin(e.ctx, contract.BrokerZerodha, q, ticket.Nonce.Reveal()); err != nil {
			t.Fatalf("genuine zerodha callback failed: %v", err)
		}
	})

	t.Run("dhan callback is bound by the nonce cookie alone", func(t *testing.T) {
		q, ticket := e.callbackFor(dhan, true)
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerDhan, q, "")
		wantCode(t, err, contract.CodeInvalidState)
		_, err = e.gw.CompleteLogin(e.ctx, contract.BrokerDhan, q, "nonce-from-a-different-browser-0000000000000")
		wantCode(t, err, contract.CodeInvalidState)
		noToken(t, dhan)
		if _, err := e.gw.CompleteLogin(e.ctx, contract.BrokerDhan, q, ticket.Nonce.Reveal()); err != nil {
			t.Fatalf("genuine dhan callback failed: %v", err)
		}
	})

	t.Run("denied consent grants nothing", func(t *testing.T) {
		other := e.account(contract.BrokerUpstox, "second")
		q, ticket := e.callbackFor(other, false)
		_, err := e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, q, ticket.Nonce.Reveal())
		wantCode(t, err, contract.CodeCallbackDenied)
		noToken(t, other)
	})

	t.Run("http callback with a forged state returns 400 and no token", func(t *testing.T) {
		h, err := e.gw.Handler(HandlerOptions{})
		if err != nil {
			t.Fatal(err)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, testBaseURL+"/callback/upstox?code=fxcode-attacker&state=forged-state-value-forged-state-value-1111", nil))
		if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), string(contract.CodeInvalidState)) {
			t.Fatalf("got HTTP %d %q", rec.Code, rec.Body.String())
		}
	})

	t.Run("rejections are audited without the state value", func(t *testing.T) {
		if n := e.auditCount("login.callback", contract.CodeInvalidState); n < 4 {
			t.Fatalf("expected the INVALID_STATE rejections in the audit trail, found %d", n)
		}
		evs, _ := e.gw.Audit(e.ctx, 0, 1000)
		raw, _ := json.Marshal(evs)
		for _, needle := range []string{"forged-state-value", "fxcode-"} {
			if bytes.Contains(raw, []byte(needle)) || strings.Contains(e.logs.String(), needle) {
				t.Fatalf("%q leaked into the audit trail or logs", needle)
			}
		}
	})
}

// vaultRecords reports how many sealed records the mode's vault file holds.
func vaultRecords(t testing.TB, dir string, mode contract.Mode) int {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(dir, "vault-"+string(mode)+".json"))
	if err != nil {
		t.Fatal(err)
	}
	var f struct {
		Records map[string]json.RawMessage `json:"records"`
	}
	if err := json.Unmarshal(raw, &f); err != nil {
		t.Fatal(err)
	}
	return len(f.Records)
}

// Scenario 2: Expired token blocks calls.
func TestScenario_ExpiredTokenBlocksCalls(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	acct := e.account(contract.BrokerUpstox, "main")
	tok := e.login(acct)
	h := e.handle(acct, "portfolio-reader", contract.ScopeProfileRead, contract.ScopePortfolioRead)
	ar := fixtureAR("portfolio-reader")
	profile := apiURL(contract.BrokerUpstox, "/v2/user/profile")

	// Upstox tokens end at 03:30 IST the next day whenever they were issued.
	wantExp := time.Date(2026, 11, 30, 22, 0, 0, 0, time.UTC)
	if tok.ExpiresAt == nil || !tok.ExpiresAt.Equal(wantExp) || tok.ExpiryBasis != contract.ExpiryFromDocumentedPolicy {
		t.Fatalf("expiry = %v (%s), want %v from documented policy", tok.ExpiresAt, tok.ExpiryBasis, wantExp)
	}

	if status, code := e.call(h, ar, http.MethodGet, profile); status != http.StatusOK {
		t.Fatalf("call with a valid token: status %d code %s", status, code)
	}
	if _, err := e.gw.Capabilities(e.ctx, acct.ID, true); err != nil {
		t.Fatalf("capability refresh: %v", err)
	}
	hitsBefore := fx.TotalHits(contract.BrokerUpstox)

	t.Run("call is refused once the token expires and never reaches the broker", func(t *testing.T) {
		e.clock.Set(wantExp.Add(-30 * time.Second)) // inside the safety margin
		status, code := e.call(h, ar, http.MethodGet, profile)
		if status != 0 || code != contract.CodeAuthExpired {
			t.Fatalf("status %d code %s, want a gateway refusal with AUTH_EXPIRED", status, code)
		}
		if d := e.gw.Check(e.ctx, h.ID, ar, http.MethodGet, profile); d.Allowed || d.Code != contract.CodeAuthExpired {
			t.Fatalf("dry-run decision = %+v", d)
		}
		if got := fx.TotalHits(contract.BrokerUpstox); got != hitsBefore {
			t.Fatalf("the broker received %d request(s) after expiry", got-hitsBefore)
		}
	})

	t.Run("expired token is marked and its secret is purged", func(t *testing.T) {
		cur, err := e.gw.Token(e.ctx, acct.ID)
		if err != nil || cur.Status != contract.TokenExpired {
			t.Fatalf("token status = %s (%v), want expired", cur.Status, err)
		}
		if n := vaultRecords(t, e.gw.Dir(), contract.ModeFixture); n != 0 {
			t.Fatalf("vault still holds %d secret(s) after expiry", n)
		}
		rep := e.gw.Health(e.ctx)
		if len(rep.Accounts) != 1 || rep.Accounts[0].AuthState != "reauthorization_required" {
			t.Fatalf("health = %+v", rep.Accounts)
		}
	})

	t.Run("capabilities from the expired authorization are stale, not reused", func(t *testing.T) {
		_, err := e.gw.Capabilities(e.ctx, acct.ID, false)
		wantCode(t, err, contract.CodeStaleInput)
		_, err = e.gw.Capabilities(e.ctx, acct.ID, true)
		wantCode(t, err, contract.CodeAuthExpired)
		wantCode(t, e.gw.RequireCapability(e.ctx, acct.ID, "exchange.NSE"), contract.CodeStaleInput)
	})

	t.Run("reauthorization by the user restores the same handle", func(t *testing.T) {
		e.clock.Set(wantExp.Add(6 * time.Hour)) // 09:30 IST next day
		renewed := e.login(acct)
		if renewed.Generation != tok.Generation+1 || renewed.ID == tok.ID {
			t.Fatalf("generation %d id %s, want a new token", renewed.Generation, renewed.ID)
		}
		if status, code := e.call(h, ar, http.MethodGet, profile); status != http.StatusOK {
			t.Fatalf("after reauthorization: status %d code %s", status, code)
		}
	})

	t.Run("token ended early at the broker is treated as expired", func(t *testing.T) {
		fx.RevokeAll(contract.BrokerUpstox) // e.g. the user logged out everywhere
		before := fx.Hits(hitUpstoxProfile)
		if status, _ := e.call(h, ar, http.MethodGet, profile); status != http.StatusUnauthorized {
			t.Fatalf("status %d, want the broker's 401 passed through", status)
		}
		status, code := e.call(h, ar, http.MethodGet, profile)
		if status != 0 || code != contract.CodeAuthExpired {
			t.Fatalf("status %d code %s, want AUTH_EXPIRED", status, code)
		}
		if got := fx.Hits(hitUpstoxProfile) - before; got != 1 {
			t.Fatalf("broker saw %d profile calls, want exactly the one that was rejected", got)
		}
		cur, _ := e.gw.Token(e.ctx, acct.ID)
		if cur.Status != contract.TokenExpired || cur.StatusReason != "broker_rejected_401" {
			t.Fatalf("token = %s (%s)", cur.Status, cur.StatusReason)
		}
	})

	t.Run("sweep expires an idle token and purges its secret", func(t *testing.T) {
		z := e.account(contract.BrokerZerodha, "main")
		zt := e.login(z)
		if n := vaultRecords(t, e.gw.Dir(), contract.ModeFixture); n != 1 {
			t.Fatalf("vault holds %d secrets, want 1", n)
		}
		e.clock.Set(zt.ExpiresAt.Add(time.Minute))
		res, err := e.gw.Sweep(e.ctx)
		if err != nil || res.TokensExpired != 1 {
			t.Fatalf("sweep = %+v, %v", res, err)
		}
		if n := vaultRecords(t, e.gw.Dir(), contract.ModeFixture); n != 0 {
			t.Fatalf("vault holds %d secrets after the sweep", n)
		}
	})

	t.Run("a handle's own expiry is enforced", func(t *testing.T) {
		d := e.account(contract.BrokerDhan, "main")
		e.login(d)
		short, err := e.gw.GrantHandle(e.ctx, d.ID, "short-lived", []contract.Scope{contract.ScopeProfileRead}, time.Hour)
		if err != nil {
			t.Fatal(err)
		}
		u := apiURL(contract.BrokerDhan, "/v2/profile")
		if status, code := e.call(short, fixtureAR("short-lived"), http.MethodGet, u); status != http.StatusOK {
			t.Fatalf("status %d code %s", status, code)
		}
		e.clock.Advance(2 * time.Hour)
		if status, code := e.call(short, fixtureAR("short-lived"), http.MethodGet, u); status != 0 || code != contract.CodeAuthExpired {
			t.Fatalf("status %d code %s, want AUTH_EXPIRED", status, code)
		}
	})
}

// Scenario 3: Tokens never appear in logs or Git.
//
// The run below exercises every flow, including failures, with debug logging
// on, then searches everything the gateway wrote or returned for every secret
// that existed during the run. The repository half of the scenario (nothing
// secret is committed) is covered by cmd/secretscan and its test.
func TestScenario_TokensNeverAppearInLogsOrStorage(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	const adminToken = "synthetic-admin-token-0123456789abcdef-0123"
	handler, err := e.gw.Handler(HandlerOptions{AdminToken: NewSecret(adminToken)})
	if err != nil {
		t.Fatal(err)
	}

	secrets := map[string]string{"admin token": adminToken}
	var outputs []string // everything returned to a caller
	do := func(method, target, body string, hdr map[string]string) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(method, testBaseURL+target, strings.NewReader(body))
		for k, v := range hdr {
			req.Header.Set(k, v)
		}
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, req)
		outputs = append(outputs, rec.Body.String())
		return rec
	}
	admin := map[string]string{"Authorization": "Bearer " + adminToken, "Content-Type": "application/json"}

	// Redirect logins over HTTP, exactly as a browser would drive them.
	accounts := map[contract.Broker]contract.BrokerAccountRef{}
	for _, b := range contract.Brokers() {
		rec := do(http.MethodPost, "/v1/accounts", fmt.Sprintf(`{"broker":%q,"label":"main"}`, b), admin)
		if rec.Code != http.StatusOK {
			t.Fatalf("create %s account: HTTP %d %s", b, rec.Code, rec.Body)
		}
		accounts[b] = e.account(b, "main")
	}
	for _, b := range []contract.Broker{contract.BrokerUpstox, contract.BrokerZerodha, contract.BrokerDhan} {
		start := do(http.MethodGet, "/v1/login/start?account="+accounts[b].ID, "", nil)
		if start.Code != http.StatusFound {
			t.Fatalf("%s login start: HTTP %d %s", b, start.Code, start.Body)
		}
		cookies := start.Result().Cookies()
		if len(cookies) != 1 || !cookies[0].HttpOnly || cookies[0].SameSite != http.SameSiteLaxMode {
			t.Fatalf("%s nonce cookie = %+v", b, cookies)
		}
		secrets[string(b)+" nonce"] = cookies[0].Value
		redirect, err := e.gw.FixtureConsent(start.Header().Get("Location"), true)
		if err != nil {
			t.Fatal(err)
		}
		u, _ := url.Parse(redirect)
		if s := u.Query().Get("state"); s != "" {
			secrets[string(b)+" state"] = s
		}
		// A wrong-cookie attempt first, so that failure paths are logged too.
		do(http.MethodGet, u.RequestURI(), "", map[string]string{"Cookie": "authgw_login_nonce=wrong-nonce-wrong-nonce-wrong-nonce-0000000"})
		cb := do(http.MethodGet, u.RequestURI(), "", map[string]string{"Cookie": cookies[0].Name + "=" + cookies[0].Value})
		if cb.Code != http.StatusOK {
			t.Fatalf("%s callback: HTTP %d %s", b, cb.Code, cb.Body)
		}
		do(http.MethodGet, u.RequestURI(), "", map[string]string{"Cookie": cookies[0].Name + "=" + cookies[0].Value}) // replay
	}
	if rec := do(http.MethodPost, "/v1/accounts/"+accounts[contract.BrokerGroww].ID+"/key-login", "", admin); rec.Code != http.StatusOK {
		t.Fatalf("groww key login: HTTP %d %s", rec.Code, rec.Body)
	}

	// A manual import, a failed exchange, consumer calls, denials, a broker
	// 401, capability probes, revocation with and without broker support.
	imported := fx.IssueToken(contract.BrokerDhan, e.clock.Now().Add(12*time.Hour))
	second := e.account(contract.BrokerDhan, "imported")
	if rec := do(http.MethodPost, "/v1/accounts/"+second.ID+"/token-import", fmt.Sprintf(`{"token":%q}`, imported), admin); rec.Code != http.StatusOK {
		t.Fatalf("token import: HTTP %d %s", rec.Code, rec.Body)
	}
	failing := e.account(contract.BrokerUpstox, "failing")
	fx.Fail(hitUpstoxToken, http.StatusInternalServerError, 1)
	q, ticket := e.callbackFor(failing, true)
	_, err = e.gw.CompleteLogin(e.ctx, contract.BrokerUpstox, q, ticket.Nonce.Reveal())
	wantCode(t, err, contract.CodeTokenExchangeFailed)
	outputs = append(outputs, err.Error(), fmt.Sprintf("%v|%+v|%#v", ticket, ticket, ticket))
	secrets["failing nonce"], secrets["failing state"] = ticket.Nonce.Reveal(), q.Get("state")
	if raw, err := json.Marshal(ticket); err != nil {
		t.Fatal(err)
	} else {
		outputs = append(outputs, string(raw))
	}

	for b, acct := range accounts {
		h := e.handle(acct, "leak-test", contract.ScopeProfileRead, contract.ScopePortfolioRead)
		for _, p := range []string{"/v2/user/profile", "/user/profile", "/v2/profile", "/v1/holdings/user", "/v2/ip/setIP", "/v2/login/authorization/token"} {
			_, code := e.call(h, fixtureAR("leak-test"), http.MethodGet, apiURL(b, p))
			outputs = append(outputs, string(code))
		}
		_, code := e.call(h, fixtureAR("leak-test"), http.MethodPost, apiURL(b, "/orders/regular"))
		outputs = append(outputs, string(code))
		do(http.MethodPost, "/v1/accounts/"+acct.ID+"/capabilities/refresh", "", admin)
		do(http.MethodGet, "/v1/accounts/"+acct.ID+"/token", "", admin)
		do(http.MethodGet, "/v1/accounts/"+acct.ID+"/handles", "", admin)
	}
	fx.RevokeAll(contract.BrokerGroww)
	gh := e.handle(accounts[contract.BrokerGroww], "leak-test-2", contract.ScopePortfolioRead)
	e.call(gh, fixtureAR("leak-test-2"), http.MethodGet, apiURL(contract.BrokerGroww, "/v1/holdings/user"))
	for _, b := range []contract.Broker{contract.BrokerZerodha, contract.BrokerDhan} {
		do(http.MethodPost, "/v1/accounts/"+accounts[b].ID+"/revoke", `{"reason":"leak_test"}`, admin)
	}
	do(http.MethodGet, "/v1/health", "", nil)
	do(http.MethodGet, "/metrics", "", nil)
	do(http.MethodGet, "/v1/audit", "", admin)
	do(http.MethodGet, "/v1/brokers", "", nil)
	do(http.MethodGet, "/v1/audit", "", map[string]string{"Authorization": "Bearer synthetic-wrong-admin-token-0000000000000"})

	// Everything that was secret during the run.
	for i, s := range fx.IssuedSecrets() {
		secrets[fmt.Sprintf("broker-issued secret %d", i)] = s
	}
	for _, b := range contract.Brokers() {
		secrets[string(b)+" app secret"] = fx.App(b).ClientSecret.Reveal()
	}
	for i, s := range e.gw.KnownSecrets() {
		secrets[fmt.Sprintf("registered secret %d", i)] = s
	}
	tokens := 0
	for _, s := range secrets {
		if strings.HasPrefix(s, fixturebroker.TokenPrefix) {
			tokens++
		}
	}
	if tokens < 6 || len(secrets) < 25 {
		t.Fatalf("the run only produced %d tokens and %d secrets; the check would prove little", tokens, len(secrets))
	}

	// Positive controls: the logs are not empty, storage is not empty, and a
	// token really is in the vault (encrypted).
	logs := e.logs.String()
	if strings.Count(logs, "\n") < 50 || !strings.Contains(logs, `"msg":"audit"`) {
		t.Fatalf("expected a substantial debug log, got %d lines", strings.Count(logs, "\n"))
	}
	files := readTree(t, e.root)
	if n := vaultRecords(t, e.gw.Dir(), contract.ModeFixture); n < 2 {
		t.Fatalf("vault holds %d records; expected live tokens to be stored", n)
	}

	for name, s := range secrets {
		if len(s) < 6 {
			continue
		}
		if strings.Contains(logs, s) {
			t.Errorf("%s appears in the logs", name)
		}
		for path, data := range files {
			if bytes.Contains(data, []byte(s)) {
				t.Errorf("%s appears in plain text in %s", name, path)
			}
		}
		for i, out := range outputs {
			if strings.Contains(out, s) {
				t.Errorf("%s appears in returned output #%d", name, i)
			}
		}
	}

	// The data directory must be private.
	for path := range files {
		info, err := os.Stat(filepath.Join(e.root, path))
		if err != nil {
			t.Fatal(err)
		}
		if info.Mode().Perm()&0o077 != 0 {
			t.Errorf("%s is readable by other users (%v)", path, info.Mode().Perm())
		}
	}
}

// fakeNet stands in for the real broker hosts. It answers in memory, records
// every request it is asked to send, and fails the test if the gateway tries
// to reach any host it does not know.
type fakeNet struct {
	t           testing.TB
	mu          sync.Mutex
	seen        []string // "host METHOD path"
	credentials map[string]string
	valid       map[string]string // host -> the bearer token that host accepts
}

func (n *fakeNet) RoundTrip(req *http.Request) (*http.Response, error) {
	n.mu.Lock()
	defer n.mu.Unlock()
	n.seen = append(n.seen, req.URL.Host+" "+req.Method+" "+req.URL.Path)
	n.credentials[req.URL.Host] = req.Header.Get("Authorization")
	want, known := n.valid[req.URL.Host]
	if !known {
		n.t.Errorf("gateway tried to reach unexpected host %s", req.URL.Host)
		return nil, fmt.Errorf("fake network: unknown host")
	}
	rec := httptest.NewRecorder()
	rec.Header().Set("Content-Type", "application/json")
	if want != "" && req.Header.Get("Authorization") == "Bearer "+want {
		rec.WriteHeader(http.StatusOK)
		_, _ = rec.WriteString(`{"status":"success","data":{}}`)
	} else {
		rec.WriteHeader(http.StatusUnauthorized)
		_, _ = rec.WriteString(`{"status":"error","errors":[{"errorCode":"UDAPI100050"}]}`)
	}
	return rec.Result(), nil
}

func (n *fakeNet) requestsTo(host string) int {
	n.mu.Lock()
	defer n.mu.Unlock()
	c := 0
	for _, s := range n.seen {
		if strings.HasPrefix(s, host+" ") {
			c++
		}
	}
	return c
}

// Scenario 4: Sandbox token cannot authenticate live requests.
func TestScenario_SandboxTokenCannotAuthenticateLive(t *testing.T) {
	const (
		sandboxHost  = "api-sandbox.upstox.com"
		liveHost     = "api.upstox.com"
		liveHFTHost  = "api-hft.upstox.com"
		sandboxToken = "synthetic-sandbox-token-0123456789abcdef0123456789"
	)
	e := newEnv(t) // only for the clock and a temp dir; the gateways below are not in fixture mode
	root := t.TempDir()
	keyFile := filepath.Join(root, "vault.key")
	if err := vault.WriteKeyFile(keyFile); err != nil {
		t.Fatal(err)
	}
	// The live host accepts no token in this test: a sandbox token is not a
	// live credential.
	net := &fakeNet{t: t, credentials: map[string]string{}, valid: map[string]string{sandboxHost: sandboxToken, liveHost: ""}}
	now := time.Now()

	sandbox, err := Open(e.ctx, Config{
		Mode: contract.ModeSandbox, DataDir: root, PublicBaseURL: testBaseURL,
		VaultKeyFile: keyFile, SandboxEnabled: true, transport: net,
	})
	if err != nil {
		t.Fatalf("open sandbox gateway: %v", err)
	}
	sandboxOpen := true
	defer func() {
		if sandboxOpen {
			_ = sandbox.Close()
		}
	}()
	sAcct, err := sandbox.RegisterAccount(e.ctx, contract.BrokerUpstox, "main")
	if err != nil {
		t.Fatal(err)
	}
	// An opaque sandbox token has no knowable expiry: importing it without
	// one fails closed.
	_, err = sandbox.ImportToken(e.ctx, sAcct.ID, NewSecret(sandboxToken), nil)
	wantCode(t, err, contract.CodeExpiryUnknown)
	exp := now.Add(29 * 24 * time.Hour)
	sTok, err := sandbox.ImportToken(e.ctx, sAcct.ID, NewSecret(sandboxToken), &exp)
	if err != nil {
		t.Fatalf("import sandbox token: %v", err)
	}
	if sTok.Mode != contract.ModeSandbox || len(sTok.Scopes) != 1 || sTok.Scopes[0] != contract.ScopeOrdersWrite {
		t.Fatalf("sandbox token metadata = %+v", sTok)
	}
	sHandle, err := sandbox.GrantHandle(e.ctx, sAcct.ID, "paper-oms", []contract.Scope{contract.ScopeOrdersWrite}, 0)
	if err != nil {
		t.Fatal(err)
	}
	sandboxAR := AccessRequest{Mode: contract.ModeSandbox, Consumer: "paper-oms"}
	post := func(g *Gateway, h contract.ScopedHandle, ar AccessRequest, method, rawURL string) (int, contract.Code) {
		t.Helper()
		req, _ := http.NewRequestWithContext(e.ctx, method, rawURL, nil)
		resp, err := g.Client(h.ID, ar).Do(req)
		if err != nil {
			return 0, contract.CodeOf(err)
		}
		resp.Body.Close()
		return resp.StatusCode, ""
	}

	t.Run("control: the sandbox token works against the sandbox host", func(t *testing.T) {
		status, code := post(sandbox, sHandle, sandboxAR, http.MethodPost, "https://"+sandboxHost+"/v3/order/place")
		if status != http.StatusOK {
			t.Fatalf("status %d code %s", status, code)
		}
		if net.credentials[sandboxHost] != "Bearer "+sandboxToken {
			t.Fatal("the sandbox host did not receive the sandbox credential")
		}
	})

	t.Run("sandbox gateway refuses every live host", func(t *testing.T) {
		for _, u := range []string{
			"https://" + liveHost + "/v2/user/profile",
			"https://" + liveHost + "/v3/order/place",
			"https://" + liveHFTHost + "/v3/order/place",
			"https://" + liveHFTHost + "/v2/order/place",
		} {
			for _, m := range []string{http.MethodGet, http.MethodPost} {
				status, code := post(sandbox, sHandle, sandboxAR, m, u)
				if status != 0 || code != contract.CodeHostNotAllowed {
					t.Fatalf("%s %s: status %d code %s, want HOST_NOT_ALLOWED", m, u, status, code)
				}
			}
		}
		if n := net.requestsTo(liveHost) + net.requestsTo(liveHFTHost); n != 0 {
			t.Fatalf("%d request(s) carrying a sandbox credential reached a live host", n)
		}
	})

	t.Run("a consumer claiming live mode cannot use a sandbox handle", func(t *testing.T) {
		before := len(net.seen)
		status, code := post(sandbox, sHandle, AccessRequest{Mode: contract.ModeLiveReadOnly, Consumer: "paper-oms"}, http.MethodPost, "https://"+sandboxHost+"/v3/order/place")
		if status != 0 || code != contract.CodeModeMismatch {
			t.Fatalf("status %d code %s, want MODE_MISMATCH", status, code)
		}
		if len(net.seen) != before {
			t.Fatal("a mode-mismatched request was sent")
		}
	})

	t.Run("sandbox scopes exclude everything the sandbox does not document", func(t *testing.T) {
		status, code := post(sandbox, sHandle, sandboxAR, http.MethodGet, "https://"+sandboxHost+"/v2/user/profile")
		if status != 0 || code != contract.CodeScopeDenied {
			t.Fatalf("status %d code %s, want SCOPE_DENIED", status, code)
		}
		_, err := sandbox.GrantHandle(e.ctx, sAcct.ID, "reader", []contract.Scope{contract.ScopeProfileRead}, 0)
		wantCode(t, err, contract.CodeScopeDenied)
	})

	live, err := Open(e.ctx, Config{
		Mode: contract.ModeLiveReadOnly, DataDir: root, PublicBaseURL: testBaseURL,
		VaultKeyFile: keyFile, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase, transport: net,
		Apps: map[contract.Broker]AppCredentials{
			contract.BrokerUpstox: {ClientID: "synthetic-live-client-id", ClientSecret: NewSecret("synthetic-live-client-secret")},
		},
	})
	if err != nil {
		t.Fatalf("open live_read_only gateway: %v", err)
	}
	defer live.Close()
	liveAR := AccessRequest{Mode: contract.ModeLiveReadOnly, Consumer: "paper-oms"}

	t.Run("the live gateway has no knowledge of sandbox handles, accounts or tokens", func(t *testing.T) {
		d := live.Check(e.ctx, sHandle.ID, liveAR, http.MethodGet, "https://"+liveHost+"/v2/user/profile")
		if d.Allowed || d.Code != contract.CodeNotFound {
			t.Fatalf("decision = %+v, want NOT_FOUND", d)
		}
		_, err := live.Token(e.ctx, sAcct.ID)
		wantCode(t, err, contract.CodeNotFound)
		_, err = live.Account(e.ctx, sAcct.ID)
		wantCode(t, err, contract.CodeNotFound)
		if live.Dir() == sandbox.Dir() {
			t.Fatal("sandbox and live share a data directory")
		}
	})

	t.Run("the live gateway never grants or forwards a write", func(t *testing.T) {
		lAcct, err := live.RegisterAccount(e.ctx, contract.BrokerUpstox, "main")
		if err != nil {
			t.Fatal(err)
		}
		_, err = live.GrantHandle(e.ctx, lAcct.ID, "paper-oms", []contract.Scope{contract.ScopeOrdersWrite}, 0)
		wantCode(t, err, contract.CodeWriteBlocked)
	})

	t.Run("a sandbox token imported into the live gateway is rejected by the broker and purged", func(t *testing.T) {
		lAcct, _ := live.RegisterAccount(e.ctx, contract.BrokerUpstox, "main")
		// The gateway cannot tell an opaque sandbox token from a live one, so
		// the import itself is accepted; the token still authenticates nothing.
		short := now.Add(2 * time.Hour)
		lTok, err := live.ImportToken(e.ctx, lAcct.ID, NewSecret(sandboxToken), &short)
		if err != nil {
			t.Fatalf("import: %v", err)
		}
		for _, sc := range lTok.Scopes {
			if sc.IsWrite() {
				t.Fatalf("a live_read_only token carries write scope %s", sc)
			}
		}
		lHandle, err := live.GrantHandle(e.ctx, lAcct.ID, "paper-oms", []contract.Scope{contract.ScopeProfileRead, contract.ScopeOrdersRead}, 0)
		if err != nil {
			t.Fatal(err)
		}
		// Writes are refused before the network in live_read_only.
		for _, u := range []string{"https://" + liveHost + "/v3/order/place", "https://" + liveHFTHost + "/v3/order/place"} {
			status, code := post(live, lHandle, liveAR, http.MethodPost, u)
			if status != 0 || (code != contract.CodeWriteBlocked && code != contract.CodeHostNotAllowed) {
				t.Fatalf("POST %s: status %d code %s, want a refusal", u, status, code)
			}
		}
		if n := net.requestsTo(liveHost) + net.requestsTo(liveHFTHost); n != 0 {
			t.Fatalf("%d write request(s) reached a live host", n)
		}
		// A read is forwarded; the live broker rejects the sandbox token.
		status, _ := post(live, lHandle, liveAR, http.MethodGet, "https://"+liveHost+"/v2/user/profile")
		if status != http.StatusUnauthorized {
			t.Fatalf("status %d, want the live broker's 401", status)
		}
		status, code := post(live, lHandle, liveAR, http.MethodGet, "https://"+liveHost+"/v2/user/profile")
		if status != 0 || code != contract.CodeAuthExpired {
			t.Fatalf("status %d code %s, want AUTH_EXPIRED after the rejection", status, code)
		}
		if n := net.requestsTo(liveHost); n != 1 {
			t.Fatalf("live host saw %d requests, want exactly the rejected one", n)
		}
		if n := vaultRecords(t, live.Dir(), contract.ModeLiveReadOnly); n != 0 {
			t.Fatalf("the live vault still holds %d secret(s)", n)
		}
	})

	t.Run("sandbox secrets cannot be opened as live secrets", func(t *testing.T) {
		raw, err := os.ReadFile(filepath.Join(sandbox.Dir(), "vault-sandbox.json"))
		if err != nil {
			t.Fatal(err)
		}
		if bytes.Contains(raw, []byte(sandboxToken)) {
			t.Fatal("the sandbox token is stored in plain text")
		}
		// Copied as-is into a live vault's place: the file says it is sandbox.
		dir := t.TempDir()
		if err := os.WriteFile(filepath.Join(dir, "vault-live_read_only.json"), raw, 0o600); err != nil {
			t.Fatal(err)
		}
		_, err = vault.Open(dir, contract.ModeLiveReadOnly, vault.KeySource{KeyFile: keyFile}, nil)
		wantCode(t, err, contract.CodeModeMismatch)
		// Relabelled as live: the key is derived per mode, so it does not open.
		dir2 := t.TempDir()
		forged := bytes.Replace(raw, []byte(`"mode": "sandbox"`), []byte(`"mode": "live_read_only"`), 1)
		if bytes.Equal(forged, raw) {
			forged = bytes.Replace(raw, []byte(`"mode":"sandbox"`), []byte(`"mode":"live_read_only"`), 1)
		}
		if bytes.Equal(forged, raw) {
			t.Fatal("could not relabel the vault file; the test needs updating")
		}
		if err := os.WriteFile(filepath.Join(dir2, "vault-live_read_only.json"), forged, 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := vault.Open(dir2, contract.ModeLiveReadOnly, vault.KeySource{KeyFile: keyFile}, nil); err == nil {
			t.Fatal("a relabelled sandbox vault opened in live mode")
		}
	})

	t.Run("sandbox storage cannot be opened as live storage", func(t *testing.T) {
		dir := sandbox.Dir()
		if err := sandbox.Close(); err != nil {
			t.Fatal(err)
		}
		sandboxOpen = false
		_, err := store.OpenFile(dir, contract.ModeLiveReadOnly)
		wantCode(t, err, contract.CodeModeMismatch)
	})

	t.Run("offline modes have no route to any network host", func(t *testing.T) {
		acct := e.account(contract.BrokerUpstox, "main")
		e.login(acct)
		h := e.handle(acct, "paper-oms", contract.ScopeProfileRead)
		for _, u := range []string{"https://" + liveHost + "/v2/user/profile", "https://" + sandboxHost + "/v2/user/profile"} {
			status, code := e.call(h, fixtureAR("paper-oms"), http.MethodGet, u)
			if status != 0 || code != contract.CodeHostNotAllowed {
				t.Fatalf("%s: status %d code %s, want HOST_NOT_ALLOWED", u, status, code)
			}
		}
	})

	t.Run("modes that need consent fail closed without it", func(t *testing.T) {
		_, err := Open(e.ctx, Config{Mode: contract.ModeLiveReadOnly, DataDir: t.TempDir(), VaultKeyFile: keyFile})
		wantCode(t, err, contract.CodeConfigInvalid)
		_, err = Open(e.ctx, Config{Mode: contract.ModeSandbox, DataDir: t.TempDir(), VaultKeyFile: keyFile})
		wantCode(t, err, contract.CodeConfigInvalid)
		_, err = Open(e.ctx, Config{Mode: contract.Mode("live"), DataDir: t.TempDir(), VaultKeyFile: keyFile})
		wantCode(t, err, contract.CodeConfigInvalid)
	})
}

// Scenario 5: Revocation disables dependent access.
func TestScenario_RevocationDisablesDependentAccess(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	acct := e.account(contract.BrokerZerodha, "main")
	e.login(acct)
	reader := e.handle(acct, "portfolio-reader", contract.ScopeProfileRead, contract.ScopePortfolioRead)
	recon := e.handle(acct, "reconciler", contract.ScopeProfileRead, contract.ScopeOrdersRead)
	profile := apiURL(contract.BrokerZerodha, "/user/profile")

	for _, hc := range []struct {
		h        contract.ScopedHandle
		consumer string
	}{{reader, "portfolio-reader"}, {recon, "reconciler"}} {
		if status, code := e.call(hc.h, fixtureAR(hc.consumer), http.MethodGet, profile); status != http.StatusOK {
			t.Fatalf("%s before revocation: status %d code %s", hc.consumer, status, code)
		}
	}
	if _, err := e.gw.Capabilities(e.ctx, acct.ID, true); err != nil {
		t.Fatal(err)
	}

	// The raw token, known only to the fixture broker, lets the test check the
	// broker's side directly.
	var brokerToken string
	for _, s := range fx.IssuedSecrets() {
		if strings.HasPrefix(s, fixturebroker.TokenPrefix) {
			brokerToken = s
		}
	}
	direct := func() int {
		req := httptest.NewRequest(http.MethodGet, "/zerodha/user/profile", nil)
		req.Header.Set("Authorization", "token "+fx.App(contract.BrokerZerodha).ClientID+":"+brokerToken)
		rec := httptest.NewRecorder()
		fx.Handler().ServeHTTP(rec, req)
		return rec.Code
	}
	if direct() != http.StatusOK {
		t.Fatal("control failed: the token should be valid at the broker before revocation")
	}

	res, err := e.gw.Revoke(e.ctx, acct.ID, "user_requested")
	if err != nil {
		t.Fatalf("revoke: %v", err)
	}

	t.Run("revocation reports what it did", func(t *testing.T) {
		if res.HandlesRevoked != 2 || !res.SecretPurged || res.BrokerRevocation != "confirmed" {
			t.Fatalf("result = %+v", res)
		}
		if n := fx.Hits("zerodha DELETE /session/token"); n != 1 {
			t.Fatalf("broker logout was called %d times, want 1", n)
		}
		if n := vaultRecords(t, e.gw.Dir(), contract.ModeFixture); n != 0 {
			t.Fatalf("vault still holds %d secret(s)", n)
		}
		tok, _ := e.gw.Token(e.ctx, acct.ID)
		if tok.Status != contract.TokenRevoked || tok.BrokerRevocation != "confirmed" {
			t.Fatalf("token = %+v", tok)
		}
	})

	t.Run("the token is dead at the broker too", func(t *testing.T) {
		if got := direct(); got != http.StatusUnauthorized {
			t.Fatalf("broker answered %d to the revoked token, want 401", got)
		}
	})

	t.Run("every dependent handle is refused without reaching the broker", func(t *testing.T) {
		before := fx.TotalHits(contract.BrokerZerodha)
		for _, hc := range []struct {
			h        contract.ScopedHandle
			consumer string
		}{{reader, "portfolio-reader"}, {recon, "reconciler"}} {
			status, code := e.call(hc.h, fixtureAR(hc.consumer), http.MethodGet, profile)
			if status != 0 || code != contract.CodeAuthRevoked {
				t.Fatalf("%s: status %d code %s, want AUTH_REVOKED", hc.consumer, status, code)
			}
		}
		if fx.TotalHits(contract.BrokerZerodha) != before {
			t.Fatal("a revoked handle reached the broker")
		}
	})

	t.Run("dependent capability data is gone", func(t *testing.T) {
		_, err := e.gw.Capabilities(e.ctx, acct.ID, false)
		wantCode(t, err, contract.CodeStaleInput)
		_, err = e.gw.Capabilities(e.ctx, acct.ID, true)
		wantCode(t, err, contract.CodeAuthRevoked)
		wantCode(t, e.gw.RequireCapability(e.ctx, acct.ID, "exchange.NSE"), contract.CodeStaleInput)
	})

	t.Run("revocation survives a restart", func(t *testing.T) {
		e.reopen()
		fx = e.gw.Fixture() // a restart also restarts the in-memory fixture broker
		status, code := e.call(reader, fixtureAR("portfolio-reader"), http.MethodGet, profile)
		if status != 0 || code != contract.CodeAuthRevoked {
			t.Fatalf("after restart: status %d code %s, want AUTH_REVOKED", status, code)
		}
		if rep := e.gw.Health(e.ctx); rep.Accounts[0].AuthState != "revoked" || rep.Accounts[0].ActiveHandles != 0 {
			t.Fatalf("health = %+v", rep.Accounts[0])
		}
	})

	t.Run("reauthorizing does not resurrect revoked handles", func(t *testing.T) {
		e.login(acct)
		status, code := e.call(reader, fixtureAR("portfolio-reader"), http.MethodGet, profile)
		if status != 0 || code != contract.CodeAuthRevoked {
			t.Fatalf("old handle after reauthorization: status %d code %s, want AUTH_REVOKED", status, code)
		}
		fresh := e.handle(acct, "portfolio-reader", contract.ScopeProfileRead)
		if status, code := e.call(fresh, fixtureAR("portfolio-reader"), http.MethodGet, profile); status != http.StatusOK {
			t.Fatalf("new handle: status %d code %s", status, code)
		}
	})

	t.Run("revoking one handle leaves the others working", func(t *testing.T) {
		a := e.handle(acct, "consumer-a", contract.ScopeProfileRead)
		b := e.handle(acct, "consumer-b", contract.ScopeProfileRead)
		if err := e.gw.RevokeHandle(e.ctx, a.ID, "no_longer_needed"); err != nil {
			t.Fatal(err)
		}
		if status, code := e.call(a, fixtureAR("consumer-a"), http.MethodGet, profile); status != 0 || code != contract.CodeAuthRevoked {
			t.Fatalf("revoked handle: status %d code %s", status, code)
		}
		if status, code := e.call(b, fixtureAR("consumer-b"), http.MethodGet, profile); status != http.StatusOK {
			t.Fatalf("other handle: status %d code %s", status, code)
		}
		// A handle cannot be used by a different consumer.
		if status, code := e.call(b, fixtureAR("consumer-a"), http.MethodGet, profile); status != 0 || code != contract.CodePermissionDenied {
			t.Fatalf("handle used by another consumer: status %d code %s", status, code)
		}
	})

	t.Run("no broker revocation endpoint: access still ends locally and the gap is reported", func(t *testing.T) {
		d := e.account(contract.BrokerDhan, "main")
		e.login(d)
		h := e.handle(d, "reader", contract.ScopeProfileRead)
		res, err := e.gw.Revoke(e.ctx, d.ID, "")
		if err != nil {
			t.Fatal(err)
		}
		if res.BrokerRevocation != "unsupported" || res.Note == "" || !res.SecretPurged || res.HandlesRevoked != 1 {
			t.Fatalf("result = %+v", res)
		}
		if status, code := e.call(h, fixtureAR("reader"), http.MethodGet, apiURL(contract.BrokerDhan, "/v2/profile")); status != 0 || code != contract.CodeAuthRevoked {
			t.Fatalf("status %d code %s, want AUTH_REVOKED", status, code)
		}
	})

	t.Run("broker revocation failure: access still ends locally and the failure is reported", func(t *testing.T) {
		u := e.account(contract.BrokerUpstox, "main")
		e.login(u)
		h := e.handle(u, "reader", contract.ScopeProfileRead)
		fx.Fail("upstox DELETE /v2/logout", http.StatusInternalServerError, 5)
		res, err := e.gw.Revoke(e.ctx, u.ID, "user_requested")
		if err != nil {
			t.Fatal(err)
		}
		if res.BrokerRevocation != "failed" || res.Note == "" || !res.SecretPurged {
			t.Fatalf("result = %+v", res)
		}
		if n := fx.Hits("upstox DELETE /v2/logout"); n != 1 {
			t.Fatalf("logout was attempted %d times; a revocation must not be retried blindly", n)
		}
		if status, code := e.call(h, fixtureAR("reader"), http.MethodGet, apiURL(contract.BrokerUpstox, "/v2/user/profile")); status != 0 || code != contract.CodeAuthRevoked {
			t.Fatalf("status %d code %s, want AUTH_REVOKED", status, code)
		}
	})

	t.Run("revocations are audited", func(t *testing.T) {
		if n := e.auditCount("account.revoke", ""); n != 3 {
			t.Fatalf("found %d account.revoke audit events, want 3", n)
		}
		if n := e.auditCount("access.deny", contract.CodeAuthRevoked); n == 0 {
			t.Fatal("refused calls after revocation were not audited")
		}
	})
}

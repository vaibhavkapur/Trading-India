package broker

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

const (
	fxBase      = "http://" + fxHost + "/fixture-broker"
	appID       = "fxapp-test-client"
	appSecret   = "fxapp-test-secret"
	dhanClient  = "FXD0001"
	accessToken = "synthetic-access-token-0123456789"
	redirectURI = "http://127.0.0.1:8787/callback/x"
)

var fixedNow = time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC) // 09:30 IST

func conn(t testing.TB, b contract.Broker, mode contract.Mode, rt http.RoundTripper) Connector {
	t.Helper()
	ep := FixtureEndpoints(b, fxBase)
	policy := HostPolicy{Mode: mode, Hosts: ep.Hosts()}
	if !mode.Offline() {
		var ok bool
		if ep, ok = DefaultEndpoints(b, mode); !ok {
			t.Fatalf("no default endpoints for %s in %s", b, mode)
		}
		policy.Hosts = ep.Hosts()
	}
	cl := NewClient(policy, rt)
	cl.Sleep = func(context.Context, time.Duration) error { return nil }
	c, err := New(b, Config{Mode: mode, Endpoints: ep, HTTP: cl, Now: func() time.Time { return fixedNow },
		App: AppCredentials{ClientID: appID, ClientSecret: redact.NewSecret(appSecret), BrokerClientID: dhanClient}})
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func cred() Credential {
	return Credential{AccessToken: redact.NewSecret(accessToken), BrokerUserID: "FXU0001"}
}

func TestUpstoxWireFormat(t *testing.T) {
	rt := &stubRT{fn: always(200, `{"access_token":"`+accessToken+`","extended_token":"synthetic-extended-token-value","user_id":"FXU0001","is_active":true}`)}
	c := conn(t, contract.BrokerUpstox, contract.ModeFixture, rt)
	ctx := context.Background()

	st, err := c.StartLogin(ctx, StartRequest{State: "synthetic-state-value", RedirectURI: redirectURI})
	if err != nil {
		t.Fatal(err)
	}
	u := mustURL(t, st.AuthURL)
	q := u.Query()
	if u.Host != fxHost || u.Path != "/fixture-broker/upstox/v2/login/authorization/dialog" || q.Get("response_type") != "code" ||
		q.Get("client_id") != appID || q.Get("redirect_uri") != redirectURI || q.Get("state") != "synthetic-state-value" || len(q) != 4 {
		t.Fatalf("auth URL = %s", st.AuthURL)
	}
	if strings.Contains(st.AuthURL, appSecret) {
		t.Fatal("the app secret is in the browser URL")
	}
	if rt.count() != 0 {
		t.Fatal("starting a login made a server call")
	}

	cb, err := c.ParseCallback(url.Values{"code": {"synthetic-code"}, "state": {"s1"}})
	if err != nil || cb.Code.Reveal() != "synthetic-code" || cb.State != "s1" || cb.Denied {
		t.Fatalf("callback = %+v, %v", cb, err)
	}
	if cb, err := c.ParseCallback(url.Values{"error": {"access_denied"}, "state": {"s1"}}); err != nil || !cb.Denied || cb.State != "s1" {
		t.Fatalf("denied callback = %+v, %v", cb, err)
	}
	if _, err := c.ParseCallback(url.Values{"state": {"s1"}}); !contract.IsCode(err, contract.CodeInvalidInput) {
		t.Fatalf("callback without a code: %v", err)
	}

	g, err := c.Exchange(ctx, ExchangeRequest{Code: redact.NewSecret("synthetic-code"), RedirectURI: redirectURI})
	if err != nil {
		t.Fatal(err)
	}
	if g.AccessToken.Reveal() != accessToken || g.BrokerUserID != "FXU0001" || g.ExpiresAt != nil {
		t.Fatalf("grant = %+v", g)
	}
	req, body := rt.reqs[0], rt.bodys[0]
	form, _ := url.ParseQuery(body)
	if req.Method != "POST" || req.URL.Path != "/fixture-broker/upstox/v2/login/authorization/token" || req.URL.RawQuery != "" ||
		req.Header.Get("Content-Type") != "application/x-www-form-urlencoded" || req.Header.Get("Accept") != "application/json" {
		t.Fatalf("exchange request = %s %s %v", req.Method, req.URL, req.Header)
	}
	want := url.Values{"code": {"synthetic-code"}, "client_id": {appID}, "client_secret": {appSecret}, "redirect_uri": {redirectURI}, "grant_type": {"authorization_code"}}
	if form.Encode() != want.Encode() {
		t.Fatalf("exchange form = %v", form)
	}

	r, _ := http.NewRequest("GET", fxBase+"/upstox/v2/user/profile", nil)
	c.Authorize(r, cred())
	if r.Header.Get("Authorization") != "Bearer "+accessToken {
		t.Fatalf("authorization header = %q", r.Header.Get("Authorization"))
	}

	if err := c.Revoke(ctx, cred()); err != nil {
		t.Fatal(err)
	}
	lo := rt.reqs[1]
	if lo.Method != "DELETE" || lo.URL.Path != "/fixture-broker/upstox/v2/logout" || lo.Header.Get("Authorization") != "Bearer "+accessToken || lo.URL.RawQuery != "" {
		t.Fatalf("logout request = %s %s", lo.Method, lo.URL)
	}

	if _, err := c.KeyLogin(ctx); !contract.IsCode(err, contract.CodeUnsupportedCapability) {
		t.Fatalf("key login: %v", err)
	}
	if !c.ImportAllowed() || c.Binding() != BindQueryState {
		t.Fatal("upstox must allow import and bind by state")
	}
}

func TestZerodhaWireFormat(t *testing.T) {
	rt := &stubRT{fn: always(200, `{"status":"success","data":{"access_token":"`+accessToken+`","user_id":"FXZ0001","public_token":"synthetic-public","refresh_token":""}}`)}
	c := conn(t, contract.BrokerZerodha, contract.ModeFixture, rt)
	ctx := context.Background()

	st, err := c.StartLogin(ctx, StartRequest{State: "synthetic-state-value", RedirectURI: redirectURI})
	if err != nil {
		t.Fatal(err)
	}
	u := mustURL(t, st.AuthURL)
	q := u.Query()
	if u.Path != "/fixture-broker/zerodha/connect/login" || q.Get("v") != "3" || q.Get("api_key") != appID || len(q) != 3 {
		t.Fatalf("auth URL = %s", st.AuthURL)
	}
	// Kite has no state parameter: it travels in redirect_params, URL-encoded.
	rp, err := url.ParseQuery(q.Get("redirect_params"))
	if err != nil || rp.Get("state") != "synthetic-state-value" || len(rp) != 1 {
		t.Fatalf("redirect_params = %q", q.Get("redirect_params"))
	}

	cb, err := c.ParseCallback(url.Values{"request_token": {"synthetic-rt"}, "action": {"login"}, "status": {"success"}, "state": {"s1"}})
	if err != nil || cb.Code.Reveal() != "synthetic-rt" || cb.State != "s1" {
		t.Fatalf("callback = %+v, %v", cb, err)
	}
	if cb, _ := c.ParseCallback(url.Values{"status": {"cancelled"}, "state": {"s1"}}); !cb.Denied {
		t.Fatal("a cancelled login was not reported as denied")
	}
	if _, err := c.ParseCallback(url.Values{"status": {"success"}}); !contract.IsCode(err, contract.CodeInvalidInput) {
		t.Fatalf("callback without a request token: %v", err)
	}

	g, err := c.Exchange(ctx, ExchangeRequest{Code: redact.NewSecret("synthetic-rt")})
	if err != nil || g.AccessToken.Reveal() != accessToken || g.BrokerUserID != "FXZ0001" {
		t.Fatalf("grant = %+v, %v", g, err)
	}
	req := rt.reqs[0]
	form, _ := url.ParseQuery(rt.bodys[0])
	sum := sha256.Sum256([]byte(appID + "synthetic-rt" + appSecret))
	if req.Method != "POST" || req.URL.Path != "/fixture-broker/zerodha/session/token" || req.Header.Get("X-Kite-Version") != "3" ||
		form.Get("api_key") != appID || form.Get("request_token") != "synthetic-rt" || form.Get("checksum") != hex.EncodeToString(sum[:]) || len(form) != 3 {
		t.Fatalf("exchange request = %s %s form %v", req.Method, req.URL, form)
	}
	if strings.Contains(rt.bodys[0], appSecret) {
		t.Fatal("the API secret itself was sent; only its checksum should be")
	}

	r, _ := http.NewRequest("GET", fxBase+"/zerodha/user/profile", nil)
	c.Authorize(r, cred())
	if r.Header.Get("Authorization") != "token "+appID+":"+accessToken || r.Header.Get("X-Kite-Version") != "3" {
		t.Fatalf("headers = %v", r.Header)
	}

	if err := c.Revoke(ctx, cred()); err != nil {
		t.Fatal(err)
	}
	lo := rt.reqs[1]
	if lo.Method != "DELETE" || lo.URL.Path != "/fixture-broker/zerodha/session/token" || lo.URL.Query().Get("api_key") != appID || lo.URL.Query().Get("access_token") != accessToken {
		t.Fatalf("logout request = %s %s", lo.Method, lo.URL.Path)
	}
	if c.ImportAllowed() {
		t.Fatal("Kite access tokens only come from the login flow; import must be refused")
	}
	if c.Binding() != BindRedirectParams {
		t.Fatalf("binding = %s", c.Binding())
	}
}

func TestDhanWireFormat(t *testing.T) {
	rt := &stubRT{fn: func(n int, r *http.Request, _ string) (*http.Response, error) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/app/generate-consent"):
			return reply(200, `{"consentAppId":"synthetic-consent-0001","consentAppStatus":"GENERATED","status":"success"}`)
		case strings.HasSuffix(r.URL.Path, "/app/consumeApp-consent"):
			return reply(200, `{"dhanClientId":"FXD0001","dhanClientName":"Synthetic","accessToken":"`+accessToken+`","expiryTime":"2026-12-01T09:30:00"}`)
		}
		return reply(404, `{}`)
	}}
	c := conn(t, contract.BrokerDhan, contract.ModeFixture, rt)
	ctx := context.Background()

	st, err := c.StartLogin(ctx, StartRequest{State: "unused", RedirectURI: redirectURI})
	if err != nil {
		t.Fatal(err)
	}
	gen := rt.reqs[0]
	if gen.Method != "POST" || gen.URL.Path != "/fixture-broker/dhan/app/generate-consent" || gen.URL.Query().Get("client_id") != dhanClient ||
		gen.Header.Get("app_id") != appID || gen.Header.Get("app_secret") != appSecret {
		t.Fatalf("generate-consent request = %s %s", gen.Method, gen.URL.Path)
	}
	u := mustURL(t, st.AuthURL)
	if u.Path != "/fixture-broker/dhan/login/consentApp-login" || u.Query().Get("consentAppId") != "synthetic-consent-0001" || len(u.Query()) != 1 {
		t.Fatalf("auth URL = %s", st.AuthURL)
	}
	for _, leak := range []string{appSecret, appID, dhanClient} {
		if strings.Contains(st.AuthURL, leak) {
			t.Fatalf("the browser URL contains %q", leak)
		}
	}
	if st.FlowData["consent_app_id"] != "synthetic-consent-0001" {
		t.Fatalf("flow data = %v", st.FlowData)
	}

	cb, err := c.ParseCallback(url.Values{"tokenId": {"synthetic-token-id"}})
	if err != nil || cb.Code.Reveal() != "synthetic-token-id" || cb.State != "" {
		t.Fatalf("callback = %+v, %v", cb, err)
	}
	if _, err := c.ParseCallback(url.Values{}); !contract.IsCode(err, contract.CodeInvalidInput) {
		t.Fatalf("callback without a token ID: %v", err)
	}

	g, err := c.Exchange(ctx, ExchangeRequest{Code: cb.Code})
	if err != nil {
		t.Fatal(err)
	}
	// "2026-12-01T09:30:00" has no zone and is read as IST.
	if g.AccessToken.Reveal() != accessToken || g.BrokerUserID != "FXD0001" || g.ExpiresAt == nil || !g.ExpiresAt.Equal(time.Date(2026, 12, 1, 4, 0, 0, 0, time.UTC)) {
		t.Fatalf("grant = %+v", g)
	}
	ex := rt.reqs[1]
	if ex.Method != "GET" || ex.URL.Path != "/fixture-broker/dhan/app/consumeApp-consent" || ex.URL.Query().Get("tokenId") != "synthetic-token-id" ||
		ex.Header.Get("app_id") != appID || ex.Header.Get("app_secret") != appSecret {
		t.Fatalf("consume-consent request = %s %s", ex.Method, ex.URL.Path)
	}

	r, _ := http.NewRequest("GET", fxBase+"/dhan/v2/profile", nil)
	c.Authorize(r, Credential{AccessToken: redact.NewSecret(accessToken), BrokerUserID: "FXD0001"})
	if r.Header.Get("access-token") != accessToken || r.Header.Get("client-id") != "FXD0001" || r.Header.Get("Authorization") != "" {
		t.Fatalf("headers = %v", r.Header)
	}
	if err := c.Revoke(ctx, cred()); !contract.IsCode(err, contract.CodeUnsupportedCapability) {
		t.Fatalf("revoke: %v", err)
	}
	if c.Binding() != BindNonceCookie || !c.ImportAllowed() {
		t.Fatal("dhan binds by nonce cookie and allows import")
	}

	// A consent session ID that is not a plain identifier is refused rather
	// than placed in a browser URL.
	bad := &stubRT{fn: always(200, `{"consentAppId":"x&redirect=https://evil.example","status":"success"}`)}
	if _, err := conn(t, contract.BrokerDhan, contract.ModeFixture, bad).StartLogin(ctx, StartRequest{}); !contract.IsCode(err, contract.CodeSourceUnavailable) {
		t.Fatalf("hostile consent ID: %v", err)
	}
}

func TestDhanExchangeIsNeverRetried(t *testing.T) {
	// consumeApp-consent is a GET, but it spends a single-use tokenId.
	rt := &stubRT{fn: always(503, `{}`)}
	c := conn(t, contract.BrokerDhan, contract.ModeFixture, rt)
	_, err := c.Exchange(context.Background(), ExchangeRequest{Code: redact.NewSecret("synthetic-token-id")})
	if !contract.IsCode(err, contract.CodeTokenExchangeFailed) {
		t.Fatalf("got %v", err)
	}
	if rt.count() != 1 {
		t.Fatalf("the single-use token ID was sent %d times", rt.count())
	}
}

func TestGrowwWireFormat(t *testing.T) {
	rt := &stubRT{fn: always(200, `{"token":"`+accessToken+`","tokenRefId":"synthetic-ref","sessionName":"s","expiry":"2026-12-01T06:00:00","isActive":true}`)}
	c := conn(t, contract.BrokerGroww, contract.ModeFixture, rt)
	ctx := context.Background()

	g, err := c.KeyLogin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if g.AccessToken.Reveal() != accessToken || g.ExpiresAt == nil || !g.ExpiresAt.Equal(time.Date(2026, 12, 1, 0, 30, 0, 0, time.UTC)) {
		t.Fatalf("grant = %+v", g)
	}
	req := rt.reqs[0]
	var body map[string]string
	if err := json.Unmarshal([]byte(rt.bodys[0]), &body); err != nil {
		t.Fatal(err)
	}
	ts := fmt.Sprint(fixedNow.Unix())
	sum := sha256.Sum256([]byte(appSecret + ts))
	if req.Method != "POST" || req.URL.Path != "/fixture-broker/groww/v1/token/api/access" || req.Header.Get("Authorization") != "Bearer "+appID ||
		req.Header.Get("Content-Type") != "application/json" || body["key_type"] != "approval" || body["timestamp"] != ts ||
		body["checksum"] != hex.EncodeToString(sum[:]) || len(body) != 3 {
		t.Fatalf("token request = %s %s body %v", req.Method, req.URL.Path, body)
	}
	if strings.Contains(rt.bodys[0], appSecret) || strings.Contains(rt.bodys[0], "totp") {
		t.Fatalf("token request body = %s", rt.bodys[0])
	}

	r, _ := http.NewRequest("GET", fxBase+"/groww/v1/holdings/user", nil)
	c.Authorize(r, cred())
	if r.Header.Get("Authorization") != "Bearer "+accessToken || r.Header.Get("X-API-VERSION") != "1.0" {
		t.Fatalf("headers = %v", r.Header)
	}
	for name, err := range map[string]error{
		"start":    func() error { _, e := c.StartLogin(ctx, StartRequest{}); return e }(),
		"callback": func() error { _, e := c.ParseCallback(url.Values{"code": {"x"}}); return e }(),
		"exchange": func() error { _, e := c.Exchange(ctx, ExchangeRequest{}); return e }(),
		"revoke":   c.Revoke(ctx, cred()),
	} {
		if !contract.IsCode(err, contract.CodeUnsupportedCapability) {
			t.Errorf("%s: got %v, want UNSUPPORTED_CAPABILITY", name, err)
		}
	}
	if c.Binding() != BindNone {
		t.Fatalf("binding = %s", c.Binding())
	}

	// An unapproved key, and a token the broker marks inactive.
	denied := &stubRT{fn: always(403, `{"status":"FAILURE","error":{"code":"GA005","message":"User not authorised to perform this operation <b>synthetic free text</b>"}}`)}
	_, err = conn(t, contract.BrokerGroww, contract.ModeFixture, denied).KeyLogin(ctx)
	if !contract.IsCode(err, contract.CodeTokenExchangeFailed) || !strings.Contains(err.Error(), "(GA005)") || !strings.Contains(err.Error(), "approved on Groww") {
		t.Fatalf("unapproved key: %v", err)
	}
	if strings.Contains(err.Error(), "synthetic free text") {
		t.Fatalf("free-form broker text reached the error: %v", err)
	}
	inactive := &stubRT{fn: always(200, `{"token":"`+accessToken+`","isActive":false}`)}
	if _, err := conn(t, contract.BrokerGroww, contract.ModeFixture, inactive).KeyLogin(ctx); !contract.IsCode(err, contract.CodeTokenExchangeFailed) {
		t.Fatalf("inactive token: %v", err)
	}
}

func TestExchangeFailures(t *testing.T) {
	ctx := context.Background()
	for _, b := range []contract.Broker{contract.BrokerUpstox, contract.BrokerZerodha, contract.BrokerDhan} {
		for name, rt := range map[string]*stubRT{
			"4xx with code":  {fn: always(401, `{"status":"error","errors":[{"errorCode":"UDAPI100057","message":"Invalid Auth code synthetic-echoed-secret"}],"error_type":"TokenException"}`)},
			"5xx":            {fn: always(500, `<html>synthetic-echoed-secret</html>`)},
			"200 no token":   {fn: always(200, `{"data":{}}`)},
			"200 not json":   {fn: always(200, `synthetic-echoed-secret`)},
			"200 empty body": {fn: always(200, ``)},
		} {
			t.Run(string(b)+"/"+name, func(t *testing.T) {
				c := conn(t, b, contract.ModeFixture, rt)
				_, err := c.Exchange(ctx, ExchangeRequest{Code: redact.NewSecret("synthetic-single-use-code"), RedirectURI: redirectURI})
				if !contract.IsCode(err, contract.CodeTokenExchangeFailed) {
					t.Fatalf("got %v", err)
				}
				for _, leak := range []string{"synthetic-echoed-secret", "synthetic-single-use-code", appSecret} {
					if strings.Contains(err.Error(), leak) {
						t.Fatalf("error exposes %q: %v", leak, err)
					}
				}
				if rt.count() != 1 {
					t.Fatalf("a single-use code was sent %d times", rt.count())
				}
			})
		}
	}
	// A code with no app credentials never leaves the gateway.
	for _, b := range []contract.Broker{contract.BrokerUpstox, contract.BrokerZerodha, contract.BrokerDhan} {
		rt := &stubRT{fn: always(200, `{}`)}
		ep := FixtureEndpoints(b, fxBase)
		c, err := New(b, Config{Mode: contract.ModeFixture, Endpoints: ep, HTTP: NewClient(HostPolicy{Mode: contract.ModeFixture, Hosts: ep.Hosts()}, rt)})
		if err != nil {
			t.Fatal(err)
		}
		if _, err := c.Exchange(ctx, ExchangeRequest{Code: redact.NewSecret("x")}); !contract.IsCode(err, contract.CodeConfigInvalid) {
			t.Errorf("%s exchange without app credentials: %v", b, err)
		}
		if _, err := c.StartLogin(ctx, StartRequest{State: "s"}); !contract.IsCode(err, contract.CodeConfigInvalid) {
			t.Errorf("%s start without app credentials: %v", b, err)
		}
		if rt.count() != 0 {
			t.Errorf("%s made %d calls without app credentials", b, rt.count())
		}
	}
}

func TestBrokerErrorCode(t *testing.T) {
	cases := map[string]string{
		`{"errorCode":"DH-901","errorMessage":"x"}`:                   " (DH-901)",
		`{"error_type":"TokenException","message":"x"}`:               " (TokenException)",
		`{"errors":[{"errorCode":"UDAPI100050"}]}`:                    " (UDAPI100050)",
		`{"errors":[{"error_code":"E1"}]}`:                            " (E1)",
		`{"error":{"code":"GA005"}}`:                                  " (GA005)",
		`{"error":"a string error","errorCode":"X1"}`:                 " (X1)",
		`{"errorCode":"has spaces and <script>"}`:                     "",
		`{"errorCode":"` + strings.Repeat("A", 41) + `"}`:             "",
		`{"errorCode":"line\nbreak"}`:                                 "",
		`not json`:                                                    "",
		``:                                                            "",
		`{"errors":[{"errorCode":"bad code!"},{"errorCode":"OK-2"}]}`: " (OK-2)",
	}
	for body, want := range cases {
		if got := brokerErrorCode([]byte(body)); got != want {
			t.Errorf("brokerErrorCode(%q) = %q, want %q", body, got, want)
		}
	}
}

func TestClassification(t *testing.T) {
	type tc struct {
		method, path string
		scope        contract.Scope
		denied       bool
	}
	tables := map[contract.Broker][]tc{
		contract.BrokerUpstox: {
			{"GET", "/v2/user/profile", contract.ScopeProfileRead, false},
			{"GET", "/v2/user/get-funds-and-margin", contract.ScopePortfolioRead, false},
			{"GET", "/v2/portfolio/long-term-holdings", contract.ScopePortfolioRead, false},
			{"GET", "/v2/order/retrieve-all", contract.ScopeOrdersRead, false},
			{"GET", "/v2/market-quote/ltp", contract.ScopeMarketDataRead, false},
			{"GET", "/v3/historical-candle/NSE_EQ/days/1", contract.ScopeMarketDataRead, false},
			{"POST", "/v2/order/place", contract.ScopeOrdersWrite, false},
			{"POST", "/v3/order/place", contract.ScopeOrdersWrite, false},
			{"PUT", "/v2/order/modify", contract.ScopeOrdersWrite, false},
			{"DELETE", "/v2/order/cancel", contract.ScopeOrdersWrite, false},
			{"POST", "/v2/login/authorization/token", "", true},
			{"GET", "/v2/login/authorization/dialog", "", true},
			{"DELETE", "/v2/logout", "", true},
			{"POST", "/v2/totp-login/authorization/token", "", true},
			{"POST", "/v2/user/profile", "", false},     // wrong method: unknown
			{"GET", "/v2/user/profileX", "", false},     // not a segment boundary
			{"GET", "/v2/charges/brokerage", "", false}, // no rule
			{"POST", "/v2/payout", "", false},           // no rule
			{"DELETE", "/v2/order/positions/exit", "", false},
			{"PATCH", "/v2/order/modify", "", false},
			{"GET", "/", "", true}, // trailing slash: not canonical, refused outright
		},
		contract.BrokerZerodha: {
			{"GET", "/user/profile", contract.ScopeProfileRead, false},
			{"GET", "/user/margins/equity", contract.ScopePortfolioRead, false},
			{"GET", "/portfolio/holdings", contract.ScopePortfolioRead, false},
			{"GET", "/orders", contract.ScopeOrdersRead, false},
			{"GET", "/trades", contract.ScopeOrdersRead, false},
			{"GET", "/quote/ltp", contract.ScopeMarketDataRead, false},
			{"GET", "/instruments/NSE", contract.ScopeMarketDataRead, false},
			{"POST", "/orders/regular", contract.ScopeOrdersWrite, false},
			{"PUT", "/orders/regular/1", contract.ScopeOrdersWrite, false},
			{"DELETE", "/orders/regular/1", contract.ScopeOrdersWrite, false},
			{"POST", "/session/token", "", true},
			{"DELETE", "/session/token", "", true},
			{"POST", "/session/refresh_token", "", true},
			{"PUT", "/portfolio/positions", "", false}, // position conversion: no rule
			{"POST", "/gtt/triggers", "", false},
			{"POST", "/portfolio/holdings/authorise", "", false},
		},
		contract.BrokerDhan: {
			{"GET", "/v2/profile", contract.ScopeProfileRead, false},
			{"GET", "/v2/ip/getIP", contract.ScopeProfileRead, false},
			{"GET", "/v2/holdings", contract.ScopePortfolioRead, false},
			{"GET", "/v2/positions", contract.ScopePortfolioRead, false},
			{"GET", "/v2/fundlimit", contract.ScopePortfolioRead, false},
			{"GET", "/v2/orders", contract.ScopeOrdersRead, false},
			{"GET", "/v2/trades", contract.ScopeOrdersRead, false},
			{"POST", "/v2/marketfeed/ltp", contract.ScopeMarketDataRead, false},
			{"POST", "/v2/charts/historical", contract.ScopeMarketDataRead, false},
			{"POST", "/v2/orders", contract.ScopeOrdersWrite, false},
			{"PUT", "/v2/orders/1", contract.ScopeOrdersWrite, false},
			{"DELETE", "/v2/orders/1", contract.ScopeOrdersWrite, false},
			{"POST", "/v2/ip/setIP", "", true},
			{"PUT", "/v2/ip/modifyIP", "", true},
			{"GET", "/v2/ip/setIP", "", true},
			{"GET", "/v2/RenewToken", "", true},
			{"POST", "/v2/killswitch", "", false},
			{"POST", "/v2/edis/tpin", "", false},
			{"POST", "/v2/positions/convert", "", false},
			{"GET", "/v2/ledger", "", false},
		},
		contract.BrokerGroww: {
			{"GET", "/v1/holdings/user", contract.ScopePortfolioRead, false},
			{"GET", "/v1/positions/user", contract.ScopePortfolioRead, false},
			{"GET", "/v1/margins/detail/user", contract.ScopePortfolioRead, false},
			{"GET", "/v1/order/list", contract.ScopeOrdersRead, false},
			{"GET", "/v1/live-data/quote", contract.ScopeMarketDataRead, false},
			{"GET", "/v1/historical/candle/range", contract.ScopeMarketDataRead, false},
			{"POST", "/v1/order/create", contract.ScopeOrdersWrite, false},
			{"POST", "/v1/token/api/access", "", true},
			{"GET", "/v1/token/api/access", "", true},
			{"DELETE", "/v1/order/1", "", false},
			{"GET", "/v1/user/detail", "", false},
		},
	}
	for b, rows := range tables {
		c := conn(t, b, contract.ModeFixture, &stubRT{fn: always(200, `{}`)})
		api := c.Endpoints().APIBase
		for _, r := range rows {
			got := c.Classify(r.method, mustURL(t, api+r.path))
			switch {
			case r.denied:
				if got.Denied == "" || got.Known {
					t.Errorf("%s %s %s = %+v, want an explicit denial", b, r.method, r.path, got)
				}
			case r.scope == "":
				if got.Known || got.Denied != "" {
					t.Errorf("%s %s %s = %+v, want unknown", b, r.method, r.path, got)
				}
			default:
				if !got.Known || got.Scope != r.scope || got.Denied != "" {
					t.Errorf("%s %s %s = %+v, want %s", b, r.method, r.path, got, r.scope)
				}
			}
		}
		// Every write method must map to a write scope, a denial, or nothing:
		// never to a read scope, except where the broker's reads are POSTs.
		for _, r := range rows {
			got := c.Classify(r.method, mustURL(t, api+r.path))
			isReadPost := b == contract.BrokerDhan && r.method == "POST" && got.Scope == contract.ScopeMarketDataRead
			if got.Known && r.method != "GET" && !got.Scope.IsWrite() && !isReadPost {
				t.Errorf("%s %s %s is classified as the read scope %s", b, r.method, r.path, got.Scope)
			}
			if got.Known && r.method == "GET" && got.Scope.IsWrite() {
				t.Errorf("%s GET %s is classified as a write", b, r.path)
			}
		}
	}
}

// A request must be classified as the endpoint that will actually be served.
func TestClassificationRejectsPathTricks(t *testing.T) {
	c := conn(t, contract.BrokerUpstox, contract.ModeFixture, &stubRT{fn: always(200, `{}`)})
	api := c.Endpoints().APIBase
	for _, raw := range []string{
		api + "/v2/user/profile/../../order/place",
		api + "/v2/user/profile/..%2f..%2forder%2fplace",
		api + "/v2/user/profile%2f..%2f..%2forder/place",
		api + "/v2//user/profile",
		api + "/v2/user/profile/",
		api + "/v2/user/./profile",
		api + "/v2/user/profile/%2e%2e/x",
		api + "/v2/user/profile;x=1/../../order/place",
	} {
		got := c.Classify("GET", mustURL(t, raw))
		if got.Known {
			t.Errorf("Classify(%q) = %+v; a non-canonical path was given a scope", raw, got)
		}
	}
	for name, raw := range map[string]string{
		"other host":            "http://127.0.0.1:9999/fixture-broker/upstox/v2/user/profile",
		"other scheme":          "https://" + fxHost + "/fixture-broker/upstox/v2/user/profile",
		"other broker":          fxBase + "/zerodha/user/profile",
		"outside the base":      "http://" + fxHost + "/v2/user/profile",
		"base prefix lookalike": fxBase + "/upstoxx/v2/user/profile",
		"production host":       "https://api.upstox.com/v2/user/profile",
	} {
		if got := c.Classify("GET", mustURL(t, raw)); got.Known {
			t.Errorf("%s: Classify(%q) = %+v", name, raw, got)
		}
	}
	if got := c.Classify("GET", nil); got.Known {
		t.Error("nil URL was classified")
	}
	// A query string does not change the classification.
	if got := c.Classify("GET", mustURL(t, api+"/v2/user/profile?x=/v2/order/place")); !got.Known || got.Scope != contract.ScopeProfileRead {
		t.Errorf("query string changed the classification: %+v", got)
	}
}

func TestExpiryPolicies(t *testing.T) {
	ist := func(y int, m time.Month, d, hh, mm int) time.Time { return time.Date(y, m, d, hh, mm, 0, 0, IST) }
	cases := []struct {
		b        contract.Broker
		issued   time.Time
		want     time.Time
		wantNone bool
	}{
		// Upstox: 03:30 IST the next day, whatever time it was generated.
		{contract.BrokerUpstox, ist(2026, 11, 30, 9, 30), ist(2026, 12, 1, 3, 30), false},
		{contract.BrokerUpstox, ist(2026, 11, 30, 20, 0), ist(2026, 12, 1, 3, 30), false},
		{contract.BrokerUpstox, ist(2026, 11, 30, 2, 30), ist(2026, 11, 30, 3, 30), false},
		{contract.BrokerUpstox, ist(2026, 11, 30, 3, 30), ist(2026, 12, 1, 3, 30), false},
		{contract.BrokerUpstox, ist(2026, 11, 30, 3, 29), ist(2026, 11, 30, 3, 30), false},
		{contract.BrokerUpstox, ist(2026, 12, 31, 23, 59), ist(2027, 1, 1, 3, 30), false},
		// Zerodha and Groww: 06:00 IST.
		{contract.BrokerZerodha, ist(2026, 11, 30, 9, 30), ist(2026, 12, 1, 6, 0), false},
		{contract.BrokerZerodha, ist(2026, 11, 30, 5, 59), ist(2026, 11, 30, 6, 0), false},
		{contract.BrokerZerodha, ist(2026, 11, 30, 6, 0), ist(2026, 12, 1, 6, 0), false},
		{contract.BrokerGroww, ist(2026, 11, 30, 9, 30), ist(2026, 12, 1, 6, 0), false},
		{contract.BrokerGroww, ist(2026, 2, 28, 23, 0), ist(2026, 3, 1, 6, 0), false},
		// Dhan: 24 hours.
		{contract.BrokerDhan, ist(2026, 11, 30, 9, 30), ist(2026, 12, 1, 9, 30), false},
	}
	for _, c := range cases {
		got, ok := conn(t, c.b, contract.ModeFixture, &stubRT{fn: always(200, `{}`)}).ExpiryPolicy(c.issued)
		if !ok || !got.Equal(c.want) {
			t.Errorf("%s issued %s: expiry %s (%v), want %s", c.b, c.issued.Format("2006-01-02 15:04"), got.In(IST).Format("2006-01-02 15:04"), ok, c.want.Format("2006-01-02 15:04"))
		}
		if got.Location() != time.UTC {
			t.Errorf("%s expiry is not in UTC", c.b)
		}
		// The same instant given in UTC produces the same answer.
		if again, _ := conn(t, c.b, contract.ModeFixture, &stubRT{fn: always(200, `{}`)}).ExpiryPolicy(c.issued.UTC()); !again.Equal(got) {
			t.Errorf("%s: the answer depends on the input's time zone", c.b)
		}
	}
	// A sandbox token's 30 days start at generation, which the gateway cannot
	// see, so it offers no policy expiry rather than guessing.
	if _, ok := conn(t, contract.BrokerUpstox, contract.ModeSandbox, &stubRT{fn: always(200, `{}`)}).ExpiryPolicy(fixedNow); ok {
		t.Error("upstox sandbox offered a policy expiry")
	}
}

func jwtWith(payload string) string {
	enc := base64.RawURLEncoding.EncodeToString
	return enc([]byte(`{"alg":"none"}`)) + "." + enc([]byte(payload)) + ".c2lnbmF0dXJl"
}

func TestTokenClaimExpiry(t *testing.T) {
	want := time.Unix(1_796_000_000, 0).UTC()
	ok := map[string]string{
		"seconds":      `{"exp":1796000000}`,
		"milliseconds": `{"exp":1796000000000}`,
		"with others":  `{"sub":"x","iat":1,"exp":1796000000,"aud":["a"]}`,
	}
	for name, p := range ok {
		if got, found := TokenClaimExpiry(jwtWith(p)); !found || !got.Equal(want) {
			t.Errorf("%s: got %v, %v", name, got, found)
		}
	}
	padded := strings.Replace(jwtWith(`{"exp":1796000000}`), ".c2ln", "=.c2ln", 1)
	if got, found := TokenClaimExpiry(padded); !found || !got.Equal(want) {
		t.Errorf("padded payload: %v, %v", got, found)
	}
	bad := []string{
		"", "opaque-token", "a.b", "a.b.c.d", "a.!!!.c",
		jwtWith(`{}`), jwtWith(`{"exp":0}`), jwtWith(`{"exp":-5}`), jwtWith(`{"exp":"soon"}`), jwtWith(`{"exp":1.5e9.1}`),
		jwtWith(`not json`), jwtWith(`{"exp":null}`), jwtWith(`[1796000000]`),
	}
	for _, tok := range bad {
		if got, found := TokenClaimExpiry(tok); found {
			t.Errorf("TokenClaimExpiry(%q) = %v; an unreadable claim must be unknown, not a time", tok, got)
		}
	}
}

func TestParseBrokerTime(t *testing.T) {
	want := time.Date(2026, 12, 1, 4, 0, 0, 0, time.UTC)
	for _, s := range []string{"2026-12-01T09:30:00", "2026-12-01 09:30:00", "2026-12-01T09:30:00+05:30", "2026-12-01T04:00:00Z", " 2026-12-01T09:30:00.000 "} {
		if got, ok := parseBrokerTime(s); !ok || !got.Equal(want) {
			t.Errorf("parseBrokerTime(%q) = %v, %v", s, got, ok)
		}
	}
	for _, s := range []string{"", "tomorrow", "01/12/2026", "1796000000", "2026-13-01T00:00:00"} {
		if got, ok := parseBrokerTime(s); ok {
			t.Errorf("parseBrokerTime(%q) = %v; want unknown", s, got)
		}
	}
}

func TestMaskIP(t *testing.T) {
	for in, want := range map[string]string{
		"203.0.113.10": "203.0.x.x", " 198.51.100.7 ": "198.51.x.x", "": "", "2001:db8:85a3::8a2e:370:7334": "2001:db8:x",
		"not-an-ip": "masked", "203.0.113": "masked", "1.2.3.4.5": "masked",
	} {
		if got := MaskIP(in); got != want {
			t.Errorf("MaskIP(%q) = %q, want %q", in, got, want)
		}
		if got := MaskIP(in); in != "" && strings.Contains(got, "113.10") {
			t.Errorf("MaskIP(%q) = %q exposes the host part", in, got)
		}
	}
}

func probeWith(t *testing.T, b contract.Broker, mode contract.Mode, replies map[string]string) (ProbeResult, []string) {
	t.Helper()
	c := conn(t, b, mode, &stubRT{fn: always(500, `{}`)})
	var called []string
	res := c.Probe(context.Background(), func(_ context.Context, path string) (*Response, error) {
		called = append(called, path)
		body, ok := replies[path]
		switch {
		case !ok:
			return &Response{Status: 503}, nil
		case body == "ERR":
			return nil, contract.Errorf(contract.CodeSourceUnavailable, "unavailable")
		}
		return &Response{Status: 200, Body: []byte(body)}, nil
	})
	return res, called
}

func statusOf(res ProbeResult, name string) contract.CapabilityStatus {
	for _, c := range res.Capabilities {
		if c.Name == name {
			return c.Status
		}
	}
	return "absent"
}

func TestProbes(t *testing.T) {
	t.Run("upstox", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerUpstox, contract.ModeFixture, map[string]string{
			"/v2/user/profile": `{"status":"success","data":{"exchanges":["NSE","bse","NSE",""," NFO ","bad value!"],"products":["D","I"],"order_types":["MARKET","SL-M"],"is_active":true,"ddpi":false}}`})
		if fmt.Sprint(called) != "[/v2/user/profile]" || res.Attempted != 1 || res.Failed != 0 {
			t.Fatalf("called %v, attempted %d, failed %d", called, res.Attempted, res.Failed)
		}
		want := map[string]contract.CapabilityStatus{
			"account.active": contract.CapabilitySupported, "account.ddpi": contract.CapabilityNotEntitled,
			"exchange.NSE": contract.CapabilitySupported, "exchange.BSE": contract.CapabilitySupported, "exchange.NFO": contract.CapabilitySupported,
			"product.D": contract.CapabilitySupported, "order_type.SL-M": contract.CapabilitySupported,
			"exchange.MCX": "absent", "exchange.BAD VALUE!": "absent",
		}
		for name, st := range want {
			if got := statusOf(res, name); got != st {
				t.Errorf("%s = %s, want %s", name, got, st)
			}
		}
		if len(res.Capabilities) != 9 {
			t.Errorf("%d capabilities (duplicates or junk values kept?): %+v", len(res.Capabilities), res.Capabilities)
		}
		if res.StaticIP.Configured != "unknown" || res.StaticIP.Requirement != "unknown" || res.StaticIP.EvidenceSource != "none" || res.StaticIP.CheckedAt != nil {
			t.Errorf("static IP = %+v; nothing was read, so nothing may be claimed", res.StaticIP)
		}
	})
	t.Run("upstox absent fields stay unknown", func(t *testing.T) {
		res, _ := probeWith(t, contract.BrokerUpstox, contract.ModeFixture, map[string]string{"/v2/user/profile": `{"data":{"exchanges":["NSE"]}}`})
		if statusOf(res, "account.active") != contract.CapabilityUnknown || statusOf(res, "account.ddpi") != contract.CapabilityUnknown {
			t.Fatalf("a missing flag was coerced: %+v", res.Capabilities)
		}
	})
	for name, replies := range map[string]map[string]string{
		"unavailable": {}, "error": {"/v2/user/profile": "ERR"}, "unparseable": {"/v2/user/profile": `<html>`},
	} {
		t.Run("upstox "+name, func(t *testing.T) {
			res, _ := probeWith(t, contract.BrokerUpstox, contract.ModeFixture, replies)
			if res.Failed != 1 || len(res.Warnings) == 0 || statusOf(res, "account.active") != contract.CapabilityUnknown {
				t.Fatalf("res = %+v", res)
			}
			for _, c := range res.Capabilities {
				if c.Status == contract.CapabilitySupported {
					t.Errorf("%s reported as supported with no data", c.Name)
				}
			}
		})
	}
	t.Run("upstox sandbox makes no calls", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerUpstox, contract.ModeSandbox, nil)
		if len(called) != 0 || res.Attempted != 0 {
			t.Fatalf("sandbox probe called %v", called)
		}
		if statusOf(res, "api.orders.write") != contract.CapabilitySupported || statusOf(res, "api.profile.read") != contract.CapabilityUnsupported || len(res.Warnings) == 0 {
			t.Fatalf("res = %+v", res)
		}
		for _, c := range res.Capabilities {
			if !strings.HasPrefix(c.Evidence, "documented:") {
				t.Errorf("%s evidence %q claims to be an observation", c.Name, c.Evidence)
			}
		}
	})
	t.Run("zerodha", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerZerodha, contract.ModeFixture, map[string]string{
			"/user/profile": `{"status":"success","data":{"user_id":"FXZ0001","exchanges":["NSE","BSE"],"products":["CNC","MIS"],"order_types":["MARKET","LIMIT"]}}`})
		if fmt.Sprint(called) != "[/user/profile]" || res.Failed != 0 {
			t.Fatalf("called %v failed %d", called, res.Failed)
		}
		if statusOf(res, "exchange.NSE") != contract.CapabilitySupported || statusOf(res, "product.CNC") != contract.CapabilitySupported || statusOf(res, "exchange.MCX") != "absent" {
			t.Fatalf("capabilities = %+v", res.Capabilities)
		}
		// Kite has no API to read the whitelist: required, but unknown.
		if res.StaticIP.Requirement != "required_for_order_apis" || res.StaticIP.Configured != "unknown" || res.StaticIP.EvidenceSource != "none" {
			t.Fatalf("static IP = %+v", res.StaticIP)
		}
		for _, c := range res.Capabilities {
			if strings.Contains(c.Name+c.Detail, "FXZ0001") {
				t.Errorf("the broker user ID is in a capability: %+v", c)
			}
		}
	})
	t.Run("dhan", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerDhan, contract.ModeFixture, map[string]string{
			"/v2/profile":  `{"dhanClientId":"FXD0001","tokenValidity":"30/11/2026 09:30","activeSegment":"Equity, Derivative, Currency Derivative","ddpi":"Active","dataPlan":"Deactive","mtf":"weird"}`,
			"/v2/ip/getIP": `{"primaryIP":"203.0.113.10","secondaryIP":"","modifyDatePrimary":"2026-11-20","modifyDateSecondary":""}`})
		if fmt.Sprint(called) != "[/v2/profile /v2/ip/getIP]" || res.Attempted != 2 || res.Failed != 0 {
			t.Fatalf("called %v attempted %d failed %d", called, res.Attempted, res.Failed)
		}
		want := map[string]contract.CapabilityStatus{
			"account.active": contract.CapabilitySupported, "segment.EQUITY": contract.CapabilitySupported, "segment.DERIVATIVE": contract.CapabilitySupported,
			"segment.CURRENCY_DERIVATIVE": contract.CapabilitySupported, "account.ddpi": contract.CapabilitySupported, "data.api": contract.CapabilityNotEntitled,
		}
		for name, st := range want {
			if got := statusOf(res, name); got != st {
				t.Errorf("%s = %s, want %s", name, got, st)
			}
		}
		ip := res.StaticIP
		if ip.Configured != "yes" || ip.EvidenceSource != "broker_api_read" || ip.PrimaryMasked != "203.0.x.x" || ip.SecondaryMasked != "" ||
			ip.CheckedAt == nil || !ip.CheckedAt.Equal(fixedNow) || ip.Requirement != "required_for_order_apis" {
			t.Fatalf("static IP = %+v", ip)
		}
		raw, _ := json.Marshal(res)
		for _, leak := range []string{"203.0.113.10", "113.10", "FXD0001", "2026-11-20"} {
			if strings.Contains(string(raw), leak) {
				t.Errorf("probe result contains %q: %s", leak, raw)
			}
		}
	})
	t.Run("dhan no IP configured", func(t *testing.T) {
		res, _ := probeWith(t, contract.BrokerDhan, contract.ModeFixture, map[string]string{"/v2/profile": `{}`, "/v2/ip/getIP": `{"primaryIP":"","secondaryIP":""}`})
		if res.StaticIP.Configured != "no" || res.StaticIP.EvidenceSource != "broker_api_read" {
			t.Fatalf("static IP = %+v", res.StaticIP)
		}
		if statusOf(res, "account.ddpi") != contract.CapabilityUnknown || statusOf(res, "data.api") != contract.CapabilityUnknown {
			t.Fatalf("absent flags were coerced: %+v", res.Capabilities)
		}
	})
	t.Run("dhan partial", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerDhan, contract.ModeFixture, map[string]string{"/v2/profile": `{"ddpi":"Active"}`})
		if len(called) != 2 || res.Failed != 1 || res.StaticIP.Configured != "unknown" || res.StaticIP.EvidenceSource != "none" || res.StaticIP.CheckedAt != nil {
			t.Fatalf("called %v res %+v", called, res)
		}
		if statusOf(res, "account.ddpi") != contract.CapabilitySupported {
			t.Fatal("the part that did work was dropped")
		}
		res, _ = probeWith(t, contract.BrokerDhan, contract.ModeFixture, map[string]string{"/v2/ip/getIP": `not json`})
		if res.Failed != 2 || res.StaticIP.Configured != "unknown" || statusOf(res, "account.active") != contract.CapabilityUnknown {
			t.Fatalf("res = %+v", res)
		}
	})
	t.Run("groww makes no calls and claims no observations", func(t *testing.T) {
		res, called := probeWith(t, contract.BrokerGroww, contract.ModeFixture, nil)
		if len(called) != 0 || res.Attempted != 0 {
			t.Fatalf("called %v", called)
		}
		if statusOf(res, "account.active") != contract.CapabilityUnknown || statusOf(res, "segment.COMMODITY") != contract.CapabilityUnknown {
			t.Fatalf("capabilities = %+v", res.Capabilities)
		}
		for _, c := range res.Capabilities {
			if !strings.HasPrefix(c.Evidence, "documented:") {
				t.Errorf("%s evidence %q claims to be an observation", c.Name, c.Evidence)
			}
		}
		if res.StaticIP.Configured != "unknown" || res.StaticIP.EvidenceSource != "none" {
			t.Fatalf("static IP = %+v", res.StaticIP)
		}
	})
}

func TestModesAndEndpoints(t *testing.T) {
	production := map[string]bool{}
	for _, b := range contract.Brokers() {
		for _, m := range []contract.Mode{contract.ModeFixture, contract.ModePaper} {
			if _, ok := DefaultEndpoints(b, m); ok {
				t.Errorf("%s has default endpoints in %s; offline modes must be pointed at a fixture broker", b, m)
			}
			if !ModeSupported(b, m) {
				t.Errorf("%s unsupported in %s", b, m)
			}
		}
		ep, ok := DefaultEndpoints(b, contract.ModeLiveReadOnly)
		if !ok || !strings.HasPrefix(ep.APIBase, "https://") {
			t.Errorf("%s live_read_only endpoints = %+v", b, ep)
		}
		for _, h := range ep.Hosts() {
			production[h] = true
		}
		if got := ModeSupported(b, contract.ModeSandbox); got != (b == contract.BrokerUpstox) {
			t.Errorf("%s sandbox support = %v; only Upstox documents a sandbox", b, got)
		}
		if ModeSupported(b, "live") {
			t.Errorf("%s supports an unknown mode", b)
		}
	}
	// The sandbox never shares a host with production.
	sb, ok := DefaultEndpoints(contract.BrokerUpstox, contract.ModeSandbox)
	if !ok || sb.APIBase != "https://api-sandbox.upstox.com" || sb.AuthBase != "" {
		t.Fatalf("upstox sandbox endpoints = %+v", sb)
	}
	for _, h := range sb.Hosts() {
		if production[h] {
			t.Fatalf("sandbox host %s is also a production host", h)
		}
	}
	for _, b := range []contract.Broker{contract.BrokerZerodha, contract.BrokerDhan, contract.BrokerGroww} {
		if _, ok := DefaultEndpoints(b, contract.ModeSandbox); ok {
			t.Errorf("%s has sandbox endpoints; a production host would be standing in for a sandbox", b)
		}
		_, err := New(b, Config{Mode: contract.ModeSandbox, Endpoints: Endpoints{APIBase: "https://api.example.invalid"}, HTTP: NewClient(HostPolicy{}, nil)})
		if !contract.IsCode(err, contract.CodeModeUnsupported) {
			t.Errorf("New(%s, sandbox) = %v, want MODE_UNSUPPORTED", b, err)
		}
	}
	cl := NewClient(HostPolicy{}, nil)
	for name, c := range map[string]struct {
		b    contract.Broker
		cfg  Config
		want contract.Code
	}{
		"unknown mode":   {contract.BrokerUpstox, Config{Mode: "live", Endpoints: Endpoints{APIBase: "x"}, HTTP: cl}, contract.CodeConfigInvalid},
		"no endpoint":    {contract.BrokerUpstox, Config{Mode: contract.ModeFixture, HTTP: cl}, contract.CodeConfigInvalid},
		"no client":      {contract.BrokerUpstox, Config{Mode: contract.ModeFixture, Endpoints: Endpoints{APIBase: "x"}}, contract.CodeConfigInvalid},
		"unknown broker": {"robinhood", Config{Mode: contract.ModeFixture, Endpoints: Endpoints{APIBase: "x"}, HTTP: cl}, contract.CodeUnknownBroker},
	} {
		if _, err := New(c.b, c.cfg); !contract.IsCode(err, c.want) {
			t.Errorf("%s: got %v, want %s", name, err, c.want)
		}
	}
	fe := FixtureEndpoints(contract.BrokerDhan, "http://127.0.0.1:8787/fixture-broker/")
	if fe.APIBase != "http://127.0.0.1:8787/fixture-broker/dhan" || fmt.Sprint(fe.Hosts()) != "[127.0.0.1:8787]" {
		t.Fatalf("fixture endpoints = %+v", fe)
	}
}

func TestScopeCeilings(t *testing.T) {
	rt := &stubRT{fn: always(200, `{}`)}
	for _, b := range contract.Brokers() {
		for _, s := range conn(t, b, contract.ModeLiveReadOnly, rt).Scopes() {
			if s.IsWrite() {
				t.Errorf("%s offers the write scope %s in live_read_only", b, s)
			}
		}
		if n := len(conn(t, b, contract.ModeLiveReadOnly, rt).Scopes()); n != 4 {
			t.Errorf("%s offers %d scopes in live_read_only, want the 4 read scopes", b, n)
		}
		if n := len(conn(t, b, contract.ModeFixture, rt).Scopes()); n != 5 {
			t.Errorf("%s offers %d scopes in fixture mode", b, n)
		}
	}
	// The Upstox sandbox covers order placement only.
	sb := conn(t, contract.BrokerUpstox, contract.ModeSandbox, rt)
	if fmt.Sprint(sb.Scopes()) != "[orders.write]" {
		t.Fatalf("sandbox scopes = %v", sb.Scopes())
	}
	ctx := context.Background()
	if _, err := sb.StartLogin(ctx, StartRequest{State: "s"}); !contract.IsCode(err, contract.CodeUnsupportedCapability) {
		t.Fatalf("sandbox redirect login: %v", err)
	}
	if err := sb.Revoke(ctx, cred()); !contract.IsCode(err, contract.CodeUnsupportedCapability) {
		t.Fatalf("sandbox revoke: %v", err)
	}
	if rt.count() != 0 {
		t.Fatalf("unsupported sandbox operations made %d calls", rt.count())
	}
}

func TestDescriptorsAreComplete(t *testing.T) {
	ds := Descriptors()
	if len(ds) != len(contract.Brokers()) {
		t.Fatalf("%d descriptors", len(ds))
	}
	for i, d := range ds {
		if i > 0 && ds[i-1].Broker >= d.Broker {
			t.Error("descriptors are not sorted")
		}
		if d.CheckedOn != DocsCheckedOn || d.DisplayName == "" || d.TokenExpiry == "" || d.Revocation == "" || d.Sandbox == "" || d.StaticIP == "" {
			t.Errorf("%s: descriptor has empty fields", d.Broker)
		}
		if _, err := time.Parse("2006-01-02", d.CheckedOn); err != nil {
			t.Errorf("%s: docs_checked_on %q is not a date", d.Broker, d.CheckedOn)
		}
		if len(d.Prerequisites) == 0 || len(d.NotAutomated) == 0 || len(d.Flows) == 0 || len(d.Sources) == 0 {
			t.Errorf("%s: prerequisites, never-automated list, flows and sources are all required", d.Broker)
		}
		for _, s := range d.Sources {
			if u, err := url.Parse(s); err != nil || u.Scheme != "https" || u.Host == "" {
				t.Errorf("%s: source %q is not an https URL", d.Broker, s)
			}
		}
		for _, m := range contract.Modes() {
			text := d.Modes[m]
			if text == "" {
				t.Errorf("%s: no statement for mode %s", d.Broker, m)
			}
			if supported := ModeSupported(d.Broker, m); supported != strings.HasPrefix(text, "supported") {
				t.Errorf("%s/%s: descriptor says %q but ModeSupported is %v", d.Broker, m, text, supported)
			}
		}
		// A live run was never performed, and the descriptor must say so.
		if !strings.Contains(d.Verification, "has not been run against the live broker") {
			t.Errorf("%s: verification statement does not say the live broker is untested", d.Broker)
		}
		implemented := 0
		for _, f := range d.Flows {
			if f.Supported {
				implemented++
			}
			lower := strings.ToLower(f.Name + " " + f.Summary)
			if f.Supported && (strings.Contains(lower, "totp") || strings.Contains(lower, "otp ") || strings.Contains(lower, "password")) {
				t.Errorf("%s: flow %q handles OTPs or passwords and is marked implemented", d.Broker, f.Name)
			}
		}
		if implemented == 0 {
			t.Errorf("%s: no implemented flow", d.Broker)
		}
		c := conn(t, d.Broker, contract.ModeFixture, &stubRT{fn: always(200, `{}`)})
		if c.Binding() != d.StateBinding || c.Descriptor().Broker != d.Broker || c.Broker() != d.Broker || c.Mode() != contract.ModeFixture {
			t.Errorf("%s: connector and descriptor disagree", d.Broker)
		}
	}
}

// docs/broker-matrix.md is generated. If this fails, run
// `go run ./cmd/authgateway brokers --markdown > docs/broker-matrix.md`.
func TestBrokerMatrixDocIsCurrent(t *testing.T) {
	path := filepath.Join("..", "..", "docs", "broker-matrix.md")
	got, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("docs/broker-matrix.md is missing: %v", err)
	}
	if string(got) != MatrixMarkdown() {
		t.Fatal("docs/broker-matrix.md is out of date with the connector descriptors")
	}
	md := MatrixMarkdown()
	for _, b := range contract.Brokers() {
		if !strings.Contains(md, "(`"+string(b)+"`)") {
			t.Errorf("matrix has no section for %s", b)
		}
	}
	if !strings.Contains(md, DocsCheckedOn) {
		t.Error("matrix is not dated")
	}
}

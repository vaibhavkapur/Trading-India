// Package fixturebroker is an offline stand-in for the four brokers. It speaks
// each broker's documented wire format for login, token exchange, logout and a
// few read endpoints, using only synthetic data, so the gateway can be built,
// tested and demonstrated without a network or a real account.
//
// It also records every request it receives, which lets tests prove a negative:
// that a blocked call never reached the broker.
package fixturebroker

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/fixtures"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/detrand"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

// TokenPrefix marks every token the fixture broker mints. The repository
// secret scan treats a persisted value with this prefix as a leak.
const TokenPrefix = "fxtok-"

type pendingReq struct {
	broker      contract.Broker
	redirectURI string
	state       string
	extra       string // Kite redirect_params
	consentID   string
}

type codeRec struct {
	broker      contract.Broker
	redirectURI string
	expiresAt   time.Time
	used        bool
}

type tokenRec struct {
	broker    contract.Broker
	expiresAt time.Time
	revoked   bool
}

type fault struct {
	status    int
	remaining int
}

// Server is the fixture broker.
type Server struct {
	mu       sync.Mutex
	data     fixtures.Brokers
	now      func() time.Time
	rnd      io.Reader
	redirect map[contract.Broker]string
	pending  map[string]*pendingReq
	codes    map[string]*codeRec
	tokens   map[string]*tokenRec
	consents map[string]bool
	hits     map[string]int
	faults   map[string]*fault
	growwOK  bool
	issued   []string
	mux      *http.ServeMux
	// mount is the path prefix the handler is served under, so that the login
	// page's form posts back to the right place in a real browser.
	mount string
}

// New builds a fixture broker. A nil clock means the wall clock.
func New(now func() time.Time) (*Server, error) {
	data, err := fixtures.Load()
	if err != nil {
		return nil, err
	}
	if now == nil {
		now = time.Now
	}
	s := &Server{
		data:     data,
		now:      now,
		rnd:      detrand.New(data.Seed),
		redirect: map[contract.Broker]string{},
		pending:  map[string]*pendingReq{},
		codes:    map[string]*codeRec{},
		tokens:   map[string]*tokenRec{},
		consents: map[string]bool{},
		hits:     map[string]int{},
		faults:   map[string]*fault{},
		growwOK:  data.Brokers["groww"].KeyApproved,
		mux:      http.NewServeMux(),
	}
	s.routes()
	return s, nil
}

// Handler serves the fixture broker.
func (s *Server) Handler() http.Handler { return s.mux }

// SetMountPath tells the fixture broker which path prefix its handler is
// served under (for example "/fixture-broker").
func (s *Server) SetMountPath(prefix string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.mount = strings.TrimSuffix(prefix, "/")
}

// ClockStart is the documented synthetic start time for demos.
func (s *Server) ClockStart() time.Time { return s.data.ClockStart }

// App returns the fixture app credentials for a broker.
func (s *Server) App(b contract.Broker) broker.AppCredentials {
	a := s.data.Brokers[string(b)].App
	return broker.AppCredentials{ClientID: a.ClientID, ClientSecret: redact.NewSecret(a.ClientSecret), BrokerClientID: a.BrokerClientID}
}

// Profile returns the synthetic profile a broker serves, for assertions.
func (s *Server) Profile(b contract.Broker) map[string]any { return s.data.Brokers[string(b)].Profile }

// SetRedirectURL registers the callback URL for brokers that only redirect to
// a pre-registered URL (Kite and Dhan), and pins it for the others.
func (s *Server) SetRedirectURL(b contract.Broker, u string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.redirect[b] = u
}

// SetGrowwApproved simulates the user approving (or not) the Groww key today.
func (s *Server) SetGrowwApproved(ok bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.growwOK = ok
}

// Hits reports how many times an endpoint was called. The key is
// "<broker> <METHOD> <path>", for example "dhan POST /v2/ip/setIP".
func (s *Server) Hits(key string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.hits[key]
}

// TotalHits reports every request received for a broker.
func (s *Server) TotalHits(b contract.Broker) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for k, v := range s.hits {
		if strings.HasPrefix(k, string(b)+" ") {
			n += v
		}
	}
	return n
}

// Fail makes the next n calls to an endpoint return the given status.
func (s *Server) Fail(key string, status, n int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.faults[key] = &fault{status: status, remaining: n}
}

// RevokeAll invalidates every token for a broker, as a master logout would.
func (s *Server) RevokeAll(b contract.Broker) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, t := range s.tokens {
		if t.broker == b {
			t.revoked = true
		}
	}
}

// IssueToken mints a token as if the user had generated it in the broker's
// console, for manual-import flows.
func (s *Server) IssueToken(b contract.Broker, expiresAt time.Time) string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.mintTokenLocked(b, expiresAt)
}

// IssuedSecrets lists every code and token minted so far, for leak tests.
func (s *Server) IssuedSecrets() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]string(nil), s.issued...)
}

func (s *Server) randHex(n int) string {
	b := make([]byte, n)
	_, _ = io.ReadFull(s.rnd, b)
	return hex.EncodeToString(b)
}

func (s *Server) mintTokenLocked(b contract.Broker, expiresAt time.Time) string {
	tok := TokenPrefix + s.randHex(20)
	s.tokens[tok] = &tokenRec{broker: b, expiresAt: expiresAt}
	s.issued = append(s.issued, tok)
	return tok
}

func (s *Server) policyExpiry(b contract.Broker) time.Time {
	now := s.now()
	switch b {
	case contract.BrokerUpstox:
		return broker.NextDailyCutoff(now, 3, 30)
	case contract.BrokerDhan:
		return now.Add(24 * time.Hour)
	default:
		return broker.NextDailyCutoff(now, 6, 0)
	}
}

// Consent plays the part of the user on the broker's login page: it loads the
// authorization URL and approves or denies. It returns the URL the broker
// redirects the browser to.
func (s *Server) Consent(authURL string, approve bool) (string, error) {
	u, err := url.Parse(authURL)
	if err != nil {
		return "", fmt.Errorf("fixture broker: bad authorization URL")
	}
	rec := httptest.NewRecorder()
	s.mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, u.RequestURI(), nil))
	if rec.Code != http.StatusOK {
		return "", fmt.Errorf("fixture broker: login page returned HTTP %d", rec.Code)
	}
	decision := "deny"
	if approve {
		decision = "approve"
	}
	form := url.Values{"req": {rec.Header().Get("X-Fixture-Request")}, "decision": {decision}}
	seg := strings.SplitN(strings.TrimPrefix(u.Path, "/"), "/", 2)[0]
	post := httptest.NewRequest(http.MethodPost, "/"+seg+"/consent", strings.NewReader(form.Encode()))
	post.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	rec2 := httptest.NewRecorder()
	s.mux.ServeHTTP(rec2, post)
	if rec2.Code != http.StatusFound {
		return "", fmt.Errorf("fixture broker: consent returned HTTP %d", rec2.Code)
	}
	return rec2.Header().Get("Location"), nil
}

// Transport returns an http.RoundTripper that serves requests for baseURL
// straight from the fixture broker, in memory. It cannot dial: a request for
// any other host fails. Offline modes use it as their only transport, so they
// are physically unable to reach a network.
func (s *Server) Transport(baseURL string) (http.RoundTripper, error) {
	u, err := url.Parse(baseURL)
	if err != nil || u.Host == "" {
		return nil, fmt.Errorf("fixture broker: bad base URL")
	}
	return &memTransport{srv: s, scheme: u.Scheme, host: u.Host, prefix: strings.TrimSuffix(u.Path, "/")}, nil
}

type memTransport struct {
	srv    *Server
	scheme string
	host   string
	prefix string
}

func (t *memTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	if err := req.Context().Err(); err != nil {
		return nil, err
	}
	rest, ok := strings.CutPrefix(req.URL.Path, t.prefix)
	if req.URL.Scheme != t.scheme || req.URL.Host != t.host || !ok || !strings.HasPrefix(rest, "/") {
		return nil, fmt.Errorf("fixture transport: offline mode cannot reach this host")
	}
	in := req.Clone(req.Context())
	u := *req.URL
	u.Path, u.RawPath = rest, ""
	in.URL = &u
	in.RequestURI = u.RequestURI()
	in.Host = t.host
	if in.Body == nil {
		in.Body = http.NoBody
	}
	rec := httptest.NewRecorder()
	t.srv.mux.ServeHTTP(rec, in)
	resp := rec.Result()
	resp.Request = req
	return resp, nil
}

// route registers a handler and wraps it with hit counting and fault
// injection.
func (s *Server) route(b contract.Broker, method, path string, h http.HandlerFunc) {
	key := string(b) + " " + method + " " + path
	s.mux.HandleFunc(method+" /"+string(b)+path, func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		s.hits[key]++
		f := s.faults[key]
		inject := f != nil && f.remaining > 0
		if inject {
			f.remaining--
		}
		s.mu.Unlock()
		if inject {
			writeJSON(w, f.status, map[string]any{"status": "error", "errorCode": "FIXTURE_FAULT"})
			return
		}
		h(w, r)
	})
}

func (s *Server) routes() {
	const (
		up = contract.BrokerUpstox
		zd = contract.BrokerZerodha
		dh = contract.BrokerDhan
		gr = contract.BrokerGroww
	)
	for _, b := range contract.Brokers() {
		s.route(b, "POST", "/consent", s.consent)
	}

	s.route(up, "GET", "/v2/login/authorization/dialog", s.upstoxDialog)
	s.route(up, "POST", "/v2/login/authorization/token", s.upstoxToken)
	s.route(up, "GET", "/v2/user/profile", s.authed(up, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "success", "data": s.profile(up)})
	}))
	s.route(up, "GET", "/v2/portfolio/long-term-holdings", s.authed(up, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "success", "data": []any{}})
	}))
	s.route(up, "DELETE", "/v2/logout", s.authed(up, func(w http.ResponseWriter, r *http.Request) {
		s.revoke(bearer(r))
		writeJSON(w, 200, map[string]any{"status": "success", "data": true})
	}))
	s.route(up, "POST", "/v3/order/place", s.authed(up, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "success", "data": map[string]any{"order_ids": []string{"FX-ORDER-0001"}}})
	}))

	s.route(zd, "GET", "/connect/login", s.zerodhaLogin)
	s.route(zd, "POST", "/session/token", s.zerodhaToken)
	s.route(zd, "DELETE", "/session/token", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("api_key") != s.data.Brokers["zerodha"].App.ClientID || !s.revoke(r.URL.Query().Get("access_token")) {
			writeJSON(w, 403, map[string]any{"status": "error", "error_type": "TokenException"})
			return
		}
		writeJSON(w, 200, map[string]any{"status": "success", "data": true})
	})
	s.route(zd, "GET", "/user/profile", s.authed(zd, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "success", "data": s.profile(zd)})
	}))
	s.route(zd, "POST", "/orders/regular", s.authed(zd, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "success", "data": map[string]any{"order_id": "FX-ORDER-0002"}})
	}))

	s.route(dh, "POST", "/app/generate-consent", s.dhanGenerateConsent)
	s.route(dh, "GET", "/login/consentApp-login", s.dhanLogin)
	s.route(dh, "GET", "/app/consumeApp-consent", s.dhanConsume)
	s.route(dh, "GET", "/v2/profile", s.authed(dh, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, s.profile(dh))
	}))
	s.route(dh, "GET", "/v2/ip/getIP", s.authed(dh, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, s.data.Brokers["dhan"].StaticIP)
	}))
	changeIP := s.authed(dh, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "SUCCESS", "message": "IP saved"})
	})
	s.route(dh, "POST", "/v2/ip/setIP", changeIP)
	s.route(dh, "PUT", "/v2/ip/modifyIP", changeIP)

	s.route(gr, "POST", "/v1/token/api/access", s.growwToken)
	s.route(gr, "GET", "/v1/holdings/user", s.authed(gr, func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"status": "SUCCESS", "payload": map[string]any{"holdings": []any{}}})
	}))
}

func (s *Server) profile(b contract.Broker) map[string]any {
	fx := s.data.Brokers[string(b)]
	out := map[string]any{}
	for k, v := range fx.Profile {
		out[k] = v
	}
	switch b {
	case contract.BrokerDhan:
		out["dhanClientId"] = fx.UserID
	default:
		out["user_id"] = fx.UserID
		out["user_name"] = "Fixture User"
		out["broker"] = strings.ToUpper(string(b))
	}
	return out
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func bearer(r *http.Request) string {
	return strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
}

func (s *Server) presented(b contract.Broker, r *http.Request) string {
	switch b {
	case contract.BrokerZerodha:
		key, tok, ok := strings.Cut(strings.TrimPrefix(r.Header.Get("Authorization"), "token "), ":")
		if !ok || key != s.data.Brokers["zerodha"].App.ClientID {
			return ""
		}
		return tok
	case contract.BrokerDhan:
		return r.Header.Get("access-token")
	default:
		return bearer(r)
	}
}

// authed rejects requests whose token is unknown, belongs to another broker,
// has been revoked or has passed its expiry on the fixture clock.
func (s *Server) authed(b contract.Broker, h http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		tok := s.presented(b, r)
		s.mu.Lock()
		rec, ok := s.tokens[tok]
		valid := ok && rec.broker == b && !rec.revoked && s.now().Before(rec.expiresAt)
		s.mu.Unlock()
		if !valid {
			writeJSON(w, http.StatusUnauthorized, map[string]any{"status": "error", "errorCode": "FIXTURE_INVALID_TOKEN"})
			return
		}
		h(w, r)
	}
}

func (s *Server) revoke(tok string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	rec, ok := s.tokens[tok]
	if !ok {
		return false
	}
	rec.revoked = true
	return true
}

// loginPage records a pending authorization request and renders the synthetic
// consent page.
func (s *Server) loginPage(w http.ResponseWriter, p *pendingReq) {
	s.mu.Lock()
	id := "fxreq-" + s.randHex(8)
	s.pending[id] = p
	mount := s.mount
	s.mu.Unlock()
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Fixture-Request", id)
	fmt.Fprintf(w, `<!doctype html><meta charset="utf-8"><title>Fixture broker login</title>
<body style="font-family:system-ui;max-width:36rem;margin:3rem auto">
<h1>Synthetic fixture broker: %s</h1>
<p>This is not a real broker. No real account, password or OTP is involved. Choose what the simulated user does.</p>
<form method="post" action="%s/%s/consent">
<input type="hidden" name="req" value="%s">
<button name="decision" value="approve">Approve access</button>
<button name="decision" value="deny">Deny</button>
</form></body>`, html.EscapeString(string(p.broker)), html.EscapeString(mount), html.EscapeString(string(p.broker)), html.EscapeString(id))
}

func badRequest(w http.ResponseWriter, code string) {
	writeJSON(w, http.StatusBadRequest, map[string]any{"status": "error", "errorCode": code})
}

func (s *Server) upstoxDialog(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	s.mu.Lock()
	registered := s.redirect[contract.BrokerUpstox]
	s.mu.Unlock()
	if q.Get("response_type") != "code" || q.Get("client_id") != s.data.Brokers["upstox"].App.ClientID ||
		q.Get("redirect_uri") == "" || (registered != "" && q.Get("redirect_uri") != registered) {
		badRequest(w, "UDAPI100068")
		return
	}
	s.loginPage(w, &pendingReq{broker: contract.BrokerUpstox, redirectURI: q.Get("redirect_uri"), state: q.Get("state")})
}

func (s *Server) zerodhaLogin(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	s.mu.Lock()
	registered := s.redirect[contract.BrokerZerodha]
	s.mu.Unlock()
	if q.Get("v") != "3" || q.Get("api_key") != s.data.Brokers["zerodha"].App.ClientID || registered == "" {
		badRequest(w, "InputException")
		return
	}
	s.loginPage(w, &pendingReq{broker: contract.BrokerZerodha, redirectURI: registered, extra: q.Get("redirect_params")})
}

func (s *Server) dhanAppOK(r *http.Request) bool {
	app := s.data.Brokers["dhan"].App
	return r.Header.Get("app_id") == app.ClientID &&
		subtle.ConstantTimeCompare([]byte(r.Header.Get("app_secret")), []byte(app.ClientSecret)) == 1
}

func (s *Server) dhanGenerateConsent(w http.ResponseWriter, r *http.Request) {
	if !s.dhanAppOK(r) || r.URL.Query().Get("client_id") != s.data.Brokers["dhan"].App.BrokerClientID {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"status": "error", "errorCode": "DH-901"})
		return
	}
	s.mu.Lock()
	id := "fxconsent-" + s.randHex(8)
	s.consents[id] = true
	s.mu.Unlock()
	writeJSON(w, 200, map[string]any{"consentAppId": id, "consentAppStatus": "GENERATED", "status": "success"})
}

func (s *Server) dhanLogin(w http.ResponseWriter, r *http.Request) {
	id := r.URL.Query().Get("consentAppId")
	s.mu.Lock()
	ok := s.consents[id]
	registered := s.redirect[contract.BrokerDhan]
	s.mu.Unlock()
	if !ok || registered == "" {
		badRequest(w, "DH-905")
		return
	}
	s.loginPage(w, &pendingReq{broker: contract.BrokerDhan, redirectURI: registered, consentID: id})
}

// consent handles the simulated user's decision and redirects the browser the
// way each broker does.
func (s *Server) consent(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		badRequest(w, "FIXTURE_BAD_FORM")
		return
	}
	s.mu.Lock()
	p, ok := s.pending[r.PostForm.Get("req")]
	delete(s.pending, r.PostForm.Get("req"))
	var code string
	approve := ok && r.PostForm.Get("decision") == "approve"
	if approve {
		code = "fxcode-" + s.randHex(12)
		s.codes[code] = &codeRec{broker: p.broker, redirectURI: p.redirectURI, expiresAt: s.now().Add(5 * time.Minute)}
		s.issued = append(s.issued, code)
		if p.consentID != "" {
			delete(s.consents, p.consentID)
		}
	}
	s.mu.Unlock()
	if !ok {
		badRequest(w, "FIXTURE_UNKNOWN_REQUEST")
		return
	}
	u, err := url.Parse(p.redirectURI)
	if err != nil {
		badRequest(w, "FIXTURE_BAD_REDIRECT")
		return
	}
	q := u.Query()
	switch p.broker {
	case contract.BrokerUpstox:
		if approve {
			q.Set("code", code)
		} else {
			q.Set("error", "access_denied")
		}
		if p.state != "" {
			q.Set("state", p.state)
		}
	case contract.BrokerZerodha:
		q.Set("action", "login")
		if approve {
			q.Set("status", "success")
			q.Set("request_token", code)
		} else {
			q.Set("status", "cancelled")
		}
		// Kite appends redirect_params unchanged.
		if extra, err := url.ParseQuery(p.extra); err == nil {
			for k, vs := range extra {
				for _, v := range vs {
					q.Add(k, v)
				}
			}
		}
	case contract.BrokerDhan:
		if approve {
			q.Set("tokenId", code)
		}
	default:
		badRequest(w, "FIXTURE_NO_REDIRECT_FLOW")
		return
	}
	u.RawQuery = q.Encode()
	w.Header().Set("Cache-Control", "no-store")
	http.Redirect(w, r, u.String(), http.StatusFound)
}

// redeem consumes a single-use code. Like the real brokers, a code is spent by
// its first use whether or not that use succeeds.
func (s *Server) redeem(b contract.Broker, code, redirectURI string, checkRedirect bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	rec, ok := s.codes[code]
	if !ok || rec.used {
		return false
	}
	rec.used = true
	return rec.broker == b && s.now().Before(rec.expiresAt) && (!checkRedirect || rec.redirectURI == redirectURI)
}

func (s *Server) upstoxToken(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		badRequest(w, "UDAPI100057")
		return
	}
	app := s.data.Brokers["upstox"].App
	f := r.PostForm
	if f.Get("client_id") != app.ClientID || f.Get("client_secret") != app.ClientSecret || f.Get("grant_type") != "authorization_code" {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"status": "error", "errors": []map[string]string{{"errorCode": "UDAPI100069"}}})
		return
	}
	if !s.redeem(contract.BrokerUpstox, f.Get("code"), f.Get("redirect_uri"), true) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"status": "error", "errors": []map[string]string{{"errorCode": "UDAPI100057"}}})
		return
	}
	s.mu.Lock()
	tok := s.mintTokenLocked(contract.BrokerUpstox, s.policyExpiry(contract.BrokerUpstox))
	// The real API also returns a long-lived read-only extended_token. The
	// gateway must discard it; leak tests look for this value.
	ext := "fxext-" + s.randHex(20)
	s.issued = append(s.issued, ext)
	s.mu.Unlock()
	out := s.profile(contract.BrokerUpstox)
	out["access_token"], out["extended_token"] = tok, ext
	writeJSON(w, 200, out)
}

func (s *Server) zerodhaToken(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		badRequest(w, "InputException")
		return
	}
	app := s.data.Brokers["zerodha"].App
	f := r.PostForm
	want := sha256.Sum256([]byte(app.ClientID + f.Get("request_token") + app.ClientSecret))
	okSum := subtle.ConstantTimeCompare([]byte(hex.EncodeToString(want[:])), []byte(f.Get("checksum"))) == 1
	if f.Get("api_key") != app.ClientID || r.Header.Get("X-Kite-Version") != "3" || !okSum ||
		!s.redeem(contract.BrokerZerodha, f.Get("request_token"), "", false) {
		writeJSON(w, http.StatusForbidden, map[string]any{"status": "error", "error_type": "TokenException"})
		return
	}
	s.mu.Lock()
	tok := s.mintTokenLocked(contract.BrokerZerodha, s.policyExpiry(contract.BrokerZerodha))
	s.mu.Unlock()
	data := s.profile(contract.BrokerZerodha)
	data["access_token"], data["api_key"] = tok, app.ClientID
	writeJSON(w, 200, map[string]any{"status": "success", "data": data})
}

func (s *Server) dhanConsume(w http.ResponseWriter, r *http.Request) {
	if !s.dhanAppOK(r) || !s.redeem(contract.BrokerDhan, r.URL.Query().Get("tokenId"), "", false) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"status": "error", "errorCode": "DH-901"})
		return
	}
	exp := s.policyExpiry(contract.BrokerDhan)
	s.mu.Lock()
	tok := s.mintTokenLocked(contract.BrokerDhan, exp)
	s.mu.Unlock()
	writeJSON(w, 200, map[string]any{
		"dhanClientId":   s.data.Brokers["dhan"].UserID,
		"dhanClientName": "Fixture User",
		"accessToken":    tok,
		// Dhan-style local timestamp with no zone.
		"expiryTime": exp.In(broker.IST).Format("2006-01-02T15:04:05"),
	})
}

func (s *Server) growwToken(w http.ResponseWriter, r *http.Request) {
	app := s.data.Brokers["groww"].App
	var body struct {
		KeyType   string `json:"key_type"`
		Checksum  string `json:"checksum"`
		Timestamp string `json:"timestamp"`
	}
	fail := func(status int, code string) {
		writeJSON(w, status, map[string]any{"status": "FAILURE", "error": map[string]any{"code": code}})
	}
	if bearer(r) != app.ClientID || json.NewDecoder(io.LimitReader(r.Body, 1<<16)).Decode(&body) != nil {
		fail(http.StatusUnauthorized, "GA005")
		return
	}
	ts, err := strconv.ParseInt(body.Timestamp, 10, 64)
	want := sha256.Sum256([]byte(app.ClientSecret + body.Timestamp))
	age := s.now().Sub(time.Unix(ts, 0))
	if err != nil || body.KeyType != "approval" || age > 10*time.Minute || age < -10*time.Minute ||
		subtle.ConstantTimeCompare([]byte(hex.EncodeToString(want[:])), []byte(body.Checksum)) != 1 {
		fail(http.StatusBadRequest, "GA001")
		return
	}
	s.mu.Lock()
	approved := s.growwOK
	s.mu.Unlock()
	if !approved {
		fail(http.StatusForbidden, "GA005")
		return
	}
	exp := s.policyExpiry(contract.BrokerGroww)
	s.mu.Lock()
	tok := s.mintTokenLocked(contract.BrokerGroww, exp)
	s.mu.Unlock()
	writeJSON(w, 200, map[string]any{
		"token":       tok,
		"tokenRefId":  "fxref-0001",
		"sessionName": "fixture-session",
		"expiry":      exp.In(broker.IST).Format("2006-01-02T15:04:05"),
		"isActive":    true,
	})
}

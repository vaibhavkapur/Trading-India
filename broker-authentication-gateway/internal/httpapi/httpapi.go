// Package httpapi is the gateway's HTTP surface: liveness and health, metrics,
// the user-facing login redirect and broker callback, and administrative
// endpoints guarded by a bearer token.
//
// It is meant to listen on loopback. Requests are accepted only for known
// Host values, which defeats DNS rebinding; query strings and bodies are never
// logged, because callbacks carry single-use codes there.
package httpapi

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/service"
)

// NonceCookie is the cookie that binds a callback to the browser that started
// the login.
const NonceCookie = "authgw_login_nonce"

// MinAdminTokenLen is the shortest admin token accepted.
const MinAdminTokenLen = 32

const maxBody = 64 << 10

// Options configures the API.
type Options struct {
	Service       *service.Service
	Logger        *slog.Logger
	PublicBaseURL string
	AdminToken    redact.Secret
	ExtraHosts    []string
	// Fixture, when set, is mounted at FixturePath: the synthetic broker's
	// login pages for offline modes.
	Fixture     http.Handler
	FixturePath string
	Descriptors []broker.Descriptor
}

type api struct {
	svc    *service.Service
	log    *slog.Logger
	opts   Options
	hosts  map[string]bool
	secure bool
	admin  [sha256.Size]byte
}

// New builds the handler.
func New(o Options) (http.Handler, error) {
	if o.Service == nil {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "httpapi: a service is required")
	}
	pub, err := url.Parse(o.PublicBaseURL)
	if err != nil || pub.Host == "" {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "httpapi: bad public base URL")
	}
	if !o.AdminToken.IsZero() && len(o.AdminToken.Reveal()) < MinAdminTokenLen {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "httpapi: the admin token must be at least %d characters", MinAdminTokenLen)
	}
	if o.Logger == nil {
		o.Logger = slog.New(slog.NewTextHandler(io.Discard, nil))
	}
	a := &api{svc: o.Service, log: o.Logger, opts: o, hosts: map[string]bool{pub.Host: true}, secure: pub.Scheme == "https"}
	a.admin = sha256.Sum256([]byte(o.AdminToken.Reveal()))
	for _, h := range o.ExtraHosts {
		if h != "" {
			a.hosts[h] = true
		}
	}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("GET /v1/health", a.health)
	mux.HandleFunc("GET /metrics", a.metrics)
	mux.HandleFunc("GET /v1/brokers", a.brokers)
	mux.HandleFunc("GET /v1/login/start", a.loginStart)
	mux.HandleFunc("GET /callback/{broker}", a.callback)

	mux.HandleFunc("GET /v1/accounts", a.adminOnly(a.listAccounts))
	mux.HandleFunc("POST /v1/accounts", a.adminOnly(a.createAccount))
	mux.HandleFunc("GET /v1/accounts/{id}/token", a.adminOnly(a.token))
	mux.HandleFunc("POST /v1/accounts/{id}/key-login", a.adminOnly(a.keyLogin))
	mux.HandleFunc("POST /v1/accounts/{id}/token-import", a.adminOnly(a.tokenImport))
	mux.HandleFunc("POST /v1/accounts/{id}/revoke", a.adminOnly(a.revoke))
	mux.HandleFunc("GET /v1/accounts/{id}/capabilities", a.adminOnly(a.capabilities))
	mux.HandleFunc("POST /v1/accounts/{id}/capabilities/refresh", a.adminOnly(a.capabilitiesRefresh))
	mux.HandleFunc("POST /v1/accounts/{id}/static-ip-attestation", a.adminOnly(a.attestStaticIP))
	mux.HandleFunc("GET /v1/accounts/{id}/handles", a.adminOnly(a.listHandles))
	mux.HandleFunc("POST /v1/accounts/{id}/handles", a.adminOnly(a.grantHandle))
	mux.HandleFunc("DELETE /v1/handles/{id}", a.adminOnly(a.revokeHandle))
	mux.HandleFunc("POST /v1/handles/{id}/check", a.adminOnly(a.checkHandle))
	mux.HandleFunc("GET /v1/audit", a.adminOnly(a.audit))
	mux.HandleFunc("POST /v1/sweep", a.adminOnly(a.sweep))

	if o.Fixture != nil && o.FixturePath != "" {
		mux.Handle(o.FixturePath+"/", o.Fixture)
	}
	return a.wrap(mux), nil
}

// statusWriter records the status for the access log.
type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	if w.status == 0 {
		w.status = code
	}
	w.ResponseWriter.WriteHeader(code)
}

func (w *statusWriter) Write(b []byte) (int, error) {
	if w.status == 0 {
		w.status = http.StatusOK
	}
	return w.ResponseWriter.Write(b)
}

// wrap applies the Host allowlist, body limit, correlation ID, security
// headers, panic recovery and the access log.
func (a *api) wrap(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sw := &statusWriter{ResponseWriter: w}
		ctx := a.svc.EnsureCorrelationID(service.WithCorrelationID(r.Context(), r.Header.Get("X-Correlation-ID")))
		r = r.WithContext(ctx)
		h := sw.Header()
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("Referrer-Policy", "no-referrer")
		h.Set("Cache-Control", "no-store")
		h.Set("X-Frame-Options", "DENY")
		if id := service.CorrelationID(ctx); id != "" {
			h.Set("X-Correlation-ID", id)
		}
		defer func() {
			if rec := recover(); rec != nil {
				a.log.Error("panic in handler", "path", r.URL.Path)
				if sw.status == 0 {
					a.fail(sw, r, contract.Errorf(contract.CodeInternal, "internal error"))
				}
			}
			// Path only: the query can carry a single-use code.
			a.log.Info("http", "method", r.Method, "path", r.URL.Path, "status", sw.status,
				"duration_ms", time.Since(start).Milliseconds(), "cid", service.CorrelationID(ctx))
		}()
		if !a.hosts[r.Host] {
			a.fail(sw, r, contract.Errorf(contract.CodeHostNotAllowed, "unexpected Host header"))
			return
		}
		r.Body = http.MaxBytesReader(sw, r.Body, maxBody)
		next.ServeHTTP(sw, r)
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(v)
}

// StatusFor maps an error code to an HTTP status.
func StatusFor(code contract.Code) int {
	switch code {
	case contract.CodeInvalidInput, contract.CodeUnknownBroker, contract.CodeInvalidState,
		contract.CodeSessionExpired, contract.CodeSessionReplayed, contract.CodeNonceMismatch:
		return http.StatusBadRequest
	case contract.CodeAuthRequired, contract.CodeAuthExpired, contract.CodeAuthRevoked, contract.CodeExpiryUnknown:
		return http.StatusUnauthorized
	case contract.CodePermissionDenied, contract.CodeScopeDenied, contract.CodeWriteBlocked,
		contract.CodeHostNotAllowed, contract.CodeModeMismatch, contract.CodeCallbackDenied:
		return http.StatusForbidden
	case contract.CodeNotFound:
		return http.StatusNotFound
	case contract.CodeConflict, contract.CodeStaleInput:
		return http.StatusConflict
	case contract.CodeModeUnsupported, contract.CodeUnsupportedCapability:
		return http.StatusUnprocessableEntity
	case contract.CodeTooManySessions:
		return http.StatusTooManyRequests
	case contract.CodeTokenExchangeFailed:
		return http.StatusBadGateway
	case contract.CodeSourceUnavailable:
		return http.StatusServiceUnavailable
	}
	return http.StatusInternalServerError
}

type errorBody struct {
	Error struct {
		Code      contract.Code `json:"code"`
		Message   string        `json:"message"`
		Retryable bool          `json:"retryable"`
	} `json:"error"`
	CorrelationID string `json:"correlation_id,omitempty"`
}

// describe turns any error into a code and a message that is safe to show.
// Errors that are not contract errors are reported without their text.
func describe(err error) (contract.Code, string, bool) {
	var ce *contract.Error
	if errors.As(err, &ce) {
		return ce.Code, ce.Message, ce.Retryable
	}
	var mbe *http.MaxBytesError
	if errors.As(err, &mbe) {
		return contract.CodeInvalidInput, "request body is too large", false
	}
	return contract.CodeInternal, "internal error", false
}

func (a *api) fail(w http.ResponseWriter, r *http.Request, err error) {
	var body errorBody
	body.Error.Code, body.Error.Message, body.Error.Retryable = describe(err)
	body.CorrelationID = service.CorrelationID(r.Context())
	writeJSON(w, StatusFor(body.Error.Code), body)
}

func (a *api) adminOnly(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if a.opts.AdminToken.IsZero() {
			a.fail(w, r, contract.Errorf(contract.CodePermissionDenied, "admin endpoints are disabled; no admin token is configured"))
			return
		}
		presented, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		got := sha256.Sum256([]byte(presented))
		if !ok || subtle.ConstantTimeCompare(got[:], a.admin[:]) != 1 {
			w.Header().Set("WWW-Authenticate", "Bearer")
			a.fail(w, r, contract.Errorf(contract.CodePermissionDenied, "admin token required"))
			return
		}
		next(w, r)
	}
}

// decode reads a strict JSON body.
func decode(r *http.Request, v any) error {
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		var mbe *http.MaxBytesError
		if errors.As(err, &mbe) {
			return err
		}
		return contract.Errorf(contract.CodeInvalidInput, "request body is not valid JSON for this endpoint")
	}
	if dec.More() {
		return contract.Errorf(contract.CodeInvalidInput, "request body has trailing data")
	}
	return nil
}

func (a *api) health(w http.ResponseWriter, r *http.Request) {
	rep := a.svc.Health(r.Context())
	status := http.StatusOK
	if rep.Status != "ok" {
		status = http.StatusServiceUnavailable
	}
	writeJSON(w, status, rep)
}

func (a *api) metrics(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	a.svc.WriteMetrics(r.Context(), w)
}

func (a *api) brokers(w http.ResponseWriter, _ *http.Request) {
	available := map[contract.Broker]bool{}
	for _, b := range a.svc.Brokers() {
		available[b] = true
	}
	type entry struct {
		broker.Descriptor
		Available bool `json:"available_in_this_gateway"`
	}
	out := make([]entry, 0, len(a.opts.Descriptors))
	for _, d := range a.opts.Descriptors {
		out = append(out, entry{Descriptor: d, Available: available[d.Broker]})
	}
	writeJSON(w, http.StatusOK, map[string]any{"mode": a.svc.Mode(), "brokers": out})
}

// page renders a small HTML page with no scripts and no external resources.
func page(w http.ResponseWriter, status int, title, body string) {
	h := w.Header()
	h.Set("Content-Type", "text/html; charset=utf-8")
	h.Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
	w.WriteHeader(status)
	fmt.Fprintf(w, `<!doctype html><meta charset="utf-8"><title>%s</title>
<body style="font-family:system-ui;max-width:36rem;margin:3rem auto"><h1>%s</h1><p>%s</p></body>`,
		html.EscapeString(title), html.EscapeString(title), html.EscapeString(body))
}

// loginStart sends the user's browser to the broker. The user signs in there;
// this gateway never asks for a password or an OTP.
func (a *api) loginStart(w http.ResponseWriter, r *http.Request) {
	ticket, err := a.svc.StartLogin(r.Context(), r.URL.Query().Get("account"))
	if err != nil {
		code, msg, _ := describe(err)
		page(w, StatusFor(code), "Login could not start", fmt.Sprintf("%s (%s)", msg, code))
		return
	}
	http.SetCookie(w, &http.Cookie{
		Name: NonceCookie, Value: ticket.Nonce.Reveal(), Path: "/callback/" + string(ticket.Broker),
		Expires: ticket.ExpiresAt, HttpOnly: true, Secure: a.secure, SameSite: http.SameSiteLaxMode,
	})
	// No body: the URL carries the state value and belongs only in the header.
	w.Header().Set("Location", ticket.AuthURL.Reveal())
	w.WriteHeader(http.StatusFound)
}

// callback receives the broker's redirect.
func (a *api) callback(w http.ResponseWriter, r *http.Request) {
	b := contract.Broker(r.PathValue("broker"))
	nonce := ""
	if c, err := r.Cookie(NonceCookie); err == nil {
		nonce = c.Value
	}
	// The cookie is single use whatever the outcome.
	http.SetCookie(w, &http.Cookie{
		Name: NonceCookie, Value: "", Path: "/callback/" + string(b), MaxAge: -1,
		HttpOnly: true, Secure: a.secure, SameSite: http.SameSiteLaxMode,
	})
	tok, err := a.svc.CompleteLogin(r.Context(), b, r.URL.Query(), nonce)
	if err != nil {
		code, msg, _ := describe(err)
		page(w, StatusFor(code), "Authorization was not completed", fmt.Sprintf("%s (%s). No access was granted. Start again from the gateway.", msg, code))
		return
	}
	exp := "unknown"
	if tok.ExpiresAt != nil {
		exp = tok.ExpiresAt.In(broker.IST).Format("2006-01-02 15:04 MST")
	}
	page(w, http.StatusOK, "Authorization complete",
		fmt.Sprintf("The gateway now holds a %s session for account reference %s. It expires at %s, after which you will need to authorize again. You can close this tab.", b, tok.AccountRefID, exp))
}

func (a *api) listAccounts(w http.ResponseWriter, r *http.Request) {
	accts, err := a.svc.Accounts(r.Context())
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"accounts": accts})
}

func (a *api) createAccount(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Broker string `json:"broker"`
		Label  string `json:"label"`
	}
	if err := decode(r, &in); err != nil {
		a.fail(w, r, err)
		return
	}
	b, err := contract.ParseBroker(in.Broker)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	acct, err := a.svc.RegisterAccount(r.Context(), b, in.Label)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"account":   acct,
		"login_url": strings.TrimSuffix(a.opts.PublicBaseURL, "/") + "/v1/login/start?account=" + url.QueryEscape(acct.ID),
	})
}

func (a *api) token(w http.ResponseWriter, r *http.Request) {
	tok, err := a.svc.Token(r.Context(), r.PathValue("id"))
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, tok)
}

func (a *api) keyLogin(w http.ResponseWriter, r *http.Request) {
	tok, err := a.svc.KeyLogin(r.Context(), r.PathValue("id"))
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, tok)
}

func (a *api) tokenImport(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Token     string     `json:"token"`
		ExpiresAt *time.Time `json:"expires_at"`
	}
	if err := decode(r, &in); err != nil {
		a.fail(w, r, err)
		return
	}
	tok, err := a.svc.ImportToken(r.Context(), r.PathValue("id"), redact.NewSecret(in.Token), in.ExpiresAt)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, tok)
}

func (a *api) revoke(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Reason string `json:"reason"`
	}
	if r.ContentLength != 0 {
		if err := decode(r, &in); err != nil {
			a.fail(w, r, err)
			return
		}
	}
	res, err := a.svc.Revoke(r.Context(), r.PathValue("id"), in.Reason)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, res)
}

func (a *api) capabilities(w http.ResponseWriter, r *http.Request) {
	snap, err := a.svc.Capabilities(r.Context(), r.PathValue("id"), false)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, snap)
}

func (a *api) capabilitiesRefresh(w http.ResponseWriter, r *http.Request) {
	snap, err := a.svc.Capabilities(r.Context(), r.PathValue("id"), true)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, snap)
}

func (a *api) attestStaticIP(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Configured bool   `json:"configured"`
		IP         string `json:"ip"`
		Reference  string `json:"reference"`
	}
	if err := decode(r, &in); err != nil {
		a.fail(w, r, err)
		return
	}
	ev, err := a.svc.AttestStaticIP(r.Context(), r.PathValue("id"), in.Configured, in.IP, in.Reference)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, ev)
}

func (a *api) listHandles(w http.ResponseWriter, r *http.Request) {
	if _, err := a.svc.Account(r.Context(), r.PathValue("id")); err != nil {
		a.fail(w, r, err)
		return
	}
	hs, err := a.svc.Handles(r.Context(), r.PathValue("id"))
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"handles": hs})
}

func (a *api) grantHandle(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Consumer   string   `json:"consumer"`
		Scopes     []string `json:"scopes"`
		TTLSeconds int64    `json:"ttl_seconds"`
	}
	if err := decode(r, &in); err != nil {
		a.fail(w, r, err)
		return
	}
	scopes, err := contract.ParseScopes(in.Scopes)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	h, err := a.svc.GrantHandle(r.Context(), r.PathValue("id"), in.Consumer, scopes, time.Duration(in.TTLSeconds)*time.Second)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, h)
}

func (a *api) revokeHandle(w http.ResponseWriter, r *http.Request) {
	if err := a.svc.RevokeHandle(r.Context(), r.PathValue("id"), "admin_request"); err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "revoked"})
}

func (a *api) checkHandle(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Mode     string `json:"mode"`
		Consumer string `json:"consumer"`
		Method   string `json:"method"`
		URL      string `json:"url"`
	}
	if err := decode(r, &in); err != nil {
		a.fail(w, r, err)
		return
	}
	d := a.svc.Check(r.Context(), r.PathValue("id"), service.AccessRequest{Mode: contract.Mode(in.Mode), Consumer: in.Consumer}, strings.ToUpper(in.Method), in.URL)
	writeJSON(w, http.StatusOK, d)
}

func (a *api) audit(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	after, _ := strconv.ParseInt(q.Get("after"), 10, 64)
	limit, _ := strconv.Atoi(q.Get("limit"))
	evs, err := a.svc.Audit(r.Context(), after, limit)
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"events": evs})
}

func (a *api) sweep(w http.ResponseWriter, r *http.Request) {
	res, err := a.svc.Sweep(r.Context())
	if err != nil {
		a.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, res)
}

// Serve runs the API on a loopback listener until the context ends.
func Serve(ctx context.Context, srv *http.Server) error {
	errc := make(chan error, 1)
	go func() { errc <- srv.ListenAndServe() }()
	select {
	case err := <-errc:
		return err
	case <-ctx.Done():
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		return srv.Shutdown(sctx)
	}
}

// Package bff is the only user-facing process: authentication, CSRF, rate
// limiting, account scope and a fixed allowlist of routes. It holds no trading
// logic. Every call it forwards is signed with the service secret and carries
// the authenticated principal; nothing a browser sends can name a different
// principal or reach a route that is not in the table.
package bff

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/svcauth"
)

// Config configures the BFF.
type Config struct {
	Mode            mode.Mode
	DB              *pgxpool.Pool
	CoordinatorURL  string // http://127.0.0.1:8081
	OrchestratorURL string // http://127.0.0.1:8000
	ServiceSecret   []byte
	DevLoginCode    string // fixture dev profile only; generated per installation, never a default
	WebDir          string // built UI (optional)
	AllowedOrigin   string // e.g. http://127.0.0.1:5173 for the dev server; empty = same-origin only
	Client          *http.Client
	RatePerSecond   int
}

type principal struct {
	UserID      string   `json:"user_id"`
	WorkspaceID string   `json:"workspace_id"`
	Roles       []string `json:"roles"`
}

type route struct {
	method, pattern string
	target          string // "coordinator" | "orchestrator"
	path            string // upstream path template; {x} segments are copied from the request
	write           bool
}

// routes is the complete public API (plan section 10). Anything else is 404.
var routes = []route{
	{"GET", "/api/v1/status", "coordinator", "/internal/v1/status", false},
	{"GET", "/api/v1/instruments", "coordinator", "/internal/v1/instruments", false},
	{"GET", "/api/v1/quotes", "coordinator", "/internal/v1/quotes", false},
	{"GET", "/api/v1/connections", "coordinator", "/internal/v1/connections", false},
	{"POST", "/api/v1/connections/{account}/revoke", "coordinator", "/internal/v1/connections/{account}/revoke", true},
	{"POST", "/api/v1/portfolios/refresh", "coordinator", "/internal/v1/portfolios/refresh", true},
	{"GET", "/api/v1/portfolios/{id}", "coordinator", "/internal/v1/portfolios/{id}", false},
	{"POST", "/api/v1/agent/sessions", "orchestrator", "/internal/v1/agent/sessions", true},
	{"POST", "/api/v1/agent/sessions/{id}/messages", "orchestrator", "/internal/v1/agent/sessions/{id}/messages", true},
	{"POST", "/api/v1/proposals", "coordinator", "/internal/v1/proposals", true},
	{"GET", "/api/v1/proposals", "coordinator", "/internal/v1/proposals", false},
	{"GET", "/api/v1/proposals/{id}", "coordinator", "/internal/v1/proposals/{id}", false},
	{"POST", "/api/v1/proposals/{id}/approve", "coordinator", "/internal/v1/proposals/{id}/approve", true},
	{"POST", "/api/v1/orders", "coordinator", "/internal/v1/orders", true},
	{"GET", "/api/v1/orders", "coordinator", "/internal/v1/orders", false},
	{"GET", "/api/v1/orders/{id}", "coordinator", "/internal/v1/orders/{id}", false},
	{"POST", "/api/v1/orders/{id}/cancel", "coordinator", "/internal/v1/orders/{id}/cancel", true},
	{"POST", "/api/v1/orders/{id}/replace", "coordinator", "/internal/v1/orders/{id}/replace", true},
	{"GET", "/api/v1/research/templates", "coordinator", "/internal/v1/research/templates", false},
	{"POST", "/api/v1/research/runs", "coordinator", "/internal/v1/research/runs", true},
	{"GET", "/api/v1/research/runs", "coordinator", "/internal/v1/research/runs", false},
	{"GET", "/api/v1/research/runs/{id}", "coordinator", "/internal/v1/research/runs/{id}", false},
	{"POST", "/api/v1/research/runs/{id}/cancel", "coordinator", "/internal/v1/research/runs/{id}/cancel", true},
	{"GET", "/api/v1/reconciliation/cases", "coordinator", "/internal/v1/reconciliation/cases", false},
	{"POST", "/api/v1/reconciliation/cases/{id}/review", "coordinator", "/internal/v1/reconciliation/cases/{id}/review", true},
	{"POST", "/api/v1/reconciliation/runs", "coordinator", "/internal/v1/reconciliation/runs", true},
	{"GET", "/api/v1/audit/{correlation_id}", "coordinator", "/internal/v1/audit/{correlation_id}", false},
	{"POST", "/api/v1/controls/kill-switch", "coordinator", "/internal/v1/controls/kill-switch", true},
	{"POST", "/api/v1/fixture/advance", "coordinator", "/internal/v1/fixture/advance", true},
}

// Server is the BFF.
type Server struct {
	cfg     Config
	mu      sync.Mutex
	buckets map[string]*bucket
}

type bucket struct {
	tokens float64
	last   time.Time
}

// New builds the BFF handler.
func New(cfg Config) (*Server, error) {
	if len(cfg.ServiceSecret) < 32 {
		return nil, errors.New("bff: service secret must be at least 32 bytes")
	}
	if len(cfg.DevLoginCode) < 8 {
		return nil, errors.New("bff: a generated dev login code is required (run `make up`); there is no default credential")
	}
	if cfg.Mode != mode.Fixture && cfg.Mode != mode.Paper {
		return nil, fmt.Errorf("bff: mode %s is not activated", cfg.Mode)
	}
	if cfg.Client == nil {
		return nil, errors.New("bff: an egress-restricted HTTP client is required")
	}
	if cfg.RatePerSecond == 0 {
		cfg.RatePerSecond = 20
	}
	return &Server{cfg: cfg, buckets: map[string]*bucket{}}, nil
}

func hashHex(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func token() string {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

func writeErr(w http.ResponseWriter, status int, code, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"error": map[string]any{"code": code, "message": msg}})
}

// Handler returns the public HTTP handler.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /api/v1/session", s.login)
	mux.HandleFunc("GET /api/v1/session", s.whoami)
	mux.HandleFunc("DELETE /api/v1/session", s.logout)
	mux.HandleFunc("GET /api/v1/events", s.events)
	for _, rt := range routes {
		rt := rt
		mux.HandleFunc(rt.method+" "+rt.pattern, func(w http.ResponseWriter, r *http.Request) { s.forward(w, r, rt) })
	}
	mux.HandleFunc("/api/", func(w http.ResponseWriter, r *http.Request) { writeErr(w, 404, "NOT_FOUND", "no such endpoint") })
	if s.cfg.WebDir != "" {
		fs := http.FileServer(http.Dir(s.cfg.WebDir))
		mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
			if r.Method != http.MethodGet && r.Method != http.MethodHead {
				writeErr(w, 405, "METHOD_NOT_ALLOWED", "method not allowed")
				return
			}
			if _, err := os.Stat(filepath.Join(s.cfg.WebDir, filepath.Clean("/"+r.URL.Path))); err != nil {
				r.URL.Path = "/" // single-page app fallback
			}
			if strings.HasPrefix(r.URL.Path, "/assets/") {
				w.Header().Set("Cache-Control", "public, max-age=31536000, immutable") // content-hashed file names
			} else {
				w.Header().Set("Cache-Control", "no-cache") // the shell must always point at the current bundle
			}
			fs.ServeHTTP(w, r)
		})
	}
	return s.secure(mux)
}

// secure adds headers, body limits and the origin check to every request.
func (s *Server) secure(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("X-Frame-Options", "DENY")
		h.Set("Referrer-Policy", "no-referrer")
		h.Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
		h.Set("X-Trading-Mode", string(s.cfg.Mode))
		if origin := r.Header.Get("Origin"); origin != "" {
			same := origin == "http://"+r.Host || origin == "https://"+r.Host
			if !same && (s.cfg.AllowedOrigin == "" || origin != s.cfg.AllowedOrigin) {
				writeErr(w, 403, "ORIGIN_DENIED", "cross-origin requests are not accepted")
				return
			}
			if !same {
				h.Set("Access-Control-Allow-Origin", origin)
				h.Set("Access-Control-Allow-Credentials", "true")
				h.Set("Access-Control-Allow-Headers", "Content-Type, X-CSRF-Token, Idempotency-Key, Last-Event-ID")
				h.Set("Access-Control-Allow-Methods", "GET, POST, DELETE")
				h.Set("Vary", "Origin")
			}
		}
		if r.Method == http.MethodOptions {
			w.WriteHeader(204)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 256<<10)
		next.ServeHTTP(w, r)
	})
}

func (s *Server) login(w http.ResponseWriter, r *http.Request) {
	if !s.allow("login:" + clientIP(r)) {
		writeErr(w, 429, "RATE_LIMITED", "too many requests")
		return
	}
	var req struct {
		UserID    string `json:"user_id"`
		LoginCode string `json:"login_code"`
	}
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeErr(w, 400, "INVALID_INPUT", "malformed body")
		return
	}
	var exists bool
	_ = s.cfg.DB.QueryRow(r.Context(), "SELECT EXISTS (SELECT 1 FROM identity.users WHERE user_id=$1)", req.UserID).Scan(&exists)
	codeOK := subtle.ConstantTimeCompare([]byte(hashHex(req.LoginCode)), []byte(hashHex(s.cfg.DevLoginCode))) == 1
	if !exists || !codeOK {
		writeErr(w, 401, "UNAUTHENTICATED", "unknown user or wrong login code")
		return
	}
	sess, csrf := token(), token()
	if _, err := s.cfg.DB.Exec(r.Context(), "INSERT INTO identity.sessions (session_hash, user_id, csrf_hash, expires_at) VALUES ($1,$2,$3, now() + interval '8 hours')",
		hashHex(sess), req.UserID, hashHex(csrf)); err != nil {
		writeErr(w, 503, "UNAVAILABLE", "session store unavailable")
		return
	}
	http.SetCookie(w, &http.Cookie{Name: "iatp_session", Value: sess, Path: "/", HttpOnly: true, SameSite: http.SameSiteStrictMode,
		Secure: r.TLS != nil, MaxAge: 8 * 3600})
	p, _ := s.lookup(r.Context(), sess)
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	_ = json.NewEncoder(w).Encode(map[string]any{"principal": p, "csrf_token": csrf, "mode": s.cfg.Mode})
}

func (s *Server) lookup(ctx context.Context, sess string) (*principal, string) {
	var p principal
	var csrfHash string
	err := s.cfg.DB.QueryRow(ctx, `SELECT u.user_id, u.workspace_id, u.roles, s.csrf_hash FROM identity.sessions s JOIN identity.users u USING (user_id)
		WHERE s.session_hash=$1 AND s.expires_at > now()`, hashHex(sess)).Scan(&p.UserID, &p.WorkspaceID, &p.Roles, &csrfHash)
	if err != nil {
		return nil, ""
	}
	return &p, csrfHash
}

// authenticate resolves the session cookie. For writes it also requires the CSRF token.
func (s *Server) authenticate(w http.ResponseWriter, r *http.Request, write bool) *principal {
	c, err := r.Cookie("iatp_session")
	if err != nil || c.Value == "" {
		writeErr(w, 401, "UNAUTHENTICATED", "sign in first")
		return nil
	}
	p, csrfHash := s.lookup(r.Context(), c.Value)
	if p == nil {
		writeErr(w, 401, "UNAUTHENTICATED", "session expired or unknown")
		return nil
	}
	if write && subtle.ConstantTimeCompare([]byte(hashHex(r.Header.Get("X-CSRF-Token"))), []byte(csrfHash)) != 1 {
		writeErr(w, 403, "CSRF_REQUIRED", "a valid X-CSRF-Token header is required for this request")
		return nil
	}
	if !s.allow("s:" + hashHex(c.Value)[:16]) {
		w.Header().Set("Retry-After", "1")
		writeErr(w, 429, "RATE_LIMITED", "too many requests")
		return nil
	}
	return p
}

func (s *Server) whoami(w http.ResponseWriter, r *http.Request) {
	p := s.authenticate(w, r, false)
	if p == nil {
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"principal": p, "mode": s.cfg.Mode})
}

func (s *Server) logout(w http.ResponseWriter, r *http.Request) {
	if p := s.authenticate(w, r, true); p == nil {
		return
	}
	c, _ := r.Cookie("iatp_session")
	_, _ = s.cfg.DB.Exec(r.Context(), "DELETE FROM identity.sessions WHERE session_hash=$1", hashHex(c.Value))
	http.SetCookie(w, &http.Cookie{Name: "iatp_session", Value: "", Path: "/", MaxAge: -1, HttpOnly: true, SameSite: http.SameSiteStrictMode})
	w.WriteHeader(204)
}

// allow is a per-key token bucket.
func (s *Server) allow(key string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := time.Now()
	b := s.buckets[key]
	rate := float64(s.cfg.RatePerSecond)
	if b == nil {
		if len(s.buckets) > 10000 {
			s.buckets = map[string]*bucket{}
		}
		b = &bucket{tokens: rate * 2, last: now}
		s.buckets[key] = b
	}
	b.tokens += now.Sub(b.last).Seconds() * rate
	if b.tokens > rate*2 {
		b.tokens = rate * 2
	}
	b.last = now
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

func clientIP(r *http.Request) string {
	if i := strings.LastIndex(r.RemoteAddr, ":"); i > 0 {
		return r.RemoteAddr[:i]
	}
	return r.RemoteAddr
}

func (s *Server) upstream(target string) string {
	if target == "orchestrator" {
		return s.cfg.OrchestratorURL
	}
	return s.cfg.CoordinatorURL
}

// call makes one signed upstream request on behalf of p.
func (s *Server) call(ctx context.Context, p *principal, method, target, path, rawQuery string, body []byte, headers http.Header) (*http.Response, error) {
	u, err := url.Parse(s.upstream(target) + path)
	if err != nil {
		return nil, err
	}
	u.RawQuery = rawQuery
	req, err := http.NewRequestWithContext(ctx, method, u.String(), bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	if len(body) > 0 {
		req.Header.Set("Content-Type", "application/json")
	}
	for _, h := range []string{"Idempotency-Key"} {
		if v := headers.Get(h); v != "" {
			req.Header.Set(h, v)
		}
	}
	if err := svcauth.Sign(req, s.cfg.ServiceSecret, "bff", p, body); err != nil {
		return nil, err
	}
	return s.cfg.Client.Do(req)
}

func (s *Server) forward(w http.ResponseWriter, r *http.Request, rt route) {
	p := s.authenticate(w, r, rt.write)
	if p == nil {
		return
	}
	body, err := io.ReadAll(r.Body)
	if err != nil {
		writeErr(w, 413, "TOO_LARGE", "request body too large")
		return
	}
	if rt.write && len(body) > 0 && !strings.HasPrefix(r.Header.Get("Content-Type"), "application/json") {
		writeErr(w, 415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
		return
	}
	path := rt.path
	for _, seg := range []string{"account", "id", "correlation_id"} {
		if v := r.PathValue(seg); v != "" {
			path = strings.ReplaceAll(path, "{"+seg+"}", url.PathEscape(v))
		}
	}
	resp, err := s.call(r.Context(), p, rt.method, rt.target, path, r.URL.RawQuery, body, r.Header)
	if err != nil {
		writeErr(w, 503, "UNAVAILABLE", rt.target+" is unavailable")
		return
	}
	defer resp.Body.Close()
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(resp.StatusCode)
	_, _ = io.Copy(w, io.LimitReader(resp.Body, 32<<20))
}

// events is the resumable SSE stream. The cursor is the workspace's monotone
// event cursor; reconnect with Last-Event-ID or ?after=. If the cursor is older
// than what is retained, a `resnapshot` event tells the client to reload state.
func (s *Server) events(w http.ResponseWriter, r *http.Request) {
	p := s.authenticate(w, r, false)
	if p == nil {
		return
	}
	fl, ok := w.(http.Flusher)
	if !ok {
		writeErr(w, 500, "UNSUPPORTED", "streaming unsupported")
		return
	}
	after := r.URL.Query().Get("after")
	if v := r.Header.Get("Last-Event-ID"); v != "" {
		after = v
	}
	if after == "" {
		after = "0"
	}
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(200)
	fmt.Fprintf(w, "retry: 1500\n\n")
	fl.Flush()
	tick := time.NewTicker(500 * time.Millisecond)
	defer tick.Stop()
	deadline := time.NewTimer(10 * time.Minute) // bounded: the client reconnects with its cursor
	defer deadline.Stop()
	idle := 0
	for {
		// Re-authorise on every poll: a signed-out or expired session stops receiving events.
		c, _ := r.Cookie("iatp_session")
		if cur, _ := s.lookup(r.Context(), c.Value); cur == nil {
			fmt.Fprintf(w, "event: unauthenticated\ndata: {}\n\n")
			fl.Flush()
			return
		}
		resp, err := s.call(r.Context(), p, "GET", "coordinator", "/internal/v1/events", "after="+url.QueryEscape(after), nil, http.Header{})
		if err == nil {
			var page struct {
				Events []struct {
					Cursor int64           `json:"cursor"`
					Event  json.RawMessage `json:"event"`
				} `json:"events"`
				Resnapshot bool `json:"resnapshot_required"`
			}
			_ = json.NewDecoder(resp.Body).Decode(&page)
			resp.Body.Close()
			if page.Resnapshot {
				fmt.Fprintf(w, "event: resnapshot\ndata: {\"reason\":\"cursor expired\"}\n\n")
			}
			for _, e := range page.Events {
				fmt.Fprintf(w, "id: %d\ndata: %s\n\n", e.Cursor, e.Event)
				after = fmt.Sprint(e.Cursor)
			}
			if len(page.Events) == 0 {
				if idle++; idle%20 == 0 {
					fmt.Fprintf(w, ": keep-alive\n\n")
				}
			}
			fl.Flush()
		}
		select {
		case <-r.Context().Done():
			return
		case <-deadline.C:
			return
		case <-tick.C:
		}
	}
}

var _ = pgx.ErrNoRows

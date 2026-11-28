package bff

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"trading-india/trading-terminal/internal/config"
	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
	"trading-india/trading-terminal/internal/services"
	"trading-india/trading-terminal/internal/ws"
)

const (
	sessionCookieName = "terminal_session"
	maxRequestBytes   = 256 << 10 // 256 KiB
)

// Server implements the authenticated BFF HTTP + WebSocket API and serves embedded static UI assets.
type Server struct {
	cfg     config.Config
	svc     *services.TerminalService
	hub     *ws.Hub
	metrics *observability.Registry
	webFS   fs.FS
	mux     *http.ServeMux
	corrSeq atomic.Int64

	rlMu      sync.Mutex
	rlBuckets map[string]*rateBucket
}

type rateBucket struct {
	windowStart time.Time
	count       int
}

func NewServer(cfg config.Config, svc *services.TerminalService, webFS fs.FS) *Server {
	metrics := svc.Metrics()
	hub := ws.NewHub(svc, metrics)
	svc.SetEventSink(hub.Broadcast)

	s := &Server{
		cfg:       cfg,
		svc:       svc,
		hub:       hub,
		metrics:   metrics,
		webFS:     webFS,
		mux:       http.NewServeMux(),
		rlBuckets: make(map[string]*rateBucket),
	}
	s.registerRoutes()
	return s
}

func (s *Server) Hub() *ws.Hub {
	return s.hub
}

func (s *Server) Handler() http.Handler {
	return s.withSecurityHeaders(s.mux)
}

func (s *Server) registerRoutes() {
	s.mux.HandleFunc("/healthz", s.handleHealth)
	s.mux.HandleFunc("/api/v1/auth/session", s.handleAuthSession)
	s.mux.HandleFunc("/api/v1/accounts", s.withAuth("GET /api/v1/accounts", s.handleAccounts))
	s.mux.HandleFunc("/api/v1/accounts/", s.withAuth("GET /api/v1/accounts/{id}", s.handleAccountScoped))
	s.mux.HandleFunc("/api/v1/session", s.withAuth("GET /api/v1/session", s.handleSession))
	s.mux.HandleFunc("/api/v1/orders/preview", s.withAuth("POST /api/v1/orders/preview", s.handleOrderPreview))
	s.mux.HandleFunc("/api/v1/orders/approve", s.withAuth("POST /api/v1/orders/approve", s.handleOrderApprove))
	s.mux.HandleFunc("/api/v1/orders/submit", s.withAuth("POST /api/v1/orders/submit", s.handleOrderSubmit))
	s.mux.HandleFunc("/api/v1/orders/", s.withAuth("POST /api/v1/orders/{id}/cancel", s.handleOrderAction))
	s.mux.HandleFunc("/api/v1/metrics", s.withAuth("GET /api/v1/metrics", s.handleMetrics))
	s.mux.HandleFunc("/api/v1/reports/session", s.withAuth("GET /api/v1/reports/session", s.handleSessionReport))
	s.mux.HandleFunc("/api/v1/ws", s.handleWS)
	s.mux.HandleFunc("/", s.handleStatic)
}

func (s *Server) withSecurityHeaders(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		corrID := strings.TrimSpace(r.Header.Get("X-Correlation-ID"))
		if corrID == "" || len(corrID) > 64 {
			corrID = fmt.Sprintf("req-%06d", s.corrSeq.Add(1))
		}
		w.Header().Set("X-Correlation-ID", corrID)
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy",
			"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'")
		if strings.HasPrefix(r.URL.Path, "/api/") {
			w.Header().Set("Cache-Control", "no-store")
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), ctxKeyCorr, corrID)))
	})
}

type ctxKey int

const ctxKeyCorr ctxKey = 1

func corrFromContext(ctx context.Context) string {
	if v, ok := ctx.Value(ctxKeyCorr).(string); ok && v != "" {
		return v
	}
	return "req-unknown"
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (sr *statusRecorder) WriteHeader(code int) {
	sr.status = code
	sr.ResponseWriter.WriteHeader(code)
}

func (s *Server) withAuth(routeLabel string, next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sr := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		defer func() {
			s.metrics.RecordRequest(routeLabel, sr.status, time.Since(start))
		}()

		if !s.allowRate(r) {
			s.metrics.RecordFailure(domain.ErrRateLimited)
			writeDomainError(sr, domain.NewError(domain.ErrRateLimited, "request rate limit exceeded"))
			return
		}
		if !s.isAuthenticated(r) {
			s.metrics.RecordFailure(domain.ErrUnauthorized)
			writeDomainError(sr, domain.NewError(domain.ErrUnauthorized, "valid session authentication required"))
			return
		}
		next(sr, r)
	}
}

func (s *Server) isAuthenticated(r *http.Request) bool {
	var token string
	if auth := strings.TrimSpace(r.Header.Get("Authorization")); strings.HasPrefix(strings.ToLower(auth), "bearer ") {
		token = strings.TrimSpace(auth[7:])
	}
	if token == "" {
		token = strings.TrimSpace(r.Header.Get("X-Terminal-Session"))
	}
	if token == "" {
		if ck, err := r.Cookie(sessionCookieName); err == nil {
			token = strings.TrimSpace(ck.Value)
		}
	}
	if token == "" && r.URL.Path == "/api/v1/ws" {
		token = strings.TrimSpace(r.URL.Query().Get("token"))
	}
	if token == "" {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(token), []byte(s.cfg.AuthToken)) == 1
}

func (s *Server) allowRate(r *http.Request) bool {
	if s.cfg.RateLimitPerMin <= 0 {
		return true
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	now := time.Now()
	s.rlMu.Lock()
	defer s.rlMu.Unlock()
	b, ok := s.rlBuckets[host]
	if !ok || now.Sub(b.windowStart) >= time.Minute {
		s.rlBuckets[host] = &rateBucket{windowStart: now, count: 1}
		return true
	}
	b.count++
	return b.count <= s.cfg.RateLimitPerMin
}

func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	sess, err := s.svc.GetSessionState(r.Context())
	status := "ok"
	code := http.StatusOK
	if err != nil {
		status = "degraded"
		code = http.StatusServiceUnavailable
	}
	writeJSON(w, code, map[string]interface{}{
		"schema_version": domain.SchemaVersionV1,
		"status":         status,
		"trading_mode":   s.cfg.TradingMode,
		"store_driver":   s.cfg.StoreDriver,
		"live_writes":    false,
		"session":        sess,
		"checked_at":     s.svc.Now().Format(time.RFC3339),
	})
}

func (s *Server) handleAuthSession(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "POST required"))
		return
	}
	var body struct {
		Token string `json:"token"`
	}
	if err := decodeJSON(r, &body); err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	if subtle.ConstantTimeCompare([]byte(strings.TrimSpace(body.Token)), []byte(s.cfg.AuthToken)) != 1 {
		s.metrics.RecordFailure(domain.ErrUnauthorized)
		writeDomainError(w, domain.NewError(domain.ErrUnauthorized, "invalid terminal session token"))
		return
	}
	http.SetCookie(w, &http.Cookie{
		Name:     sessionCookieName,
		Value:    s.cfg.AuthToken,
		Path:     "/",
		HttpOnly: true,
		SameSite: http.SameSiteStrictMode,
		MaxAge:   3600,
	})
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"authenticated": true,
		"trading_mode":  s.cfg.TradingMode,
		"live_writes":   false,
	})
}

func (s *Server) handleAccounts(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "GET required"))
		return
	}
	accounts, err := s.svc.ListAccounts(r.Context())
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"schema_version": domain.SchemaVersionV1,
		"trading_mode":   s.cfg.TradingMode,
		"accounts":       accounts,
	})
}

func (s *Server) handleSession(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "GET required"))
		return
	}
	sess, err := s.svc.GetSessionState(r.Context())
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, sess)
}

func (s *Server) handleAccountScoped(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "GET required"))
		return
	}
	rest := strings.TrimPrefix(r.URL.Path, "/api/v1/accounts/")
	parts := strings.Split(strings.Trim(rest, "/"), "/")
	if len(parts) != 2 {
		writeDomainError(w, domain.NewError(domain.ErrNotFound, "unknown account resource path"))
		return
	}
	accountID, resource := parts[0], parts[1]
	ctx := r.Context()

	switch resource {
	case "watchlist":
		wl, err := s.svc.GetWatchlist(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, wl)
	case "quotes":
		quotes, sess, err := s.svc.GetQuotesForAccount(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]interface{}{
			"schema_version": domain.SchemaVersionV1,
			"account_id":     accountID,
			"session":        sess,
			"quotes":         quotes,
		})
	case "portfolio":
		pf, err := s.svc.GetPortfolio(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, pf)
	case "snapshot":
		snap, err := s.svc.GetSnapshot(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, snap)
	case "blotter":
		orders, err := s.svc.ListBlotter(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]interface{}{
			"schema_version": domain.SchemaVersionV1,
			"account_id":     accountID,
			"orders":         orders,
		})
	case "audit":
		events, err := s.svc.ListAudit(ctx, accountID)
		if err != nil {
			handleServiceErr(w, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]interface{}{
			"schema_version": domain.SchemaVersionV1,
			"account_id":     accountID,
			"events":         events,
		})
	default:
		writeDomainError(w, domain.NewError(domain.ErrNotFound, "unsupported account sub-resource"))
	}
}

func (s *Server) handleOrderPreview(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "POST required"))
		return
	}
	var ticket domain.OrderTicket
	if err := decodeJSON(r, &ticket); err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	preview, err := s.svc.PreviewOrder(r.Context(), ticket, corrFromContext(r.Context()))
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, preview)
}

func (s *Server) handleOrderApprove(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "POST required"))
		return
	}
	var req struct {
		PreviewID  string `json:"preview_id"`
		AccountID  string `json:"account_id"`
		ApprovedBy string `json:"approved_by"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	receipt, err := s.svc.ApprovePreview(r.Context(), req.PreviewID, req.AccountID, req.ApprovedBy, corrFromContext(r.Context()))
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, receipt)
}

func (s *Server) handleOrderSubmit(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "POST required"))
		return
	}
	var req struct {
		ReceiptID string             `json:"receipt_id"`
		Ticket    domain.OrderTicket `json:"ticket"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	entry, err := s.svc.SubmitOrder(r.Context(), req.ReceiptID, req.Ticket, corrFromContext(r.Context()))
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusCreated, entry)
}

func (s *Server) handleOrderAction(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "POST required"))
		return
	}
	rest := strings.TrimPrefix(r.URL.Path, "/api/v1/orders/")
	parts := strings.Split(strings.Trim(rest, "/"), "/")
	if len(parts) != 2 || parts[1] != "cancel" {
		writeDomainError(w, domain.NewError(domain.ErrNotFound, "unknown order action"))
		return
	}
	var req struct {
		AccountID string `json:"account_id"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	entry, err := s.svc.CancelOrder(r.Context(), req.AccountID, parts[0], corrFromContext(r.Context()))
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, entry)
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, s.metrics.Snapshot(s.svc.Now()))
}

func (s *Server) handleSessionReport(w http.ResponseWriter, r *http.Request) {
	accountID := strings.TrimSpace(r.URL.Query().Get("account_id"))
	if accountID == "" {
		accountID = "acc-zerodha-01"
	}
	snap, err := s.svc.GetSnapshot(r.Context(), accountID)
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	audit, err := s.svc.ListAudit(r.Context(), accountID)
	if err != nil {
		handleServiceErr(w, err)
		return
	}
	w.Header().Set("Content-Disposition", fmt.Sprintf(`attachment; filename="synthetic-session-%s.json"`, accountID))
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"schema_version": domain.SchemaVersionV1,
		"report_kind":    "synthetic_terminal_session",
		"disclaimer":     "Synthetic offline paper/fixture session report. No live trades were executed.",
		"snapshot":       snap,
		"audit_events":   audit,
		"metrics":        s.metrics.Snapshot(s.svc.Now()),
	})
}

func (s *Server) handleWS(w http.ResponseWriter, r *http.Request) {
	if !s.isAuthenticated(r) {
		s.metrics.RecordFailure(domain.ErrUnauthorized)
		writeDomainError(w, domain.NewError(domain.ErrUnauthorized, "websocket authentication required"))
		return
	}
	if origin := strings.TrimSpace(r.Header.Get("Origin")); origin != "" && !s.isOriginAllowed(origin) {
		s.metrics.RecordFailure(domain.ErrForbiddenAccount)
		writeDomainError(w, domain.NewError(domain.ErrForbiddenAccount, "websocket origin not permitted"))
		return
	}
	accountID := strings.TrimSpace(r.URL.Query().Get("account_id"))
	if accountID == "" {
		accountID = "acc-zerodha-01"
	}
	reconnect := r.URL.Query().Get("reconnect") == "1" || strings.EqualFold(r.URL.Query().Get("reconnect"), "true")

	conn, err := ws.Upgrade(w, r)
	if err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, err.Error()))
		return
	}
	s.hub.ServeConn(r.Context(), conn, accountID, reconnect)
}

func (s *Server) isOriginAllowed(origin string) bool {
	for _, allowed := range s.cfg.AllowedOrigins {
		if strings.EqualFold(strings.TrimSpace(allowed), origin) {
			return true
		}
	}
	return false
}

func (s *Server) handleStatic(w http.ResponseWriter, r *http.Request) {
	if s.webFS == nil {
		http.NotFound(w, r)
		return
	}
	path := strings.TrimPrefix(r.URL.Path, "/")
	if path == "" || path == "index.html" {
		path = "static/index.html"
	}
	data, err := fs.ReadFile(s.webFS, path)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	switch {
	case strings.HasSuffix(path, ".html"):
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
	case strings.HasSuffix(path, ".js"):
		w.Header().Set("Content-Type", "application/javascript; charset=utf-8")
	case strings.HasSuffix(path, ".css"):
		w.Header().Set("Content-Type", "text/css; charset=utf-8")
	case strings.HasSuffix(path, ".json"):
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
	}
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(data)
}

func decodeJSON(r *http.Request, dst interface{}) error {
	defer r.Body.Close()
	limited := io.LimitReader(r.Body, maxRequestBytes)
	dec := json.NewDecoder(limited)
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return fmt.Errorf("invalid json payload: %w", err)
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, payload interface{}) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeDomainError(w http.ResponseWriter, derr *domain.DomainError) {
	writeJSON(w, domain.HTTPStatus(derr.Code), map[string]interface{}{
		"schema_version": domain.SchemaVersionV1,
		"error":          derr,
	})
}

func handleServiceErr(w http.ResponseWriter, err error) {
	var derr *domain.DomainError
	if errors.As(err, &derr) {
		writeDomainError(w, derr)
		return
	}
	writeDomainError(w, domain.NewError(domain.ErrSourceUnavailable, err.Error()))
}

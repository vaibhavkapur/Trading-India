// Package httpapi exposes the gate over HTTP.
//
// The route table is the write surface of the whole system, so it is kept in
// one place (Routes) and asserted on by tests. There is deliberately no route
// that places, modifies or cancels an order: POST /v1/executions redeems a
// human approval, and that is the only path to the venue's order write.
package httpapi

import (
	"bytes"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/gate"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/metrics"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/venue"
)

const maxBody = 1 << 20 // 1 MiB

// Credential maps a bearer token to a principal.
type Credential struct {
	Token     string
	Principal gate.Principal
}

// Route describes one endpoint.
type Route struct {
	Method string
	Path   string
	// Auth is "none" or "bearer".
	Auth string
	// Effect classifies what the route can change: "read", "audit-append",
	// "proposal", "approval", "order" or "admin".
	Effect string
}

// Routes is the complete, ordered route table.
func Routes() []Route {
	return []Route{
		{"GET", "/healthz", "none", "read"},
		{"GET", "/metrics", "none", "read"},
		{"GET", "/v1/time", "none", "read"},
		{"GET", "/v1/policy", "bearer", "read"},

		{"POST", "/v1/proposals", "bearer", "proposal"},
		{"GET", "/v1/proposals", "bearer", "read"},
		{"GET", "/v1/proposals/{id}", "bearer", "read"},
		{"POST", "/v1/approvals", "bearer", "approval"},
		{"POST", "/v1/executions", "bearer", "order"},
		{"GET", "/v1/executions/{id}", "bearer", "read"},

		{"POST", "/v1/audit/events", "bearer", "audit-append"},
		{"GET", "/v1/audit/events", "bearer", "read"},
		{"GET", "/v1/audit/verify", "bearer", "read"},
		{"GET", "/v1/audit/reconstruct", "bearer", "read"},

		{"POST", "/v1/kill-switch", "bearer", "admin"},

		// Read-only tools. These are everything an agent can observe.
		{"GET", "/sandbox/v1/instruments", "bearer", "read"},
		{"GET", "/sandbox/v1/quotes/{key}", "bearer", "read"},
		{"GET", "/sandbox/v1/funds", "bearer", "read"},
		{"GET", "/sandbox/v1/holdings", "bearer", "read"},
		{"GET", "/sandbox/v1/positions", "bearer", "read"},
		{"GET", "/sandbox/v1/orders", "bearer", "read"},

		// Fixture controls: fixture mode only.
		{"POST", "/fixture/v1/clock/advance", "bearer", "admin"},
		{"POST", "/fixture/v1/faults", "bearer", "admin"},
		{"POST", "/fixture/v1/reset", "bearer", "admin"},
	}
}

// Server is the HTTP front of a gate.Service.
type Server struct {
	svc     *gate.Service
	creds   []Credential
	metrics *metrics.Registry
	log     *slog.Logger
	mux     *http.ServeMux
}

// New builds the server and registers every route in Routes.
func New(svc *gate.Service, creds []Credential, m *metrics.Registry, log *slog.Logger) *Server {
	s := &Server{svc: svc, creds: creds, metrics: m, log: log, mux: http.NewServeMux()}
	m.Describe("gate_http_requests_total", "counter", "HTTP requests, by route and status code.")
	m.Describe("gate_http_request_seconds", "histogram", "HTTP request duration, by route.")
	handlers := map[string]func(http.ResponseWriter, *http.Request, gate.Principal){
		"GET /healthz":                   s.health,
		"GET /metrics":                   s.promMetrics,
		"GET /v1/time":                   s.now,
		"GET /v1/policy":                 s.policy,
		"POST /v1/proposals":             s.registerProposal,
		"GET /v1/proposals":              s.listProposals,
		"GET /v1/proposals/{id}":         s.getProposal,
		"POST /v1/approvals":             s.decide,
		"POST /v1/executions":            s.execute,
		"GET /v1/executions/{id}":        s.getExecution,
		"POST /v1/audit/events":          s.appendAudit,
		"GET /v1/audit/events":           s.auditEvents,
		"GET /v1/audit/verify":           s.auditVerify,
		"GET /v1/audit/reconstruct":      s.reconstruct,
		"POST /v1/kill-switch":           s.killSwitch,
		"GET /sandbox/v1/instruments":    s.instruments,
		"GET /sandbox/v1/quotes/{key}":   s.quote,
		"GET /sandbox/v1/funds":          s.funds,
		"GET /sandbox/v1/holdings":       s.holdings,
		"GET /sandbox/v1/positions":      s.positions,
		"GET /sandbox/v1/orders":         s.orders,
		"POST /fixture/v1/clock/advance": s.advanceClock,
		"POST /fixture/v1/faults":        s.setFaults,
		"POST /fixture/v1/reset":         s.reset,
	}
	for _, r := range Routes() {
		pattern := r.Method + " " + r.Path
		h, ok := handlers[pattern]
		if !ok {
			panic("httpapi: route without a handler: " + pattern)
		}
		s.mux.Handle(pattern, s.wrap(r, h))
	}
	if len(handlers) != len(Routes()) {
		panic("httpapi: a handler exists that is not in the route table")
	}
	return s
}

// ServeHTTP implements http.Handler.
func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if _, pattern := s.mux.Handler(r); pattern == "" {
		writeError(w, contract.E(http.StatusNotFound, contract.CodeNotFound, "no such endpoint"))
		return
	}
	s.mux.ServeHTTP(w, r)
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

func (s *Server) authenticate(r *http.Request) (gate.Principal, bool) {
	header := r.Header.Get("Authorization")
	token, ok := strings.CutPrefix(header, "Bearer ")
	if !ok || token == "" {
		return gate.Principal{}, false
	}
	// Compare against every credential so timing does not reveal which matched.
	var matched gate.Principal
	found := false
	for _, c := range s.creds {
		if subtle.ConstantTimeCompare([]byte(token), []byte(c.Token)) == 1 {
			matched, found = c.Principal, true
		}
	}
	return matched, found
}

func (s *Server) wrap(route Route, h func(http.ResponseWriter, *http.Request, gate.Principal)) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		sw := &statusWriter{ResponseWriter: w, status: http.StatusOK}
		sw.Header().Set("Cache-Control", "no-store")
		sw.Header().Set("X-Content-Type-Options", "nosniff")
		var pr gate.Principal
		authorised := true
		if route.Auth == "bearer" {
			pr, authorised = s.authenticate(r)
		}
		if authorised {
			r.Body = http.MaxBytesReader(sw, r.Body, maxBody)
			h(sw, r, pr)
		} else {
			writeError(sw, contract.E(http.StatusUnauthorized, contract.CodeUnauthenticated, "a valid bearer token is required"))
		}
		elapsed := time.Since(started)
		pattern := route.Method + " " + route.Path
		s.metrics.Inc("gate_http_requests_total", "route", pattern, "code", strconv.Itoa(sw.status))
		s.metrics.Observe("gate_http_request_seconds", elapsed.Seconds(), "route", pattern)
		// Logs carry the route pattern, never the raw path, query, body or headers.
		s.log.Info("request", "route", pattern, "status", sw.status, "duration_ms", elapsed.Milliseconds(),
			"principal_kind", pr.Kind, "effect", route.Effect)
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	raw, err := contract.MarshalJSON(v)
	if err != nil {
		http.Error(w, `{"error":{"code":"INTERNAL","message":"could not encode the response"}}`, http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_, _ = w.Write(append(raw, '\n'))
}

func writeError(w http.ResponseWriter, e *contract.Error) {
	writeJSON(w, e.Status, map[string]any{"error": e})
}

// decode reads a JSON body strictly: unknown fields, trailing data and
// oversized bodies are all refused.
func decode(r *http.Request, v any) *contract.Error {
	raw, err := io.ReadAll(r.Body)
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			return contract.E(http.StatusRequestEntityTooLarge, contract.CodePayloadTooLarge, "request body is too large")
		}
		return contract.E(http.StatusBadRequest, contract.CodeInvalidRequest, "could not read the request body")
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return contract.E(http.StatusBadRequest, contract.CodeInvalidRequest, "request body is not valid: %s", err.Error())
	}
	if dec.More() {
		return contract.E(http.StatusBadRequest, contract.CodeInvalidRequest, "request body has trailing data")
	}
	return nil
}

func respond[T any](w http.ResponseWriter, status int, v T, e *contract.Error) {
	if e != nil {
		writeError(w, e)
		return
	}
	writeJSON(w, status, v)
}

func (s *Server) health(w http.ResponseWriter, _ *http.Request, _ gate.Principal) {
	h := s.svc.Health()
	status := http.StatusOK
	if h.Status != "ok" {
		status = http.StatusServiceUnavailable
	}
	writeJSON(w, status, h)
}

func (s *Server) promMetrics(w http.ResponseWriter, _ *http.Request, _ gate.Principal) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	s.metrics.Write(w)
}

func (s *Server) now(w http.ResponseWriter, _ *http.Request, _ gate.Principal) {
	account, principal := s.svc.Account()
	writeJSON(w, http.StatusOK, map[string]any{
		"schema_version": contract.SchemaVersion, "now": s.svc.Now(), "mode": s.svc.Mode(),
		"account_id": account, "principal_id": principal,
	})
}

func (s *Server) policy(w http.ResponseWriter, _ *http.Request, _ gate.Principal) {
	writeJSON(w, http.StatusOK, s.svc.Policy())
}

func (s *Server) registerProposal(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var p contract.OrderProposal
	if e := decode(r, &p); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.Register(pr, p)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) listProposals(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Proposals(pr)
	respond(w, http.StatusOK, map[string]any{"proposals": v}, e)
}

func (s *Server) getProposal(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	v, e := s.svc.Proposal(pr, r.PathValue("id"))
	respond(w, http.StatusOK, v, e)
}

func (s *Server) decide(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var req gate.DecideRequest
	if e := decode(r, &req); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.Decide(pr, req)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) execute(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var req gate.ExecuteRequest
	if e := decode(r, &req); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.Execute(pr, req)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) getExecution(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	v, e := s.svc.Execution(pr, r.PathValue("id"))
	respond(w, http.StatusOK, v, e)
}

func (s *Server) appendAudit(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var ev gate.AgentEvent
	if e := decode(r, &ev); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.AppendAgentEvent(pr, ev)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) auditEvents(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	q := r.URL.Query()
	v, e := s.svc.AuditEvents(pr, audit.Filter{
		CorrelationID: q.Get("correlation_id"), ProposalID: q.Get("proposal_id"), TypePrefix: q.Get("type_prefix"),
	})
	respond(w, http.StatusOK, map[string]any{"events": v}, e)
}

func (s *Server) auditVerify(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.AuditVerify(pr)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) reconstruct(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	v, e := s.svc.Reconstruct(pr, r.URL.Query().Get("proposal_id"))
	respond(w, http.StatusOK, v, e)
}

func (s *Server) killSwitch(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var req struct {
		Active *bool `json:"active"`
	}
	if e := decode(r, &req); e != nil {
		writeError(w, e)
		return
	}
	if req.Active == nil {
		writeError(w, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidField, "active is required").With("field", "active"))
		return
	}
	v, e := s.svc.SetKillSwitch(pr, *req.Active)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) instruments(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	q := r.URL.Query()
	v, e := s.svc.SearchInstruments(pr, q.Get("query"), q.Get("exchange"))
	respond(w, http.StatusOK, v, e)
}

func (s *Server) quote(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	v, e := s.svc.Quote(pr, r.PathValue("key"))
	respond(w, http.StatusOK, v, e)
}

func (s *Server) funds(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Funds(pr)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) holdings(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Holdings(pr)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) positions(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Positions(pr)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) orders(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Orders(pr)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) advanceClock(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var req struct {
		Seconds int64 `json:"seconds"`
	}
	if e := decode(r, &req); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.AdvanceClock(pr, req.Seconds)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) setFaults(w http.ResponseWriter, r *http.Request, pr gate.Principal) {
	var f venue.Faults
	if e := decode(r, &f); e != nil {
		writeError(w, e)
		return
	}
	v, e := s.svc.SetFaults(pr, f)
	respond(w, http.StatusOK, v, e)
}

func (s *Server) reset(w http.ResponseWriter, _ *http.Request, pr gate.Principal) {
	v, e := s.svc.Reset(pr)
	respond(w, http.StatusOK, v, e)
}

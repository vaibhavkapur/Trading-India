package api

import (
	"context"
	"encoding/json"
	"net/http"
	"time"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/observability"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

// Server exposes health, Prometheus metrics, and routing/paper-execution HTTP endpoints.
type Server struct {
	Mode        domain.ExecutionMode
	Engine      *router.Engine
	Gateway     *gateway.PaperGateway
	Store       store.JournalStore
	Snapshot    domain.RoutingSnapshot
	Metrics     *observability.Metrics
	Logger      *observability.RedactedLogger
	EvalTimeout time.Duration
}

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", s.handleHealthz)
	mux.HandleFunc("/metrics", s.handleMetrics)
	mux.HandleFunc("/v1/route", s.handleRoute)
	mux.HandleFunc("/v1/execute", s.handleExecute)
	return mux
}

func (s *Server) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	payload := map[string]any{
		"status":         "ok",
		"schema_version": domain.SchemaVersionV1,
		"execution_mode": s.Mode,
		"accounts_count": len(s.Snapshot.Accounts),
		"quotes_count":   len(s.Snapshot.Quotes),
		"fees_count":     len(s.Snapshot.FeeSchedules),
		"decisions_saved": func() int {
			if s.Store == nil {
				return 0
			}
			return s.Store.DecisionCount()
		}(),
		"live_execution_enabled": false,
		"timestamp_utc":          time.Now().UTC().Format(time.RFC3339Nano),
	}
	writeJSON(w, http.StatusOK, payload)
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	_, _ = w.Write([]byte(s.Metrics.RenderPrometheus()))
}

func (s *Server) handleRoute(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	defer r.Body.Close()

	var req domain.RouteRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, domain.NewError(domain.ErrInvalidInput, "malformed JSON request body"))
		return
	}
	if req.ExecutionMode == "" {
		req.ExecutionMode = s.Mode
	}

	timeout := s.EvalTimeout
	if timeout <= 0 {
		timeout = 250 * time.Millisecond
	}
	ctx, cancel := context.WithTimeout(r.Context(), timeout)
	defer cancel()

	start := time.Now()
	dec := s.Engine.Route(ctx, req, s.Snapshot)
	elapsed := time.Since(start)
	s.Metrics.ObserveDecision(dec, elapsed)
	if s.Store != nil {
		_ = s.Store.SaveDecision(dec)
	}
	s.Logger.Info(dec.CorrelationID, "route_evaluated", map[string]any{
		"decision_id": dec.DecisionID,
		"status":      dec.Status,
		"error_code":  dec.ErrorCode,
		"duration_us": elapsed.Microseconds(),
	})

	status := http.StatusOK
	if dec.Status == domain.StatusRejected {
		status = http.StatusBadRequest
	}
	writeJSON(w, status, dec)
}

func (s *Server) handleExecute(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	defer r.Body.Close()

	var req domain.RouteRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, domain.NewError(domain.ErrInvalidInput, "malformed JSON request body"))
		return
	}
	if req.ExecutionMode == "" {
		req.ExecutionMode = s.Mode
	}

	timeout := s.EvalTimeout
	if timeout <= 0 {
		timeout = 250 * time.Millisecond
	}
	ctx, cancel := context.WithTimeout(r.Context(), timeout)
	defer cancel()

	start := time.Now()
	dec := s.Engine.Route(ctx, req, s.Snapshot)
	elapsed := time.Since(start)
	s.Metrics.ObserveDecision(dec, elapsed)

	rep := s.Gateway.Execute(ctx, dec)
	s.Metrics.ObserveDispatch(rep)
	s.Logger.Info(dec.CorrelationID, "route_executed", map[string]any{
		"decision_id":      dec.DecisionID,
		"final_state":      rep.FinalState,
		"ambiguous_locked": rep.AmbiguousLocked,
		"error_code":       rep.ErrorCode,
	})

	status := http.StatusOK
	if dec.Status == domain.StatusRejected || rep.ErrorCode == domain.ErrPermissionDenied {
		status = http.StatusBadRequest
	} else if rep.ErrorCode == domain.ErrAmbiguousAckNoReroute {
		status = http.StatusConflict
	}
	writeJSON(w, status, map[string]any{
		"decision":         dec,
		"execution_report": rep,
	})
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(payload)
}

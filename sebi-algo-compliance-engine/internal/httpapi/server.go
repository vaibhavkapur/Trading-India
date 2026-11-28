// Package httpapi provides a bounded, structured JSON HTTP API and Prometheus
// /metrics endpoint for the SEBI Retail Algo Compliance Engine.
package httpapi

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
)

const maxRequestBodyBytes = 1 << 20 // 1 MiB bounded request size

// Server exposes compliance endpoints over HTTP.
type Server struct {
	eng *engine.Engine
	mux *http.ServeMux
}

// New constructs a configured HTTP handler for eng.
func New(eng *engine.Engine) *Server {
	s := &Server{
		eng: eng,
		mux: http.NewServeMux(),
	}
	s.routes()
	return s
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	s.mux.ServeHTTP(w, r.WithContext(ctx))
}

func (s *Server) routes() {
	s.mux.HandleFunc("GET /healthz", s.handleHealth)
	s.mux.HandleFunc("GET /metrics", s.eng.Metrics().Handler())
	s.mux.HandleFunc("GET /v1/sources", s.handleSources)
	s.mux.HandleFunc("GET /v1/policies", s.handlePolicies)
	s.mux.HandleFunc("POST /v1/policies/review", s.handlePolicyReview)
	s.mux.HandleFunc("POST /v1/evaluate", s.handleEvaluate)
	s.mux.HandleFunc("POST /v1/kill-switch", s.handleKillSwitch)
	s.mux.HandleFunc("GET /v1/audit/verify", s.handleAuditVerify)
	s.mux.HandleFunc("GET /v1/audit/records", s.handleAuditRecords)
}

func (s *Server) handleHealth(w http.ResponseWriter, _ *http.Request) {
	h := s.eng.Health()
	code := http.StatusOK
	if h.Status != "healthy" {
		code = http.StatusServiceUnavailable
	}
	writeJSON(w, code, h)
}

func (s *Server) handleSources(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, s.eng.Sources().Raw())
}

func (s *Server) handlePolicies(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"count":    len(s.eng.Policies().List()),
		"policies": s.eng.Policies().List(),
	})
}

func (s *Server) handleEvaluate(w http.ResponseWriter, r *http.Request) {
	var req engine.EvaluateRequest
	if err := decodeBoundedJSON(r, &req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{
			"code":  domain.CodeInvalidInput,
			"error": err.Error(),
		})
		return
	}
	dec := s.eng.Evaluate(r.Context(), req)
	status := http.StatusOK
	if dec.Verdict == domain.VerdictDeny {
		status = http.StatusForbidden
		if dec.HasErrorCode(domain.CodeInvalidInput) {
			status = http.StatusBadRequest
		} else if dec.HasErrorCode(domain.CodeRateLimitExceeded) || dec.HasErrorCode(domain.CodeCrossBrokerLimitExceeded) {
			status = http.StatusTooManyRequests
		}
	}
	writeJSON(w, status, dec)
}

type policyReviewRequest struct {
	BaselinePolicyID  string                `json:"baseline_policy_id,omitempty"`
	CandidatePolicyID string                `json:"candidate_policy_id,omitempty"`
	Baseline          *domain.PolicyVersion `json:"baseline,omitempty"`
	Candidate         *domain.PolicyVersion `json:"candidate,omitempty"`
}

func (s *Server) handlePolicyReview(w http.ResponseWriter, r *http.Request) {
	var req policyReviewRequest
	if err := decodeBoundedJSON(r, &req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"code": domain.CodeInvalidInput, "error": err.Error()})
		return
	}

	var base, cand domain.PolicyVersion
	if req.Baseline != nil {
		base = *req.Baseline
	} else {
		p, ok := s.eng.Policies().Get(req.BaselinePolicyID)
		if !ok {
			writeJSON(w, http.StatusNotFound, map[string]any{"code": domain.CodePolicyMissing, "error": "baseline policy not found"})
			return
		}
		base = p
	}
	if req.Candidate != nil {
		cand = *req.Candidate
	} else {
		p, ok := s.eng.Policies().Get(req.CandidatePolicyID)
		if !ok {
			writeJSON(w, http.StatusNotFound, map[string]any{"code": domain.CodePolicyMissing, "error": "candidate policy not found"})
			return
		}
		cand = p
	}
	if err := base.Validate(); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"code": domain.CodeOf(err), "error": err.Error()})
		return
	}
	if err := cand.Validate(); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"code": domain.CodeOf(err), "error": err.Error()})
		return
	}
	rep, err := policy.ReviewChange(base, cand, time.Now().UTC())
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"code": domain.CodeOf(err), "error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, rep)
}

type killSwitchRequest struct {
	GlobalActive  bool   `json:"global_active"`
	Reason        string `json:"reason"`
	Actor         string `json:"actor"`
	CorrelationID string `json:"correlation_id"`
}

func (s *Server) handleKillSwitch(w http.ResponseWriter, r *http.Request) {
	var req killSwitchRequest
	if err := decodeBoundedJSON(r, &req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"code": domain.CodeInvalidInput, "error": err.Error()})
		return
	}
	if req.CorrelationID == "" {
		req.CorrelationID = "corr-ks-api"
	}
	if req.Actor == "" {
		req.Actor = "operator"
	}
	st, err := s.eng.SetGlobalKillSwitch(req.GlobalActive, req.Reason, req.Actor, req.CorrelationID)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"code": domain.CodeOf(err), "error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, st)
}

func (s *Server) handleAuditVerify(w http.ResponseWriter, _ *http.Request) {
	rep, err := s.eng.AuditLog().Verify(time.Now().UTC())
	code := http.StatusOK
	if err != nil || !rep.Valid {
		code = http.StatusConflict
	}
	writeJSON(w, code, rep)
}

func (s *Server) handleAuditRecords(w http.ResponseWriter, _ *http.Request) {
	recs := s.eng.AuditLog().List(100)
	writeJSON(w, http.StatusOK, map[string]any{
		"count":   len(recs),
		"records": recs,
	})
}

func decodeBoundedJSON(r *http.Request, dst any) error {
	defer r.Body.Close()
	dec := json.NewDecoder(io.LimitReader(r.Body, maxRequestBodyBytes))
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return err
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(payload)
}

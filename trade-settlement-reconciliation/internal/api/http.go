package api

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"

	"trading-india/trade-settlement-reconciliation/internal/adapters"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/review"
	"trading-india/trade-settlement-reconciliation/internal/service"
)

const maxRequestBodyBytes = 4 << 20 // 4 MiB bounded payload guard

// Server wraps the HTTP handler for the reconciliation API and offline React UI.
type Server struct {
	svc    *service.Service
	webDir string
	mux    *http.ServeMux
}

// NewServer constructs an HTTP server handler for svc and optional static webDir.
func NewServer(svc *service.Service, webDir string) *Server {
	s := &Server{
		svc:    svc,
		webDir: webDir,
		mux:    http.NewServeMux(),
	}
	s.routes()
	return s
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	corrID := r.Header.Get("X-Correlation-ID")
	if strings.TrimSpace(corrID) == "" {
		corrID = obs.NewCorrelationID("http")
	}
	w.Header().Set("X-Correlation-ID", corrID)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	s.mux.ServeHTTP(w, r)
}

func (s *Server) routes() {
	s.mux.HandleFunc("/healthz", s.handleHealth)
	s.mux.HandleFunc("/metrics", s.handleMetrics)
	s.mux.HandleFunc("/api/v1/capabilities", s.handleCapabilities)
	s.mux.HandleFunc("/api/v1/sources", s.handleSources)
	s.mux.HandleFunc("/api/v1/runs", s.handleRuns)
	s.mux.HandleFunc("/api/v1/runs/execute", s.handleExecuteRun)
	s.mux.HandleFunc("/api/v1/breaks", s.handleBreaks)
	s.mux.HandleFunc("/api/v1/breaks/", s.handleBreakSubroutes)
	s.mux.HandleFunc("/api/v1/obligations", s.handleObligations)
	s.mux.HandleFunc("/api/v1/balances", s.handleBalances)
	s.mux.HandleFunc("/api/v1/export", s.handleExport)
	// Explicit fail-closed endpoints proving no balancing trade or historical overwrite is allowed.
	s.mux.HandleFunc("/api/v1/balancing-trade", s.handleBlockedBalancingTrade)
	s.mux.HandleFunc("/api/v1/trades/", s.handleBlockedHistoricalMutation)
	s.mux.HandleFunc("/", s.handleStatic)
}

func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	h, err := s.svc.Health(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, h)
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	writeJSON(w, http.StatusOK, s.svc.Metrics().Snapshot())
}

func (s *Server) handleCapabilities(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"verified_date": adapters.CapabilityMatrixDate,
		"mode":          s.svc.ExecutionMode(),
		"brokers":       adapters.DefaultCapabilityMatrix(),
	})
}

func (s *Server) handleSources(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	sources, err := s.svc.Store().ListSources(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"schema_version": domain.SchemaVersion, "sources": sources})
}

func (s *Server) handleRuns(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	runs, err := s.svc.Store().ListRuns(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"schema_version": domain.SchemaVersion, "runs": runs})
}

func (s *Server) handleExecuteRun(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeMethodNotAllowed(w)
		return
	}
	var req struct {
		AsOfDate string `json:"as_of_date"`
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, maxRequestBodyBytes))
	if err != nil {
		writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "failed reading body"))
		return
	}
	if len(body) > 0 {
		if err := json.Unmarshal(body, &req); err != nil {
			writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "invalid JSON payload"))
			return
		}
	}
	if req.AsOfDate == "" {
		req.AsOfDate = "2026-11-26"
	}
	run, err := s.svc.RunReconciliation(r.Context(), w.Header().Get("X-Correlation-ID"), req.AsOfDate)
	if err != nil {
		writeDomainError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, run)
}

func (s *Server) handleBreaks(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	run, err := s.svc.LatestRunEnriched(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	if run == nil {
		writeJSON(w, http.StatusOK, map[string]any{"schema_version": domain.SchemaVersion, "breaks": []domain.ReconciliationBreak{}})
		return
	}
	catFilter := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("category")))
	statusFilter := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("status")))
	filtered := make([]domain.ReconciliationBreak, 0, len(run.Breaks))
	for _, b := range run.Breaks {
		if catFilter != "" && string(b.Category) != catFilter {
			continue
		}
		if statusFilter != "" && string(b.Status) != statusFilter {
			continue
		}
		filtered = append(filtered, b)
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"schema_version": domain.SchemaVersion,
		"run_id":         run.RunID,
		"as_of_date":     run.AsOfDate,
		"breaks":         filtered,
	})
}

func (s *Server) handleBreakSubroutes(w http.ResponseWriter, r *http.Request) {
	path := strings.TrimPrefix(r.URL.Path, "/api/v1/breaks/")
	parts := strings.Split(strings.Trim(path, "/"), "/")
	if len(parts) != 2 || parts[1] != "evidence" {
		writeDomainError(w, domain.NewError(domain.ErrNotFound, "unknown break endpoint"))
		return
	}
	breakID := parts[0]

	switch r.Method {
	case http.MethodGet:
		chain, err := s.svc.Store().ListEvidence(r.Context(), breakID)
		if err != nil {
			writeDomainError(w, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"break_id": breakID,
			"status":   review.DeriveStatus(chain),
			"evidence": chain,
		})
	case http.MethodPost:
		var req struct {
			Reviewer     string              `json:"reviewer"`
			Action       domain.ReviewAction `json:"action"`
			Note         string              `json:"note"`
			DocumentHash string              `json:"document_hash"`
		}
		body, err := io.ReadAll(io.LimitReader(r.Body, maxRequestBodyBytes))
		if err != nil {
			writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "unable to read body"))
			return
		}
		if err := json.Unmarshal(body, &req); err != nil {
			writeDomainError(w, domain.NewError(domain.ErrInvalidInput, "invalid JSON payload"))
			return
		}
		ev, status, err := s.svc.AppendReviewEvidence(r.Context(), w.Header().Get("X-Correlation-ID"), review.EvidenceInput{
			BreakID:      breakID,
			Reviewer:     req.Reviewer,
			Action:       req.Action,
			Note:         req.Note,
			DocumentHash: req.DocumentHash,
		})
		if err != nil {
			writeDomainError(w, err)
			return
		}
		writeJSON(w, http.StatusCreated, map[string]any{
			"evidence": ev,
			"status":   status,
		})
	default:
		writeMethodNotAllowed(w)
	}
}

func (s *Server) handleObligations(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	run, err := s.svc.LatestRunEnriched(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	if run == nil {
		writeJSON(w, http.StatusOK, map[string]any{"schema_version": domain.SchemaVersion, "obligations": []domain.SettlementObligation{}})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"schema_version":   domain.SchemaVersion,
		"run_id":           run.RunID,
		"calendar_version": run.CalendarVersion,
		"as_of_date":       run.AsOfDate,
		"obligations":      run.Obligations,
	})
}

func (s *Server) handleBalances(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	run, err := s.svc.LatestRunEnriched(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	if run == nil {
		writeJSON(w, http.StatusOK, map[string]any{"schema_version": domain.SchemaVersion, "balances": []domain.BalanceSummary{}})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"schema_version": domain.SchemaVersion,
		"run_id":         run.RunID,
		"as_of_date":     run.AsOfDate,
		"balances":       run.Balances,
	})
}

func (s *Server) handleExport(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w)
		return
	}
	bundle, err := s.svc.ExportAuditBundle(r.Context())
	if err != nil {
		writeDomainError(w, err)
		return
	}
	if strings.EqualFold(r.URL.Query().Get("format"), "csv") {
		csvBytes, err := review.ExportBreaksCSV(bundle.Run)
		if err != nil {
			writeDomainError(w, err)
			return
		}
		w.Header().Set("Content-Type", "text/csv; charset=utf-8")
		w.Header().Set("Content-Disposition", `attachment; filename="reconciliation-breaks.csv"`)
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(csvBytes)
		return
	}
	writeJSON(w, http.StatusOK, bundle)
}

func (s *Server) handleBlockedBalancingTrade(w http.ResponseWriter, _ *http.Request) {
	writeDomainError(w, s.svc.Guard().CheckWriteAction("auto_balancing_trade"))
}

func (s *Server) handleBlockedHistoricalMutation(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodPut || r.Method == http.MethodPatch || r.Method == http.MethodDelete {
		writeDomainError(w, domain.NewError(domain.ErrImmutableRecord, "historical trade records are immutable and cannot be updated or deleted"))
		return
	}
	writeMethodNotAllowed(w)
}

func (s *Server) handleStatic(w http.ResponseWriter, r *http.Request) {
	if s.webDir == "" {
		writeJSON(w, http.StatusOK, map[string]string{"service": "trade-settlement-reconciliation", "status": "ok"})
		return
	}
	rel := strings.TrimPrefix(filepath.Clean("/"+r.URL.Path), "/")
	if rel == "" {
		rel = "index.html"
	}
	full := filepath.Join(s.webDir, rel)
	if _, err := os.Stat(full); err != nil {
		full = filepath.Join(s.webDir, "index.html")
	}
	http.ServeFile(w, r, full)
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(v)
}

func writeMethodNotAllowed(w http.ResponseWriter) {
	writeJSON(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrInvalidInput, "method not allowed"))
}

func writeDomainError(w http.ResponseWriter, err error) {
	status := http.StatusInternalServerError
	var de *domain.DomainError
	if errors.As(err, &de) {
		switch de.Code {
		case domain.ErrInvalidInput, domain.ErrRedactionViolation, domain.ErrStaleInput:
			status = http.StatusBadRequest
		case domain.ErrPermissionDenied, domain.ErrUnsafeWriteBlocked:
			status = http.StatusForbidden
		case domain.ErrNotFound:
			status = http.StatusNotFound
		case domain.ErrImmutableRecord:
			status = http.StatusConflict
		case domain.ErrUnsupportedCapability:
			status = http.StatusNotImplemented
		case domain.ErrSourceUnavailable:
			status = http.StatusServiceUnavailable
		}
		writeJSON(w, status, de)
		return
	}
	writeJSON(w, status, domain.NewError(domain.ErrSourceUnavailable, err.Error()))
}

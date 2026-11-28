package service

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/adapters"
	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/reconcile"
	"trading-india/trade-settlement-reconciliation/internal/review"
	"trading-india/trade-settlement-reconciliation/internal/store"
)

// Options configures a Reconciliation Service instance.
type Options struct {
	Mode                 domain.ExecutionMode
	Calendar             *calendar.SettlementCalendar
	Store                store.Store
	FeeRoundingTolerance decimal.Decimal
	PriceTolerance       decimal.Decimal
	StrictRedaction      bool
	Logger               *obs.Logger
	Metrics              *obs.Metrics
	Guard                *adapters.AdapterGuard
}

// Service coordinates statement ingestion, reconciliation, settlement scheduling,
// immutable review workflow, export, and operational diagnostics.
type Service struct {
	mode                 domain.ExecutionMode
	cal                  *calendar.SettlementCalendar
	store                store.Store
	feeRoundingTolerance decimal.Decimal
	priceTolerance       decimal.Decimal
	strictRedaction      bool
	log                  *obs.Logger
	metrics              *obs.Metrics
	guard                *adapters.AdapterGuard
}

// New constructs a validated Service.
func New(opts Options) (*Service, error) {
	if opts.Mode == "" {
		opts.Mode = domain.ModeFixture
	}
	if err := domain.ValidateExecutionMode(opts.Mode); err != nil {
		return nil, err
	}
	if opts.Calendar == nil {
		return nil, domain.NewFieldError(domain.ErrInvalidInput, "calendar", "calendar is required")
	}
	if opts.Store == nil {
		return nil, domain.NewFieldError(domain.ErrInvalidInput, "store", "store is required")
	}
	if opts.Logger == nil {
		opts.Logger = obs.NewLogger(nil)
	}
	if opts.Metrics == nil {
		opts.Metrics = obs.NewMetrics()
	}
	if opts.Guard == nil {
		opts.Guard = adapters.NewAdapterGuard(adapters.GuardConfig{Mode: opts.Mode})
	}
	return &Service{
		mode:                 opts.Mode,
		cal:                  opts.Calendar,
		store:                opts.Store,
		feeRoundingTolerance: opts.FeeRoundingTolerance,
		priceTolerance:       opts.PriceTolerance,
		strictRedaction:      opts.StrictRedaction,
		log:                  opts.Logger,
		metrics:              opts.Metrics,
		guard:                opts.Guard,
	}, nil
}

func (s *Service) Metrics() *obs.Metrics                  { return s.metrics }
func (s *Service) Guard() *adapters.AdapterGuard          { return s.guard }
func (s *Service) Calendar() *calendar.SettlementCalendar { return s.cal }
func (s *Service) Store() store.Store                     { return s.store }
func (s *Service) ExecutionMode() domain.ExecutionMode    { return s.mode }

// IngestTradesBytes parses and idempotently ingests a broker trades CSV.
func (s *Service) IngestTradesBytes(ctx context.Context, corrID, fileName string, raw []byte) (store.IngestResult, error) {
	start := time.Now()
	s.metrics.IncRequest("ingest_trades")
	defer func() { s.metrics.RecordDuration("ingest_trades", time.Since(start)) }()

	trades, artifact, err := adapters.ParseTradesCSV(raw, adapters.ParseOptions{
		FileName:        fileName,
		SourceName:      fileName,
		ExecutionMode:   s.mode,
		StrictRedaction: s.strictRedaction,
	})
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		s.log.Log("error", corrID, "ingest_trades_failed", map[string]any{"file": fileName, "error": err.Error()})
		return store.IngestResult{}, err
	}
	res, err := s.store.IngestTrades(ctx, artifact, trades)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, err
	}
	if res.Duplicate {
		s.metrics.IncDuplicateImport()
	}
	s.metrics.RecordSourceFreshness(string(artifact.SourceType), artifact.FirstIngestedTime)
	s.log.Log("info", corrID, "ingest_trades_completed", map[string]any{
		"file": fileName, "sha256": artifact.ContentSHA256[:16], "duplicate": res.Duplicate, "persisted": res.RecordsPersisted,
	})
	return res, nil
}

// IngestContractNoteBytes parses and idempotently ingests either CSV or PDF-text contract notes.
func (s *Service) IngestContractNoteBytes(ctx context.Context, corrID, fileName, format string, raw []byte) (store.IngestResult, error) {
	start := time.Now()
	s.metrics.IncRequest("ingest_contract_note")
	defer func() { s.metrics.RecordDuration("ingest_contract_note", time.Since(start)) }()

	opts := adapters.ParseOptions{
		FileName:        fileName,
		SourceName:      fileName,
		ExecutionMode:   s.mode,
		StrictRedaction: s.strictRedaction,
	}
	var (
		lines    []domain.ContractNoteLine
		artifact domain.SourceArtifact
		err      error
	)
	fmtLower := strings.ToLower(strings.TrimSpace(format))
	if fmtLower == "" {
		if strings.HasSuffix(strings.ToLower(fileName), ".txt") {
			fmtLower = "pdf_text"
		} else {
			fmtLower = "csv"
		}
	}
	switch fmtLower {
	case "csv":
		lines, artifact, err = adapters.ParseContractNotesCSV(raw, opts)
	case "pdf_text", "pdf-text", "txt":
		lines, artifact, err = adapters.ParseContractNotePDFText(raw, opts)
	default:
		err = domain.NewFieldError(domain.ErrUnsupportedCapability, "format", fmt.Sprintf("unsupported contract note format %q", format))
	}
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, err
	}
	res, err := s.store.IngestContractNotes(ctx, artifact, lines)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, err
	}
	if res.Duplicate {
		s.metrics.IncDuplicateImport()
	}
	s.metrics.RecordSourceFreshness(string(artifact.SourceType), artifact.FirstIngestedTime)
	s.log.Log("info", corrID, "ingest_contract_note_completed", map[string]any{
		"file": fileName, "format": fmtLower, "sha256": artifact.ContentSHA256[:16], "duplicate": res.Duplicate, "persisted": res.RecordsPersisted,
	})
	return res, nil
}

// IngestCashLedgerBytes parses and idempotently ingests a broker cash ledger CSV.
func (s *Service) IngestCashLedgerBytes(ctx context.Context, corrID, fileName string, raw []byte) (store.IngestResult, error) {
	start := time.Now()
	s.metrics.IncRequest("ingest_cash_ledger")
	defer func() { s.metrics.RecordDuration("ingest_cash_ledger", time.Since(start)) }()

	entries, artifact, err := adapters.ParseCashLedgerCSV(raw, adapters.ParseOptions{
		FileName:        fileName,
		SourceName:      fileName,
		ExecutionMode:   s.mode,
		StrictRedaction: s.strictRedaction,
	})
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, err
	}
	res, err := s.store.IngestCashLedger(ctx, artifact, entries)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, err
	}
	if res.Duplicate {
		s.metrics.IncDuplicateImport()
	}
	s.metrics.RecordSourceFreshness(string(artifact.SourceType), artifact.FirstIngestedTime)
	s.log.Log("info", corrID, "ingest_cash_ledger_completed", map[string]any{
		"file": fileName, "sha256": artifact.ContentSHA256[:16], "duplicate": res.Duplicate, "persisted": res.RecordsPersisted,
	})
	return res, nil
}

// IngestRedactedTradesOffline redacts optional offline personal data before ingestion.
func (s *Service) IngestRedactedTradesOffline(ctx context.Context, corrID, fileName string, raw []byte) (store.IngestResult, adapters.RedactionResult, error) {
	start := time.Now()
	s.metrics.IncRequest("ingest_redacted_trades")
	defer func() { s.metrics.RecordDuration("ingest_redacted_trades", time.Since(start)) }()

	trades, artifact, redRes, err := adapters.ParseRedactedTradesOffline(raw, adapters.ParseOptions{
		FileName:        fileName,
		ExecutionMode:   s.mode,
		StrictRedaction: true,
	})
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, redRes, err
	}
	res, err := s.store.IngestTrades(ctx, artifact, trades)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return store.IngestResult{}, redRes, err
	}
	if res.Duplicate {
		s.metrics.IncDuplicateImport()
	}
	s.metrics.RecordSourceFreshness(string(artifact.SourceType), artifact.FirstIngestedTime)
	return res, redRes, nil
}

// IngestFile convenience helpers for CLI/scripts.
func (s *Service) IngestTradesFile(ctx context.Context, corrID, path string) (store.IngestResult, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return store.IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	return s.IngestTradesBytes(ctx, corrID, filepath.Base(path), raw)
}

func (s *Service) IngestContractNoteFile(ctx context.Context, corrID, path, format string) (store.IngestResult, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return store.IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	return s.IngestContractNoteBytes(ctx, corrID, filepath.Base(path), format, raw)
}

func (s *Service) IngestCashLedgerFile(ctx context.Context, corrID, path string) (store.IngestResult, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return store.IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	return s.IngestCashLedgerBytes(ctx, corrID, filepath.Base(path), raw)
}

// RunReconciliation executes the reconciliation engine over all stored normalized records,
// persists the run, and enriches breaks with existing immutable review evidence.
func (s *Service) RunReconciliation(ctx context.Context, corrID, asOfDate string) (domain.ReconciliationRun, error) {
	start := time.Now()
	s.metrics.IncRequest("reconciliation_run")
	defer func() { s.metrics.RecordDuration("reconciliation_run", time.Since(start)) }()

	if corrID == "" {
		corrID = obs.NewCorrelationID("run")
	}
	trades, err := s.store.ListTrades(ctx)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}
	cns, err := s.store.ListContractNotes(ctx)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}
	cash, err := s.store.ListCashLedger(ctx)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}

	eng, err := reconcile.NewEngine(reconcile.Config{
		ExecutionMode:        s.mode,
		AsOfDate:             asOfDate,
		Calendar:             s.cal,
		FeeRoundingTolerance: s.feeRoundingTolerance,
		PriceTolerance:       s.priceTolerance,
		CorrelationID:        corrID,
	})
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}

	run, err := eng.Run(trades, cns, cash)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}

	if err := s.store.SaveRun(ctx, run); err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReconciliationRun{}, err
	}

	breakCounts := make(map[string]int, len(run.BreaksByCategory))
	for k, v := range run.BreaksByCategory {
		breakCounts[string(k)] = v
	}
	s.metrics.RecordRunSummary(run.RunID, run.CompletedAtUTC, breakCounts)
	s.log.Log("info", corrID, "reconciliation_run_completed", map[string]any{
		"run_id":           run.RunID,
		"as_of_date":       run.AsOfDate,
		"calendar_version": run.CalendarVersion,
		"trades":           run.TradesEvaluated,
		"contract_lines":   run.ContractLinesEval,
		"cash_entries":     run.CashEntriesEval,
		"total_breaks":     run.TotalBreaks,
		"duration_ms":      run.DurationMS,
	})

	return s.enrichRunWithEvidence(ctx, run)
}

// LatestRunEnriched returns the most recent run with live immutable review evidence attached.
func (s *Service) LatestRunEnriched(ctx context.Context) (*domain.ReconciliationRun, error) {
	run, err := s.store.LatestRun(ctx)
	if err != nil || run == nil {
		return run, err
	}
	enriched, err := s.enrichRunWithEvidence(ctx, *run)
	if err != nil {
		return nil, err
	}
	return &enriched, nil
}

func (s *Service) enrichRunWithEvidence(ctx context.Context, run domain.ReconciliationRun) (domain.ReconciliationRun, error) {
	allEv, err := s.store.AllEvidence(ctx)
	if err != nil {
		return run, err
	}
	for i := range run.Breaks {
		chain := allEv[run.Breaks[i].BreakID]
		run.Breaks[i].Evidence = chain
		run.Breaks[i].Status = review.DeriveStatus(chain)
	}
	return run, nil
}

// AppendReviewEvidence validates and appends an immutable hash-chained review entry to a break.
func (s *Service) AppendReviewEvidence(ctx context.Context, corrID string, in review.EvidenceInput) (domain.ReviewEvidence, domain.BreakStatus, error) {
	s.metrics.IncRequest("append_evidence")
	existing, err := s.store.ListEvidence(ctx, in.BreakID)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReviewEvidence{}, "", err
	}
	ev, err := review.BuildNextEvidence(existing, in)
	if err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReviewEvidence{}, "", err
	}
	if err := s.store.AppendEvidence(ctx, ev); err != nil {
		s.metrics.IncFailure(errorCodeString(err))
		return domain.ReviewEvidence{}, "", err
	}
	newChain := append(existing, ev)
	newStatus := review.DeriveStatus(newChain)
	s.log.Log("info", corrID, "review_evidence_appended", map[string]any{
		"break_id": ev.BreakID, "seq": ev.SequenceNo, "action": ev.Action, "status": newStatus, "entry_hash": ev.EntryHash[:16],
	})
	return ev, newStatus, nil
}

// ExportAuditBundle produces a tamper-evident SHA-256 sealed export of the latest run and evidence.
func (s *Service) ExportAuditBundle(ctx context.Context) (review.AuditExportBundle, error) {
	s.metrics.IncRequest("export_audit")
	run, err := s.store.LatestRun(ctx)
	if err != nil {
		return review.AuditExportBundle{}, err
	}
	if run == nil {
		return review.AuditExportBundle{}, domain.NewError(domain.ErrNotFound, "no reconciliation run available to export")
	}
	sources, err := s.store.ListSources(ctx)
	if err != nil {
		return review.AuditExportBundle{}, err
	}
	allEv, err := s.store.AllEvidence(ctx)
	if err != nil {
		return review.AuditExportBundle{}, err
	}
	return review.BuildAuditExport(*run, sources, allEv, time.Now().UTC())
}

// HealthStatus summarizes operational health, coverage, freshness, and diagnostic state.
type HealthStatus struct {
	Status          string               `json:"status"`
	SchemaVersion   string               `json:"schema_version"`
	ExecutionMode   domain.ExecutionMode `json:"execution_mode"`
	CalendarVersion string               `json:"calendar_version"`
	SourcesIngested int                  `json:"sources_ingested"`
	TradesCount     int                  `json:"trades_count"`
	ContractLines   int                  `json:"contract_lines_count"`
	CashEntries     int                  `json:"cash_entries_count"`
	LatestRunID     string               `json:"latest_run_id,omitempty"`
	Metrics         obs.MetricsSnapshot  `json:"metrics"`
	Diagnostics     []string             `json:"diagnostics,omitempty"`
}

// Health returns operational health and diagnostics for incomplete inputs.
func (s *Service) Health(ctx context.Context) (HealthStatus, error) {
	sources, err := s.store.ListSources(ctx)
	if err != nil {
		return HealthStatus{}, err
	}
	trades, err := s.store.ListTrades(ctx)
	if err != nil {
		return HealthStatus{}, err
	}
	cns, err := s.store.ListContractNotes(ctx)
	if err != nil {
		return HealthStatus{}, err
	}
	cash, err := s.store.ListCashLedger(ctx)
	if err != nil {
		return HealthStatus{}, err
	}
	latest, _ := s.store.LatestRun(ctx)

	var diags []string
	if len(trades) == 0 {
		diags = append(diags, "no broker trades ingested yet")
	}
	if len(cns) == 0 {
		diags = append(diags, "no contract notes ingested yet")
	}
	if len(cash) == 0 {
		diags = append(diags, "no cash ledger entries ingested yet")
	}
	status := "ok"
	if len(diags) > 0 {
		status = "degraded_incomplete_inputs"
	}
	latestID := ""
	if latest != nil {
		latestID = latest.RunID
	}
	return HealthStatus{
		Status:          status,
		SchemaVersion:   domain.SchemaVersion,
		ExecutionMode:   s.mode,
		CalendarVersion: s.cal.Version,
		SourcesIngested: len(sources),
		TradesCount:     len(trades),
		ContractLines:   len(cns),
		CashEntries:     len(cash),
		LatestRunID:     latestID,
		Metrics:         s.metrics.Snapshot(),
		Diagnostics:     diags,
	}, nil
}

func errorCodeString(err error) string {
	if de, ok := err.(*domain.DomainError); ok {
		return string(de.Code)
	}
	return "INTERNAL_ERROR"
}

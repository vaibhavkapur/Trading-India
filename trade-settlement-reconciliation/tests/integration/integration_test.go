package integration_test

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"trading-india/trade-settlement-reconciliation/internal/api"
	"trading-india/trade-settlement-reconciliation/internal/calendar"
	"trading-india/trade-settlement-reconciliation/internal/decimal"
	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
	"trading-india/trade-settlement-reconciliation/internal/review"
	"trading-india/trade-settlement-reconciliation/internal/service"
	"trading-india/trade-settlement-reconciliation/internal/store"
)

func buildTestService(t *testing.T, dir string) *service.Service {
	t.Helper()
	cal, err := calendar.LoadFromFile("../../fixtures/calendars/nse_bse_2026_v1.json")
	if err != nil {
		t.Fatalf("load calendar: %v", err)
	}
	st, err := store.NewFileStore(dir)
	if err != nil {
		t.Fatalf("open file store: %v", err)
	}
	svc, err := service.New(service.Options{
		Mode:                 domain.ModeFixture,
		Calendar:             cal,
		Store:                st,
		FeeRoundingTolerance: decimal.MustParse("0.0500"),
		PriceTolerance:       decimal.Zero(),
		StrictRedaction:      true,
		Logger:               obs.NewLogger(&bytes.Buffer{}),
	})
	if err != nil {
		t.Fatalf("new service: %v", err)
	}
	return svc
}

func TestRestartAndRerunDurabilityAndPartialInputDiagnostics(t *testing.T) {
	dir := t.TempDir()
	ctx := context.Background()

	// Phase 1: Partial inputs -> health reports degraded_incomplete_inputs with diagnostics.
	svc1 := buildTestService(t, dir)
	if _, err := svc1.IngestTradesFile(ctx, "it-1", "../../fixtures/statements/zerodha_trades_2026-11.csv"); err != nil {
		t.Fatalf("ingest trades: %v", err)
	}
	hPartial, err := svc1.Health(ctx)
	if err != nil {
		t.Fatalf("health: %v", err)
	}
	if hPartial.Status != "degraded_incomplete_inputs" || len(hPartial.Diagnostics) < 2 {
		t.Fatalf("expected degraded_incomplete_inputs with missing CN/cash diagnostics, got %+v", hPartial)
	}

	// Phase 2: Ingest remaining statements, execute run, append review evidence.
	if _, err := svc1.IngestContractNoteFile(ctx, "it-2", "../../fixtures/statements/zerodha_contract_note_2026-11-23.txt", "pdf_text"); err != nil {
		t.Fatalf("ingest pdf cn: %v", err)
	}
	if _, err := svc1.IngestContractNoteFile(ctx, "it-3", "../../fixtures/statements/zerodha_contract_note_2026-11-20_26.csv", "csv"); err != nil {
		t.Fatalf("ingest csv cn: %v", err)
	}
	if _, err := svc1.IngestCashLedgerFile(ctx, "it-4", "../../fixtures/statements/zerodha_cash_ledger_2026-11.csv"); err != nil {
		t.Fatalf("ingest cash: %v", err)
	}

	run1, err := svc1.RunReconciliation(ctx, "it-5", "2026-11-26")
	if err != nil {
		t.Fatalf("run1: %v", err)
	}
	if len(run1.Breaks) == 0 {
		t.Fatal("expected non-empty breaks on synthetic fixtures")
	}
	targetBreakID := run1.Breaks[0].BreakID
	if _, _, err := svc1.AppendReviewEvidence(ctx, "it-6", review.EvidenceInput{
		BreakID:  targetBreakID,
		Reviewer: "ops-lead",
		Action:   domain.ActionExplain,
		Note:     "Confirmed against synthetic contract note audit.",
	}); err != nil {
		t.Fatalf("append evidence: %v", err)
	}

	// Phase 3: Simulate full process restart by opening a fresh Service over the same data dir.
	svc2 := buildTestService(t, dir)
	h2, err := svc2.Health(ctx)
	if err != nil {
		t.Fatalf("health after restart: %v", err)
	}
	if h2.Status != "ok" || h2.SourcesIngested != 4 || h2.TradesCount != 9 {
		t.Fatalf("unexpected state after restart: %+v", h2)
	}

	// Re-run reconciliation after restart -> deterministic RunID and preserved immutable review evidence!
	run2, err := svc2.RunReconciliation(ctx, "it-7", "2026-11-26")
	if err != nil {
		t.Fatalf("run2: %v", err)
	}
	if run2.RunID != run1.RunID || run2.TotalBreaks != run1.TotalBreaks {
		t.Fatalf("rerun not deterministic: run1=%s(%d) vs run2=%s(%d)", run1.RunID, run1.TotalBreaks, run2.RunID, run2.TotalBreaks)
	}
	foundEvidence := false
	for _, b := range run2.Breaks {
		if b.BreakID == targetBreakID && b.Status == domain.BreakExplained && len(b.Evidence) == 1 {
			foundEvidence = true
		}
	}
	if !foundEvidence {
		t.Fatalf("expected review evidence on %s to survive restart and rerun", targetBreakID)
	}
}

func TestHTTPAPIWorkflowAndFailClosedSecurity(t *testing.T) {
	dir := t.TempDir()
	svc := buildTestService(t, dir)
	ctx := context.Background()
	_, _ = svc.IngestTradesFile(ctx, "api-1", "../../fixtures/statements/zerodha_trades_2026-11.csv")
	_, _ = svc.IngestContractNoteFile(ctx, "api-2", "../../fixtures/statements/zerodha_contract_note_2026-11-23.txt", "pdf_text")
	_, _ = svc.IngestContractNoteFile(ctx, "api-3", "../../fixtures/statements/zerodha_contract_note_2026-11-20_26.csv", "csv")
	_, _ = svc.IngestCashLedgerFile(ctx, "api-4", "../../fixtures/statements/zerodha_cash_ledger_2026-11.csv")

	srv := api.NewServer(svc, "../../web")

	doReq := func(method, target, body string) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(method, target, strings.NewReader(body))
		if body != "" {
			req.Header.Set("Content-Type", "application/json")
		}
		rec := httptest.NewRecorder()
		srv.ServeHTTP(rec, req)
		return rec
	}

	// Execute run via HTTP POST.
	rec := doReq(http.MethodPost, "/api/v1/runs/execute", `{"as_of_date":"2026-11-26"}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST /api/v1/runs/execute failed: status=%d body=%s", rec.Code, rec.Body.String())
	}
	var run domain.ReconciliationRun
	if err := json.Unmarshal(rec.Body.Bytes(), &run); err != nil {
		t.Fatalf("decode run: %v", err)
	}

	// Verify correlation ID header returned.
	if rec.Header().Get("X-Correlation-ID") == "" {
		t.Fatal("missing X-Correlation-ID header")
	}

	// Verify balancing trade endpoint fails closed (403 UNSAFE_WRITE_BLOCKED).
	recBlock := doReq(http.MethodPost, "/api/v1/balancing-trade", `{}`)
	if recBlock.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on /api/v1/balancing-trade, got %d", recBlock.Code)
	}

	// Verify historical trade overwrite endpoint fails closed (409 IMMUTABLE_RECORD).
	recPut := doReq(http.MethodPut, "/api/v1/trades/TRD-20261123-001", `{}`)
	if recPut.Code != http.StatusConflict {
		t.Fatalf("expected 409 on PUT /api/v1/trades/..., got %d", recPut.Code)
	}

	// Append evidence via API and export JSON + CSV audit bundle.
	evURL := "/api/v1/breaks/" + run.Breaks[0].BreakID + "/evidence"
	recEv := doReq(http.MethodPost, evURL, `{"reviewer":"api-reviewer","action":"CLASSIFY_ROUNDING","note":"Checked rounding against NSE note"}`)
	if recEv.Code != http.StatusCreated {
		t.Fatalf("POST evidence failed: status=%d body=%s", recEv.Code, recEv.Body.String())
	}

	recExp := doReq(http.MethodGet, "/api/v1/export?format=json", "")
	if recExp.Code != http.StatusOK {
		t.Fatalf("GET export json failed: status=%d", recExp.Code)
	}
	var bundle review.AuditExportBundle
	if err := json.Unmarshal(recExp.Body.Bytes(), &bundle); err != nil {
		t.Fatalf("decode export bundle: %v", err)
	}
	if !bundle.EvidenceChainValid || bundle.PayloadSHA256 == "" {
		t.Fatalf("invalid audit export bundle: %+v", bundle)
	}

	recCSV := doReq(http.MethodGet, "/api/v1/export?format=csv", "")
	if recCSV.Code != http.StatusOK || !strings.Contains(recCSV.Body.String(), "break_id") {
		t.Fatalf("GET export csv failed: status=%d", recCSV.Code)
	}

	// Verify offline React dashboard HTML & vendored React bundle are served cleanly.
	recUI := doReq(http.MethodGet, "/", "")
	if recUI.Code != http.StatusOK || !strings.Contains(recUI.Body.String(), "/vendor/react.js") {
		t.Fatalf("GET / offline UI failed: status=%d", recUI.Code)
	}
}

func TestPostgresMigrationEnforcesImmutabilityAndExactNumeric(t *testing.T) {
	sqlBytes, err := os.ReadFile("../../migrations/001_init.sql")
	if err != nil {
		t.Fatalf("read migration: %v", err)
	}
	sqlText := string(sqlBytes)
	for _, mustHave := range []string{
		"NUMERIC(20,4)",
		"content_sha256       TEXT NOT NULL UNIQUE",
		"BEFORE UPDATE OR DELETE ON trade_records",
		"BEFORE UPDATE OR DELETE ON review_evidence",
		"IMMUTABLE_RECORD",
	} {
		if !strings.Contains(sqlText, mustHave) {
			t.Errorf("migration SQL missing required clause %q", mustHave)
		}
	}
}

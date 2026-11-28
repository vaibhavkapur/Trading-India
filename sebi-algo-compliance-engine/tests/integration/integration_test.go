package integration_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/audit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/scenarios"
)

func fixturesDir() string {
	return filepath.Join("..", "..", "fixtures")
}

func TestRestartPersistenceOfRateWindowsKillSwitchAndAuditChain(t *testing.T) {
	stateDir := t.TempDir()
	now := scenarios.FixedEvalTime
	ctx := context.Background()

	// Boot 1: consume 6 ops on entity-restart-1.
	eng1, err := scenarios.BuildFixtureEngine(fixturesDir(), now, stateDir)
	if err != nil {
		t.Fatalf("boot 1: %v", err)
	}
	for i := 1; i <= 6; i++ {
		ord := scenarios.BaseValidOrder(now, fmt.Sprintf("rst-1-%02d", i), domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-restart-1", "198.51.100.10", domain.ActionPlace)
		dec := eng1.Evaluate(ctx, engine.EvaluateRequest{Order: ord})
		if dec.Verdict != domain.VerdictAllow {
			t.Fatalf("boot 1 order %d denied unexpectedly: %v", i, dec.ErrorCodes)
		}
	}

	// Boot 2 (simulated process restart pointing at same stateDir): only 4 ops remain in same 1s window!
	eng2, err := scenarios.BuildFixtureEngine(fixturesDir(), now, stateDir)
	if err != nil {
		t.Fatalf("boot 2: %v", err)
	}
	for i := 7; i <= 10; i++ {
		ord := scenarios.BaseValidOrder(now, fmt.Sprintf("rst-2-%02d", i), domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-restart-1", "198.51.100.10", domain.ActionModify)
		dec := eng2.Evaluate(ctx, engine.EvaluateRequest{Order: ord})
		if dec.Verdict != domain.VerdictAllow {
			t.Fatalf("boot 2 order %d denied unexpectedly: %v", i, dec.ErrorCodes)
		}
	}
	// 11th order across restart must be denied!
	ord11 := scenarios.BaseValidOrder(now, "rst-2-11", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-restart-1", "198.51.100.10", domain.ActionCancel)
	dec11 := eng2.Evaluate(ctx, engine.EvaluateRequest{Order: ord11})
	if dec11.Verdict != domain.VerdictDeny || !dec11.HasErrorCode(domain.CodeRateLimitExceeded) {
		t.Fatalf("expected 11th order after restart to fail with ERR_RATE_LIMIT_EXCEEDED, got verdict=%s codes=%v", dec11.Verdict, dec11.ErrorCodes)
	}

	// Engage kill switch and restart again -> kill switch must remain active!
	if _, err := eng2.SetGlobalKillSwitch(true, "persist halt across restart", "ops", "corr-rst-ks"); err != nil {
		t.Fatalf("set kill switch: %v", err)
	}
	eng3, err := scenarios.BuildFixtureEngine(fixturesDir(), now, stateDir)
	if err != nil {
		t.Fatalf("boot 3: %v", err)
	}
	paperOrd := scenarios.BaseValidOrder(now, "rst-3-paper", domain.BrokerUpstox, "acct_fix_upstox_01", "entity-restart-2", "198.51.100.11", domain.ActionPlace)
	paperOrd.Mode = domain.ModePaper
	dec3 := eng3.Evaluate(ctx, engine.EvaluateRequest{Order: paperOrd, Dispatch: true})
	if dec3.Verdict != domain.VerdictDeny || !dec3.HasErrorCode(domain.CodeKillSwitchActive) {
		t.Fatalf("kill switch did not persist across restart: verdict=%s codes=%v", dec3.Verdict, dec3.ErrorCodes)
	}

	// Verify immutable hash chain spans all 3 boots (11 evals + 1 ks change + 1 eval = 13 records).
	ver, err := eng3.AuditLog().Verify(now)
	if err != nil || !ver.Valid || ver.RecordsChecked != 13 {
		t.Fatalf("audit verification across restarts failed: err=%v rep=%+v", err, ver)
	}
}

func TestAuditLogTamperDetectionFailsClosed(t *testing.T) {
	stateDir := t.TempDir()
	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), now, stateDir)
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}
	ord := scenarios.BaseValidOrder(now, "tamp-01", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-tamp", "198.51.100.10", domain.ActionPlace)
	_ = eng.Evaluate(context.Background(), engine.EvaluateRequest{Order: ord})

	logPath := filepath.Join(stateDir, "audit_log.jsonl")
	raw, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("read audit log: %v", err)
	}
	tampered := strings.Replace(string(raw), `"ALLOW"`, `"DENY"`, 1)
	if err := os.WriteFile(logPath, []byte(tampered), 0o600); err != nil {
		t.Fatalf("write tampered audit log: %v", err)
	}

	if _, err := audit.Open(logPath, true); domain.CodeOf(err) != domain.CodeAuditIntegrityFailed {
		t.Fatalf("expected ERR_AUDIT_INTEGRITY_FAILED on tampered audit log, got %v", err)
	}
}

func TestPartialUnavailableInputsFailClosed(t *testing.T) {
	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), now, "")
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}

	// Unknown account_ref_id (missing BAG session) AND unknown instrument_id (missing IMS record).
	ord := scenarios.BaseValidOrder(now, "part-01", domain.BrokerZerodha, "acct_missing_999", "ent-part", "198.51.100.10", domain.ActionPlace)
	ord.InstrumentID = "im1:NSE:CASH:EQ:isin-UNKNOWN999:::"
	dec := eng.Evaluate(context.Background(), engine.EvaluateRequest{Order: ord})
	if dec.Verdict != domain.VerdictDeny {
		t.Fatalf("expected DENY on unavailable auth & instrument inputs")
	}
	if !dec.HasErrorCode(domain.CodeAuthInvalid) || !dec.HasErrorCode(domain.CodeSourceUnavailable) {
		t.Fatalf("expected both ERR_AUTH_INVALID and ERR_SOURCE_UNAVAILABLE, got %v", dec.ErrorCodes)
	}
}

func TestHTTPAPIEndpointsAndMetricsRedaction(t *testing.T) {
	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), now, t.TempDir())
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}
	// Load v2 candidate too so /v1/policies/review works by ID.
	if _, err := eng.Policies().LoadFile(filepath.Join(fixturesDir(), "policies", "sebi-retail-algo-v2-candidate.json")); err != nil {
		t.Fatalf("load v2: %v", err)
	}

	handler := httpapi.New(eng)
	doReq := func(method, target string, body []byte) *httptest.ResponseRecorder {
		var r io.Reader
		if body != nil {
			r = bytes.NewReader(body)
		}
		req := httptest.NewRequest(method, target, r)
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, req)
		return rec
	}

	// 1. /healthz
	hRec := doReq(http.MethodGet, "/healthz", nil)
	if hRec.Code != http.StatusOK {
		t.Fatalf("/healthz failed: status=%d body=%s", hRec.Code, hRec.Body.String())
	}

	// 2. POST /v1/evaluate
	ord := scenarios.BaseValidOrder(now, "http-ord-01", domain.BrokerUpstox, "acct_fix_upstox_01", "ent-http-1", "198.51.100.11", domain.ActionPlace)
	ord.Mode = domain.ModeSandbox
	body, _ := json.Marshal(engine.EvaluateRequest{Order: ord, Dispatch: true})
	evalRec := doReq(http.MethodPost, "/v1/evaluate", body)
	if evalRec.Code != http.StatusOK {
		t.Fatalf("POST /v1/evaluate failed: status=%d body=%s", evalRec.Code, evalRec.Body.String())
	}
	var dec domain.ComplianceDecision
	if err := json.NewDecoder(evalRec.Body).Decode(&dec); err != nil {
		t.Fatalf("decode decision: %v", err)
	}
	if dec.Verdict != domain.VerdictAllow || dec.SandboxDispatch == nil || !dec.SandboxDispatch.Accepted {
		t.Fatalf("unexpected HTTP decision: %+v", dec)
	}

	// 3. POST /v1/policies/review
	revBody := []byte(`{"baseline_policy_id":"pol-sebi-retail-algo-2025-v1","candidate_policy_id":"pol-sebi-retail-algo-2026-v2"}`)
	revRec := doReq(http.MethodPost, "/v1/policies/review", revBody)
	if revRec.Code != http.StatusOK {
		t.Fatalf("POST /v1/policies/review failed: status=%d body=%s", revRec.Code, revRec.Body.String())
	}

	// 4. GET /metrics — must be valid Prometheus text and NEVER contain account IDs.
	mRec := doReq(http.MethodGet, "/metrics", nil)
	if mRec.Code != http.StatusOK {
		t.Fatalf("GET /metrics failed: status=%d", mRec.Code)
	}
	mText := mRec.Body.String()
	if !strings.Contains(mText, "compliance_evaluations_total") || !strings.Contains(mText, "compliance_evaluation_duration_seconds_bucket") {
		t.Fatalf("missing expected Prometheus metrics:\n%s", mText)
	}
	if strings.Contains(mText, "acct_fix_upstox_01") || strings.Contains(mText, "ent-http-1") {
		t.Fatalf("Prometheus metrics leaked account or entity identifier!")
	}

	// 5. GET /v1/audit/verify
	aRec := doReq(http.MethodGet, "/v1/audit/verify", nil)
	if aRec.Code != http.StatusOK {
		t.Fatalf("GET /v1/audit/verify failed: status=%d body=%s", aRec.Code, aRec.Body.String())
	}
}

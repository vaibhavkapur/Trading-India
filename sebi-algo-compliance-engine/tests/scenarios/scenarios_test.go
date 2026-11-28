package scenarios_test

import (
	"context"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/scenarios"
)

func fixturesDir() string {
	return filepath.Join("..", "..", "fixtures")
}

// TestAllRequiredVerificationScenarios runs every project-specific acceptance
// scenario from plan.md section 5 and asserts every single one passes.
func TestAllRequiredVerificationScenarios(t *testing.T) {
	rep, err := scenarios.RunAll(context.Background(), fixturesDir())
	if err != nil {
		t.Fatalf("scenarios.RunAll failed: %v", err)
	}
	if !rep.AllPassed {
		t.Fatalf("validation report did not pass all scenarios")
	}
	for _, sc := range rep.Scenarios {
		if !sc.Passed {
			t.Errorf("scenario %s (%s) FAILED: %s", sc.ID, sc.Name, sc.Details)
		}
	}
	if !rep.AuditIntegrity.Valid || rep.AuditIntegrity.RecordsChecked == 0 {
		t.Fatalf("audit integrity check failed: %+v", rep.AuditIntegrity)
	}
}

// TestDynamicOPSThresholdRequiresAlgoRegistration verifies that an api_retail
// algo without exchange registration is allowed below the OPS registration
// threshold (<=8 ops/sec) and fails closed with ERR_ALGO_REGISTRATION_REQUIRED
// on the 9th op in the same 1-second window.
func TestDynamicOPSThresholdRequiresAlgoRegistration(t *testing.T) {
	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), now, "")
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}
	ctx := context.Background()

	for i := 1; i <= 8; i++ {
		ord := scenarios.BaseValidOrder(now, fmt.Sprintf("dyn-reg-%02d", i), domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-dyn-reg", "198.51.100.10", domain.ActionPlace)
		ord.AlgoCategory = domain.AlgoCategoryAPIRetail
		ord.AlgoRegistrationID = "" // unregistered retail API below threshold
		dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord})
		if dec.Verdict != domain.VerdictAllow {
			t.Fatalf("op %d/8 below registration threshold denied unexpectedly: %v", i, dec.ErrorCodes)
		}
	}

	// 9th op crosses require_algo_reg_above_ops=8 -> must fail closed!
	ord9 := scenarios.BaseValidOrder(now, "dyn-reg-09", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-dyn-reg", "198.51.100.10", domain.ActionModify)
	ord9.AlgoCategory = domain.AlgoCategoryAPIRetail
	ord9.AlgoRegistrationID = ""
	dec9 := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord9})
	if dec9.Verdict != domain.VerdictDeny || !dec9.HasErrorCode(domain.CodeAlgoRegistrationRequired) {
		t.Fatalf("expected ERR_ALGO_REGISTRATION_REQUIRED on 9th op without registration, got verdict=%s codes=%v", dec9.Verdict, dec9.ErrorCodes)
	}
}

// TestISTSessionWindowBoundary verifies Asia/Kolkata session enforcement when
// enabled by policy (using v2 candidate policy active after 2026-12-01).
func TestISTSessionWindowBoundary(t *testing.T) {
	// 2026-12-02 11:00 UTC = 16:30 IST (after 15:30 IST market close)
	afterCloseUTC := time.Date(2026, 12, 2, 11, 0, 0, 0, time.UTC)
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), afterCloseUTC, "")
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}
	if _, err := eng.Policies().LoadFile(filepath.Join(fixturesDir(), "policies", "sebi-retail-algo-v2-candidate.json")); err != nil {
		t.Fatalf("load v2: %v", err)
	}
	ord := scenarios.BaseValidOrder(afterCloseUTC, "ist-after-close", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ist", "198.51.100.10", domain.ActionPlace)
	ord.PolicyIDOverride = "pol-sebi-retail-algo-2026-v2"
	// Supply active auth valid through 2026-12-03.
	exp := afterCloseUTC.Add(6 * time.Hour)
	ord.Auth = &domain.AuthContext{
		SchemaVersion:      domain.SchemaAuthFixture,
		TokenID:            "tok_ist_test",
		AccountRefID:       "acct_fix_zerodha_01",
		Broker:             domain.BrokerZerodha,
		Mode:               domain.ModeFixture,
		Status:             "active",
		Scopes:             []string{"orders.write", "orders.read"},
		IssuedAt:           afterCloseUTC.Add(-2 * time.Hour),
		ExpiresAt:          &exp,
		DailyLoginVerified: domain.TriTrue,
		RegisteredStaticIP: "198.51.100.10",
	}

	dec := eng.Evaluate(context.Background(), engine.EvaluateRequest{Order: ord})
	if dec.Verdict != domain.VerdictDeny || !dec.HasErrorCode(domain.CodePermissionDenied) {
		t.Fatalf("expected IST session window denial at 16:30 IST, got verdict=%s codes=%v", dec.Verdict, dec.ErrorCodes)
	}
}

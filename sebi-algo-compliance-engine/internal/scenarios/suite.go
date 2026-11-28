// Package scenarios implements reproducible verification scenarios, boundary
// checks, and seeded performance measurements used by both tests and `make report`.
package scenarios

import (
	"context"
	"fmt"
	"math"
	"math/rand"
	"path/filepath"
	"runtime"
	"sort"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/adapters"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/audit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/killswitch"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/metrics"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sandbox"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sources"
)

// FixedEvalTime is the deterministic IST trading session timestamp used for
// offline reproducible verification (2026-11-28 10:30:00 IST = 05:00:00 UTC).
var FixedEvalTime = time.Date(2026, 11, 28, 5, 0, 0, 0, time.UTC)

// ScenarioOutcome records one automated scenario assertion and evidence.
type ScenarioOutcome struct {
	ID           string             `json:"id"`
	Name         string             `json:"name"`
	Passed       bool               `json:"passed"`
	ExpectedCode domain.ErrorCode   `json:"expected_code,omitempty"`
	ObservedCode []domain.ErrorCode `json:"observed_codes,omitempty"`
	Details      string             `json:"details"`
}

// BenchmarkResult captures observed offline fixture performance metrics.
type BenchmarkResult struct {
	Seed            int64   `json:"seed"`
	Workload        string  `json:"workload"`
	Iterations      int     `json:"iterations"`
	ElapsedMS       float64 `json:"elapsed_ms"`
	ThroughputOPS   float64 `json:"throughput_evals_per_sec"`
	P50LatencyUS    float64 `json:"p50_latency_us"`
	P95LatencyUS    float64 `json:"p95_latency_us"`
	P99LatencyUS    float64 `json:"p99_latency_us"`
	MaxLatencyUS    float64 `json:"max_latency_us"`
	Environment     string  `json:"environment"`
	TargetBasisNote string  `json:"target_basis_note"`
}

// ValidationReport is the machine-readable report emitted by `make report`.
type ValidationReport struct {
	SchemaVersion           string                    `json:"schema_version"`
	GeneratedAtUTC          time.Time                 `json:"generated_at_utc"`
	GeneratedAtIST          string                    `json:"generated_at_ist"`
	Mode                    domain.Mode               `json:"mode"`
	BrokerLiveTestsStatus   string                    `json:"broker_live_tests_status"`
	AllPassed               bool                      `json:"all_passed"`
	Scenarios               []ScenarioOutcome         `json:"scenarios"`
	PolicyReviewSample      domain.PolicyReviewReport `json:"policy_review_sample"`
	AuditIntegrity          audit.VerificationReport  `json:"audit_integrity"`
	Benchmark               BenchmarkResult           `json:"benchmark"`
	Assumptions             []string                  `json:"assumptions"`
	PrometheusMetricsSample string                    `json:"prometheus_metrics_sample"`
}

// BuildFixtureEngine creates a fresh offline Engine wired to synthetic fixtures
// with a deterministic clock.
func BuildFixtureEngine(fixturesDir string, now time.Time, stateDir string) (*engine.Engine, error) {
	reg, err := sources.LoadFromFile(filepath.Join(fixturesDir, "sources", "register.json"))
	if err != nil {
		return nil, err
	}
	pStore := policy.NewStore(720 * time.Hour)
	if _, err := pStore.LoadFile(filepath.Join(fixturesDir, "policies", "sebi-retail-algo-v1.json")); err != nil {
		return nil, err
	}
	if _, err := pStore.LoadFile(filepath.Join(fixturesDir, "policies", "sebi-retail-algo-expired.json")); err != nil {
		return nil, err
	}
	authProv, err := adapters.LoadFixtureAuth(filepath.Join(fixturesDir, "auth", "sessions.json"))
	if err != nil {
		return nil, err
	}
	instProv, err := adapters.LoadFixtureInstruments(filepath.Join(fixturesDir, "instruments", "instruments.json"))
	if err != nil {
		return nil, err
	}

	var ratePath, ksPath, auditPath string
	if stateDir != "" {
		ratePath = filepath.Join(stateDir, "rate_windows.json")
		ksPath = filepath.Join(stateDir, "kill_switch.json")
		auditPath = filepath.Join(stateDir, "audit_log.jsonl")
	}

	lim, err := ratelimit.New(ratePath)
	if err != nil {
		return nil, err
	}
	ks, err := killswitch.New(ksPath)
	if err != nil {
		return nil, err
	}
	alog, err := audit.Open(auditPath, true)
	if err != nil {
		return nil, err
	}
	disp, err := sandbox.NewDispatcher(sandbox.Config{NetworkEnabled: false})
	if err != nil {
		return nil, err
	}

	return engine.New(engine.Options{
		Sources:            reg,
		Policies:           pStore,
		Limiter:            lim,
		KillSwitch:         ks,
		AuditLog:           alog,
		Dispatcher:         disp,
		AuthProvider:       authProv,
		InstrumentProvider: instProv,
		Metrics:            metrics.NewRegistry(),
		Clock:              func() time.Time { return now },
	})
}

// BaseValidOrder returns a valid synthetic NSE CASH equity order proposal.
func BaseValidOrder(now time.Time, id string, broker domain.Broker, accountRef, entityID, ip string, action domain.OrderAction) domain.OrderContext {
	price := domain.Paise(245050) // 2450.50 INR (multiple of 5 paise tick)
	return domain.OrderContext{
		SchemaVersion:      domain.SchemaOrderContext,
		ID:                 id,
		CorrelationID:      "corr-" + id,
		Mode:               domain.ModeFixture,
		Broker:             broker,
		AccountRefID:       accountRef,
		InvestorEntityID:   entityID,
		Action:             action,
		Exchange:           domain.ExchangeNSE,
		Segment:            domain.SegmentCASH,
		InstrumentID:       "im1:NSE:CASH:EQ:isin-INE000A01001:::",
		Symbol:             "FIXEQA",
		OrderType:          domain.OrderTypeLimit,
		Product:            domain.ProductCNC,
		Quantity:           10,
		PricePaise:         &price,
		AlgoTag:            "ALGO-WHITEBOX-01",
		AlgoRegistrationID: "NSE-ALGO-REG-2026-0001",
		AlgoCategory:       domain.AlgoCategoryWhiteBox,
		SourceIP:           ip,
		StaticIPVerified:   domain.TriTrue,
		ObservedAt:         now.Add(-2 * time.Second),
		IngestedAt:         now.Add(-1 * time.Second),
	}
}

// RunAll executes all 6 project-specific required scenarios plus boundary
// scenarios, policy review diff, audit verification, and a seeded benchmark.
func RunAll(ctx context.Context, fixturesDir string) (ValidationReport, error) {
	now := FixedEvalTime
	eng, err := BuildFixtureEngine(fixturesDir, now, "")
	if err != nil {
		return ValidationReport{}, err
	}

	var outcomes []ScenarioOutcome

	// Scenario 1: At configured threshold next request denied (10 ops/sec allowed, 11th denied).
	{
		allowed := 0
		var lastDec domain.ComplianceDecision
		for i := 1; i <= 11; i++ {
			ord := BaseValidOrder(now, fmt.Sprintf("sc1-ord-%02d", i), domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-sc1", "198.51.100.10", domain.ActionPlace)
			dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: true})
			if dec.Verdict == domain.VerdictAllow {
				allowed++
			}
			lastDec = dec
		}
		passed := allowed == 10 && lastDec.Verdict == domain.VerdictDeny && lastDec.HasErrorCode(domain.CodeRateLimitExceeded)
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S1_THRESHOLD_DENY",
			Name:         "At configured threshold next request denied",
			Passed:       passed,
			ExpectedCode: domain.CodeRateLimitExceeded,
			ObservedCode: lastDec.ErrorCodes,
			Details:      fmt.Sprintf("allowed=%d/10 before denial; 11th verdict=%s codes=%v", allowed, lastDec.Verdict, lastDec.ErrorCodes),
		})
	}

	// Scenario 2: Place/modify/cancel share applicable budget (4 place + 3 modify + 3 cancel = 10, 11th cancel denied).
	{
		actions := []domain.OrderAction{
			domain.ActionPlace, domain.ActionPlace, domain.ActionPlace, domain.ActionPlace,
			domain.ActionModify, domain.ActionModify, domain.ActionModify,
			domain.ActionCancel, domain.ActionCancel, domain.ActionCancel,
			domain.ActionCancel, // 11th op across shared actions
		}
		allowed := 0
		var lastDec domain.ComplianceDecision
		for i, act := range actions {
			ord := BaseValidOrder(now, fmt.Sprintf("sc2-ord-%02d", i+1), domain.BrokerDhan, "acct_fix_dhan_01", "entity-sc2", "198.51.100.13", act)
			dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: false})
			if dec.Verdict == domain.VerdictAllow {
				allowed++
			}
			lastDec = dec
		}
		passed := allowed == 10 && lastDec.Verdict == domain.VerdictDeny && lastDec.HasErrorCode(domain.CodeRateLimitExceeded)
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S2_SHARED_PMC_BUDGET",
			Name:         "Place/modify/cancel share applicable budget",
			Passed:       passed,
			ExpectedCode: domain.CodeRateLimitExceeded,
			ObservedCode: lastDec.ErrorCodes,
			Details:      fmt.Sprintf("4 place + 3 modify + 3 cancel allowed=%d; 11th cancel verdict=%s codes=%v", allowed, lastDec.Verdict, lastDec.ErrorCodes),
		})
	}

	// Scenario 3: Missing registration evidence fails closed when required.
	{
		_ = eng.Limiter().Reset()
		ord := BaseValidOrder(now, "sc3-blackbox-unreg", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-sc3", "198.51.100.10", domain.ActionPlace)
		ord.AlgoCategory = domain.AlgoCategoryBlackBox
		ord.AlgoRegistrationID = ""
		dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord})
		passed := dec.Verdict == domain.VerdictDeny && dec.HasErrorCode(domain.CodeAlgoRegistrationRequired) && len(dec.ErrorCodes) == 1
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S3_MISSING_REG_FAIL_CLOSED",
			Name:         "Missing registration evidence fails closed when required",
			Passed:       passed,
			ExpectedCode: domain.CodeAlgoRegistrationRequired,
			ObservedCode: dec.ErrorCodes,
			Details:      fmt.Sprintf("black_box order without algo_registration_id verdict=%s codes=%v", dec.Verdict, dec.ErrorCodes),
		})
	}

	// Scenario 4: Expired policy cannot permit writes.
	{
		ord := BaseValidOrder(now, "sc4-expired-policy", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-sc4", "198.51.100.10", domain.ActionPlace)
		ord.PolicyIDOverride = "pol-sebi-retail-algo-2025-expired"
		dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: true})
		passed := dec.Verdict == domain.VerdictDeny && dec.HasErrorCode(domain.CodePolicyExpired) && dec.SandboxDispatch == nil
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S4_EXPIRED_POLICY_DENY",
			Name:         "Expired policy cannot permit writes",
			Passed:       passed,
			ExpectedCode: domain.CodePolicyExpired,
			ObservedCode: dec.ErrorCodes,
			Details:      fmt.Sprintf("expired policy pol-sebi-retail-algo-2025-expired verdict=%s codes=%v dispatched=%t", dec.Verdict, dec.ErrorCodes, dec.SandboxDispatch != nil),
		})
	}

	// Scenario 5: Kill switch blocks paper submissions.
	{
		_, _ = eng.SetGlobalKillSwitch(true, "emergency volatility halt drill", "risk-ops", "corr-ks-sc5")
		ord := BaseValidOrder(now, "sc5-paper-blocked", domain.BrokerUpstox, "acct_fix_upstox_01", "entity-sc5", "198.51.100.11", domain.ActionPlace)
		ord.Mode = domain.ModePaper
		dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: true})
		_, _ = eng.SetGlobalKillSwitch(false, "drill complete", "risk-ops", "corr-ks-sc5-clear")
		passed := dec.Verdict == domain.VerdictDeny && dec.HasErrorCode(domain.CodeKillSwitchActive) && dec.SandboxDispatch == nil
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S5_KILL_SWITCH_BLOCKS_PAPER",
			Name:         "Kill switch blocks paper submissions",
			Passed:       passed,
			ExpectedCode: domain.CodeKillSwitchActive,
			ObservedCode: dec.ErrorCodes,
			Details:      fmt.Sprintf("paper order under active kill switch verdict=%s codes=%v dispatched=%t", dec.Verdict, dec.ErrorCodes, dec.SandboxDispatch != nil),
		})
	}

	// Scenario 6: No cross-broker limit evasion (split 4 Zerodha + 3 Upstox + 3 Dhan = 10; 11th on Groww denied).
	{
		// Use a fresh timestamp bucket (+2s) so earlier scenarios don't collide.
		engCross, err := BuildFixtureEngine(fixturesDir, now.Add(2*time.Second), "")
		if err != nil {
			return ValidationReport{}, err
		}
		tCross := now.Add(2 * time.Second)
		plan := []struct {
			broker domain.Broker
			acct   string
			ip     string
			count  int
		}{
			{domain.BrokerZerodha, "acct_fix_zerodha_01", "198.51.100.10", 4},
			{domain.BrokerUpstox, "acct_fix_upstox_01", "198.51.100.11", 3},
			{domain.BrokerDhan, "acct_fix_dhan_01", "198.51.100.13", 3},
		}
		allowed := 0
		seq := 0
		for _, leg := range plan {
			for k := 0; k < leg.count; k++ {
				seq++
				ord := BaseValidOrder(tCross, fmt.Sprintf("sc6-leg-%02d", seq), leg.broker, leg.acct, "entity-cross-broker-01", leg.ip, domain.ActionPlace)
				dec := engCross.Evaluate(ctx, engine.EvaluateRequest{Order: ord})
				if dec.Verdict == domain.VerdictAllow {
					allowed++
				}
			}
		}
		evasionOrd := BaseValidOrder(tCross, "sc6-evasion-groww", domain.BrokerGroww, "acct_fix_groww_01", "entity-cross-broker-01", "198.51.100.12", domain.ActionPlace)
		evasionDec := engCross.Evaluate(ctx, engine.EvaluateRequest{Order: evasionOrd})
		passed := allowed == 10 && evasionDec.Verdict == domain.VerdictDeny && evasionDec.HasErrorCode(domain.CodeCrossBrokerLimitExceeded)
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S6_NO_CROSS_BROKER_EVASION",
			Name:         "No cross-broker limit evasion",
			Passed:       passed,
			ExpectedCode: domain.CodeCrossBrokerLimitExceeded,
			ObservedCode: evasionDec.ErrorCodes,
			Details:      fmt.Sprintf("split across zerodha(4)+upstox(3)+dhan(3) allowed=%d; 11th on groww verdict=%s codes=%v", allowed, evasionDec.Verdict, evasionDec.ErrorCodes),
		})
	}

	// Bonus boundary check: Sandbox mode allowed on Upstox (offline mock), denied on Zerodha.
	{
		_ = eng.Limiter().Reset()
		upxOrd := BaseValidOrder(now, "sc7-upstox-sandbox", domain.BrokerUpstox, "acct_fix_upstox_01", "entity-sc7-a", "198.51.100.11", domain.ActionPlace)
		upxOrd.Mode = domain.ModeSandbox
		upxDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: upxOrd, Dispatch: true})

		zOrd := BaseValidOrder(now, "sc7-zerodha-sandbox", domain.BrokerZerodha, "acct_fix_zerodha_01", "entity-sc7-b", "198.51.100.10", domain.ActionPlace)
		zOrd.Mode = domain.ModeSandbox
		zDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: zOrd, Dispatch: true})

		passed := upxDec.Verdict == domain.VerdictAllow &&
			upxDec.SandboxDispatch != nil && upxDec.SandboxDispatch.Accepted &&
			zDec.Verdict == domain.VerdictDeny && zDec.HasErrorCode(domain.CodeSandboxUnsupported) && len(zDec.ErrorCodes) == 1
		outcomes = append(outcomes, ScenarioOutcome{
			ID:           "S7_SANDBOX_BOUNDARY",
			Name:         "Upstox sandbox allowed (mock); unsupported broker sandbox fails closed",
			Passed:       passed,
			ExpectedCode: domain.CodeSandboxUnsupported,
			ObservedCode: zDec.ErrorCodes,
			Details:      fmt.Sprintf("upstox sandbox verdict=%s adapter=%s; zerodha sandbox verdict=%s codes=%v", upxDec.Verdict, upxDec.SandboxDispatch.AdapterName, zDec.Verdict, zDec.ErrorCodes),
		})
	}

	// Policy Change Review sample (M5): v1 -> v2 candidate.
	pStoreReview := policy.NewStore(720 * time.Hour)
	v1, err := pStoreReview.LoadFile(filepath.Join(fixturesDir, "policies", "sebi-retail-algo-v1.json"))
	if err != nil {
		return ValidationReport{}, err
	}
	v2, err := pStoreReview.LoadFile(filepath.Join(fixturesDir, "policies", "sebi-retail-algo-v2-candidate.json"))
	if err != nil {
		return ValidationReport{}, err
	}
	reviewRep, err := policy.ReviewChange(v1, v2, now)
	if err != nil {
		return ValidationReport{}, err
	}

	auditRep, err := eng.AuditLog().Verify(now)
	if err != nil {
		return ValidationReport{}, err
	}

	bench, err := RunBenchmark(ctx, fixturesDir, 42, 1000)
	if err != nil {
		return ValidationReport{}, err
	}

	allPassed := auditRep.Valid
	for _, o := range outcomes {
		if !o.Passed {
			allPassed = false
		}
	}

	return ValidationReport{
		SchemaVersion:         "sace.validation_report/v1",
		GeneratedAtUTC:        now,
		GeneratedAtIST:        domain.FormatIST(now),
		Mode:                  domain.ModeFixture,
		BrokerLiveTestsStatus: "unverified (offline deterministic synthetic fixtures only; no live broker credentials or network endpoints exercised)",
		AllPassed:             allPassed,
		Scenarios:             outcomes,
		PolicyReviewSample:    reviewRep,
		AuditIntegrity:        auditRep,
		Benchmark:             bench,
		Assumptions: []string{
			"Prototype policy-as-code engine only; NOT regulatory certification or legal advice.",
			"All inputs, auth sessions, instruments, and orders are 100% synthetic offline fixtures.",
			"Retail OPS limit modeled at 10 ops/sec shared across place/modify/cancel per account and cross-broker entity; verify exact current SEBI/NSE/BSE/broker limits before non-fixture use.",
			"Upstox sandbox is modeled via offline mock in CI; Zerodha, Groww, and Dhan have no assumed public order sandbox and fail closed with ERR_SANDBOX_UNSUPPORTED.",
			"Persisted timestamps use UTC; exchange session rules and display times use Asia/Kolkata (IST).",
		},
		PrometheusMetricsSample: eng.Metrics().RenderPrometheus(),
	}, nil
}

// RunBenchmark executes a deterministic seeded offline evaluation workload
// and records observed latency percentiles and throughput.
func RunBenchmark(ctx context.Context, fixturesDir string, seed int64, iterations int) (BenchmarkResult, error) {
	now := FixedEvalTime
	eng, err := BuildFixtureEngine(fixturesDir, now, "")
	if err != nil {
		return BenchmarkResult{}, err
	}

	rng := rand.New(rand.NewSource(seed))
	brokers := []struct {
		b    domain.Broker
		acct string
		ip   string
	}{
		{domain.BrokerZerodha, "acct_fix_zerodha_01", "198.51.100.10"},
		{domain.BrokerUpstox, "acct_fix_upstox_01", "198.51.100.11"},
		{domain.BrokerGroww, "acct_fix_groww_01", "198.51.100.12"},
		{domain.BrokerDhan, "acct_fix_dhan_01", "198.51.100.13"},
	}
	actions := domain.ValidActions()

	latUS := make([]float64, iterations)
	totalStart := time.Now()
	for i := 0; i < iterations; i++ {
		pick := brokers[rng.Intn(len(brokers))]
		act := actions[rng.Intn(len(actions))]
		// Distinct synthetic entity per batch of 5 to mix allows and rate-limit denials deterministically.
		entityID := fmt.Sprintf("bench-entity-%04d", i/8)
		ord := BaseValidOrder(now, fmt.Sprintf("bench-%05d", i), pick.b, pick.acct, entityID, pick.ip, act)
		t0 := time.Now()
		_ = eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: false})
		latUS[i] = float64(time.Since(t0).Nanoseconds()) / 1000.0
	}
	totalElapsed := time.Since(totalStart)
	sort.Float64s(latUS)

	pct := func(p float64) float64 {
		if len(latUS) == 0 {
			return 0
		}
		idx := int(math.Ceil(p/100.0*float64(len(latUS)))) - 1
		if idx < 0 {
			idx = 0
		}
		if idx >= len(latUS) {
			idx = len(latUS) - 1
		}
		return math.Round(latUS[idx]*100) / 100
	}

	elapsedMS := math.Round(float64(totalElapsed.Microseconds())/10.0) / 100.0
	ops := 0.0
	if totalElapsed.Seconds() > 0 {
		ops = math.Round((float64(iterations)/totalElapsed.Seconds())*10) / 10
	}

	return BenchmarkResult{
		Seed:            seed,
		Workload:        fmt.Sprintf("%d deterministic synthetic OrderContext evaluations (in-memory rate gate + hash-chained audit log, mixed allow/deny)", iterations),
		Iterations:      iterations,
		ElapsedMS:       elapsedMS,
		ThroughputOPS:   ops,
		P50LatencyUS:    pct(50),
		P95LatencyUS:    pct(95),
		P99LatencyUS:    pct(99),
		MaxLatencyUS:    pct(100),
		Environment:     fmt.Sprintf("%s/%s (%s, CPUs=%d)", runtime.GOOS, runtime.GOARCH, runtime.Version(), runtime.NumCPU()),
		TargetBasisNote: "Observed local offline fixture baseline only; not a production SLA claim.",
	}, nil
}

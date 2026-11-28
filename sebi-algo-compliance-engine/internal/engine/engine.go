// Package engine orchestrates the end-to-end SEBI Retail Algo Compliance Engine
// pipeline: order validation -> kill switch -> effective-dated policy resolution
// -> eligibility/auth/IP/algo/instrument checks -> atomic shared rate gate ->
// sandbox-only dispatch -> immutable hash-chained audit logging -> metrics.
package engine

import (
	"context"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/adapters"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/audit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/killswitch"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/metrics"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sandbox"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sources"
)

// Clock supplies deterministic or wall-clock time.
type Clock func() time.Time

// Options configures the Compliance Engine.
type Options struct {
	Sources            *sources.Register
	Policies           *policy.Store
	Limiter            *ratelimit.Limiter
	KillSwitch         *killswitch.Controller
	AuditLog           *audit.Log
	Dispatcher         *sandbox.Dispatcher
	AuthProvider       adapters.AuthProvider
	InstrumentProvider adapters.InstrumentProvider
	Metrics            *metrics.Registry
	Logger             *slog.Logger
	Clock              Clock
	SourceMaxAge       time.Duration
}

// Engine evaluates OrderContext proposals against effective-dated SEBI/broker
// policies, enforces atomic rate windows and sandbox-only writes, and records
// tamper-evident audit trails.
type Engine struct {
	sources            *sources.Register
	policies           *policy.Store
	limiter            *ratelimit.Limiter
	killSwitch         *killswitch.Controller
	auditLog           *audit.Log
	dispatcher         *sandbox.Dispatcher
	authProvider       adapters.AuthProvider
	instrumentProvider adapters.InstrumentProvider
	metrics            *metrics.Registry
	logger             *slog.Logger
	clock              Clock
	sourceMaxAge       time.Duration
}

// New constructs a validated Engine.
func New(opts Options) (*Engine, error) {
	if opts.Sources == nil {
		return nil, domain.NewError(domain.CodeSourceUnavailable, "source register is required")
	}
	if opts.Policies == nil {
		return nil, domain.NewError(domain.CodePolicyMissing, "policy store is required")
	}
	if opts.Limiter == nil {
		var err error
		opts.Limiter, err = ratelimit.New("")
		if err != nil {
			return nil, err
		}
	}
	if opts.KillSwitch == nil {
		var err error
		opts.KillSwitch, err = killswitch.New("")
		if err != nil {
			return nil, err
		}
	}
	if opts.AuditLog == nil {
		var err error
		opts.AuditLog, err = audit.Open("", false)
		if err != nil {
			return nil, err
		}
	}
	if opts.Dispatcher == nil {
		var err error
		opts.Dispatcher, err = sandbox.NewDispatcher(sandbox.Config{NetworkEnabled: false})
		if err != nil {
			return nil, err
		}
	}
	if opts.Metrics == nil {
		opts.Metrics = metrics.NewRegistry()
	}
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.DiscardHandler)
	}
	if opts.Clock == nil {
		opts.Clock = func() time.Time { return time.Now().UTC() }
	}
	if opts.SourceMaxAge <= 0 {
		opts.SourceMaxAge = 90 * 24 * time.Hour
	}

	return &Engine{
		sources:            opts.Sources,
		policies:           opts.Policies,
		limiter:            opts.Limiter,
		killSwitch:         opts.KillSwitch,
		auditLog:           opts.AuditLog,
		dispatcher:         opts.Dispatcher,
		authProvider:       opts.AuthProvider,
		instrumentProvider: opts.InstrumentProvider,
		metrics:            opts.Metrics,
		logger:             opts.Logger,
		clock:              opts.Clock,
		sourceMaxAge:       opts.SourceMaxAge,
	}, nil
}

// EvaluateRequest wraps an OrderContext with optional sandbox/paper dispatch.
type EvaluateRequest struct {
	Order    domain.OrderContext `json:"order"`
	Dispatch bool                `json:"dispatch"`
}

// Evaluate runs the full compliance pipeline and always persists an immutable
// audit record before returning the ComplianceDecision.
func (e *Engine) Evaluate(ctx context.Context, req EvaluateRequest) domain.ComplianceDecision {
	start := time.Now()
	now := e.clock().UTC()
	order := req.Order

	dec := domain.ComplianceDecision{
		SchemaVersion:  domain.SchemaComplianceDecision,
		DecisionID:     domain.StableID("dec", order.ID, order.CorrelationID, now.Format(time.RFC3339Nano)),
		CorrelationID:  order.CorrelationID,
		OrderID:        order.ID,
		Mode:           order.Mode,
		Broker:         order.Broker,
		Action:         order.Action,
		Verdict:        domain.VerdictDeny, // fail-closed default
		EvaluatedAtUTC: now,
		EvaluatedAtIST: domain.FormatIST(now),
		Redacted:       true,
	}

	var policyAgeSec float64
	addCheck := func(ruleID string, passed bool, code domain.ErrorCode, msg string, srcIDs []string) {
		dec.Checks = append(dec.Checks, domain.CheckResult{
			RuleID:    ruleID,
			Passed:    passed,
			Code:      code,
			Message:   redact.Text(msg),
			SourceIDs: srcIDs,
		})
		if !passed && code != "" && !slices.Contains(dec.ErrorCodes, code) {
			dec.ErrorCodes = append(dec.ErrorCodes, code)
		}
	}

	finalize := func() domain.ComplianceDecision {
		if len(dec.ErrorCodes) == 0 && len(dec.Checks) > 0 {
			dec.Verdict = domain.VerdictAllow
		} else {
			dec.Verdict = domain.VerdictDeny
		}

		// Record immutable audit trail
		rec, err := e.auditLog.Append(domain.AuditRecord{
			TimestampUTC:    now,
			CorrelationID:   dec.CorrelationID,
			EventType:       "compliance_decision",
			Mode:            dec.Mode,
			Broker:          dec.Broker,
			Action:          dec.Action,
			AccountHash:     redact.HashIdentifier("acct", string(order.Broker)+":"+order.AccountRefID),
			EntityHash:      redact.HashIdentifier("entity", order.InvestorEntityID),
			PolicyVersionID: dec.PolicyVersionID,
			PolicyDigest:    dec.PolicyDigest,
			Verdict:         dec.Verdict,
			ErrorCodes:      append([]domain.ErrorCode(nil), dec.ErrorCodes...),
			Summary:         fmt.Sprintf("order=%s verdict=%s checks=%d", order.ID, dec.Verdict, len(dec.Checks)),
		})
		if err != nil {
			// Fail closed if audit log cannot be written!
			dec.Verdict = domain.VerdictDeny
			if !slices.Contains(dec.ErrorCodes, domain.CodeAuditIntegrityFailed) {
				dec.ErrorCodes = append(dec.ErrorCodes, domain.CodeAuditIntegrityFailed)
			}
		} else {
			dec.AuditRecordID = rec.RecordID
			dec.AuditHash = rec.RecordHash
		}

		dur := time.Since(start)
		fresh := e.sources.Freshness(now, e.sourceMaxAge)
		e.metrics.RecordEvaluation(dec.Mode, dec.Broker, dec.Action, dec.Verdict, dec.ErrorCodes, dur)
		e.metrics.SetHealthGauges(fresh.FreshnessRatio, policyAgeSec, e.killSwitch.State().GlobalActive, e.auditLog.Count())

		e.logger.Info("compliance evaluation completed",
			"correlation_id", dec.CorrelationID,
			"mode", dec.Mode,
			"broker", dec.Broker,
			"action", dec.Action,
			"verdict", dec.Verdict,
			"policy_id", dec.PolicyVersionID,
			"error_codes", dec.ErrorCodes,
			"audit_record_id", dec.AuditRecordID,
			"duration_ms", float64(dur.Microseconds())/1000.0,
		)
		return dec
	}

	// 1. Validate OrderContext contract at the service boundary.
	if err := order.Validate(); err != nil {
		addCheck("input.schema_validation", false, domain.CodeOf(err), err.Error(), nil)
		return finalize()
	}
	addCheck("input.schema_validation", true, "", "order_context contract valid", nil)

	// 2. Kill switch check (blocks fixture, paper, sandbox, and live_read_only writes).
	if blocked, reason := e.killSwitch.Check(order); blocked {
		addCheck("control.kill_switch", false, domain.CodeKillSwitchActive, reason, nil)
		return finalize()
	}
	addCheck("control.kill_switch", true, "", "kill switch inactive for scope", nil)

	// 3. Resolve effective-dated policy (fail closed on missing, expired, or stale policy).
	pol, polDigest, err := e.policies.Resolve(order, now)
	if err != nil {
		addCheck("policy.effective_resolution", false, domain.CodeOf(err), err.Error(), nil)
		return finalize()
	}
	dec.PolicyVersionID = pol.ID
	dec.PolicyDigest = polDigest
	policyAgeSec = now.Sub(pol.PublishedAt).Seconds()
	if err := e.sources.ValidateSourceRefs(pol.SourceIDs); err != nil {
		addCheck("policy.source_register_refs", false, domain.CodeSourceUnavailable, err.Error(), pol.SourceIDs)
		return finalize()
	}
	addCheck("policy.effective_resolution", true, "", fmt.Sprintf("active policy %s (%s) resolved", pol.ID, pol.Version), pol.SourceIDs)

	// 4. Mode write boundary & broker capability checks.
	if pol.Rules.DenyLiveReadOnlyWrites && order.Mode == domain.ModeLiveReadOnly {
		addCheck("mode.write_boundary", false, domain.CodeWriteBlockedInMode, "order writes are prohibited in live_read_only mode", pol.SourceIDs)
	} else {
		addCheck("mode.write_boundary", true, "", fmt.Sprintf("mode %s permits compliance evaluation", order.Mode), pol.SourceIDs)
	}

	brokerCaps, err := e.sources.Capabilities(order.Broker)
	if err != nil {
		addCheck("broker.capability_lookup", false, domain.CodeMissingCapability, err.Error(), pol.SourceIDs)
		return finalize()
	}
	if pol.Rules.DenyUnsupportedBrokerSandbox && order.Mode == domain.ModeSandbox && brokerCaps.SandboxOrdersSupported != domain.TriTrue {
		addCheck("broker.sandbox_support", false, domain.CodeSandboxUnsupported,
			fmt.Sprintf("broker %s sandbox_orders_supported=%s; refusing sandbox write", order.Broker, brokerCaps.SandboxOrdersSupported),
			brokerCaps.SourceIDs,
		)
	} else {
		addCheck("broker.sandbox_support", true, "", fmt.Sprintf("broker %s mode %s capability check passed", order.Broker, order.Mode), brokerCaps.SourceIDs)
	}

	// 5. Input staleness check (observed_at vs now).
	if pol.Rules.MaxInputStalenessSeconds > 0 {
		age := now.Sub(order.ObservedAt)
		maxAge := time.Duration(pol.Rules.MaxInputStalenessSeconds) * time.Second
		if age > maxAge || age < -30*time.Second {
			addCheck("input.freshness", false, domain.CodeStaleInput,
				fmt.Sprintf("order observed_at age %s outside freshness bound (%s)", age.Round(time.Second), maxAge),
				pol.SourceIDs,
			)
		} else {
			addCheck("input.freshness", true, "", "order input freshness within bound", pol.SourceIDs)
		}
	}

	// 6. Optional IST exchange session window check.
	if pol.Rules.EnforceISTSessionWindow {
		istHHMM := now.In(domain.IST).Format("15:04")
		if istHHMM < pol.Rules.ISTSessionStartHHMM || istHHMM > pol.Rules.ISTSessionEndHHMM {
			addCheck("session.ist_window", false, domain.CodePermissionDenied,
				fmt.Sprintf("IST time %s outside allowed session window %s-%s", istHHMM, pol.Rules.ISTSessionStartHHMM, pol.Rules.ISTSessionEndHHMM),
				pol.SourceIDs,
			)
		} else {
			addCheck("session.ist_window", true, "", fmt.Sprintf("IST time %s inside session window", istHHMM), pol.SourceIDs)
		}
	}

	// 7. Exchange, segment, derivative universe, and order type eligibility.
	if !slices.Contains(pol.Rules.AllowedExchanges, order.Exchange) {
		addCheck("eligibility.exchange", false, domain.CodeSegmentNotEligible, fmt.Sprintf("exchange %s not allowed by policy", order.Exchange), pol.SourceIDs)
	} else {
		addCheck("eligibility.exchange", true, "", fmt.Sprintf("exchange %s eligible", order.Exchange), pol.SourceIDs)
	}

	segAllowedByPolicy := slices.Contains(pol.Rules.AllowedSegments, order.Segment)
	segAllowedByBroker := slices.Contains(brokerCaps.SupportedSegments, order.Segment)
	if !segAllowedByPolicy {
		addCheck("eligibility.segment", false, domain.CodeSegmentNotEligible, fmt.Sprintf("segment %s not enabled in policy %s", order.Segment, pol.ID), pol.SourceIDs)
	} else if !segAllowedByBroker {
		addCheck("eligibility.segment", false, domain.CodeUnsupportedCapability, fmt.Sprintf("broker %s does not support segment %s in dated capability matrix", order.Broker, order.Segment), brokerCaps.SourceIDs)
	} else if (order.Segment == domain.SegmentOPT || order.Segment == domain.SegmentFUT) &&
		len(pol.Rules.AllowedDerivativesSymbols) > 0 &&
		!slices.Contains(pol.Rules.AllowedDerivativesSymbols, order.Symbol) {
		addCheck("eligibility.segment", false, domain.CodeSegmentNotEligible,
			fmt.Sprintf("derivative symbol %s outside permitted universe %v", order.Symbol, pol.Rules.AllowedDerivativesSymbols),
			pol.SourceIDs,
		)
	} else {
		addCheck("eligibility.segment", true, "", fmt.Sprintf("segment %s eligible for broker %s", order.Segment, order.Broker), brokerCaps.SourceIDs)
	}

	if !slices.Contains(pol.Rules.AllowedOrderTypes, order.OrderType) {
		addCheck("eligibility.order_type", false, domain.CodeOrderTypeNotAllowed, fmt.Sprintf("order_type %s denied by policy", order.OrderType), pol.SourceIDs)
	} else if !slices.Contains(brokerCaps.SupportedOrderTypes, order.OrderType) {
		addCheck("eligibility.order_type", false, domain.CodeUnsupportedCapability, fmt.Sprintf("order_type %s unsupported by broker %s", order.OrderType, order.Broker), brokerCaps.SourceIDs)
	} else {
		addCheck("eligibility.order_type", true, "", fmt.Sprintf("order_type %s allowed", order.OrderType), brokerCaps.SourceIDs)
	}

	// 8. Authentication context (resolve from BAG fixture/adapter if omitted).
	authCtx := order.Auth
	if authCtx == nil && e.authProvider != nil {
		if resolved, aerr := e.authProvider.LookupAuth(ctx, order.AccountRefID); aerr == nil {
			authCtx = resolved
		}
	}
	e.checkAuth(pol, brokerCaps, order, authCtx, now, addCheck)

	// 9. Static IP evidence (fail closed when required or unknown).
	e.checkStaticIP(pol, brokerCaps, order, authCtx, addCheck)

	// 10. Algo tag and exchange registration evidence (fail closed when required).
	hasAlgoReg := strings.TrimSpace(order.AlgoRegistrationID) != ""
	if pol.Rules.RequireAlgoTag && strings.TrimSpace(order.AlgoTag) == "" {
		addCheck("algo.tag_present", false, domain.CodeAlgoTagRequired, "algo_tag is required on all retail algo order proposals", pol.SourceIDs)
	} else {
		addCheck("algo.tag_present", true, "", "algo_tag present", pol.SourceIDs)
	}

	regRequiredByCategory := pol.Rules.RequireAlgoRegistrationForAll ||
		slices.Contains(pol.Rules.RequireAlgoRegForCategories, order.AlgoCategory) ||
		order.AlgoCategory == domain.AlgoCategoryUnknown
	if regRequiredByCategory && !hasAlgoReg {
		addCheck("algo.registration_evidence", false, domain.CodeAlgoRegistrationRequired,
			fmt.Sprintf("algo_registration_id evidence required for algo_category=%s (fail-closed)", order.AlgoCategory),
			pol.SourceIDs,
		)
	} else {
		addCheck("algo.registration_evidence", true, "", "algo registration evidence satisfied for category", pol.SourceIDs)
	}

	// 11. Instrument master contract checks (active status, tick size, lot multiple, max notional).
	inst := order.Instrument
	if inst == nil && e.instrumentProvider != nil {
		if resolved, ierr := e.instrumentProvider.LookupInstrument(ctx, order.InstrumentID); ierr == nil {
			inst = resolved
		}
	}
	e.checkInstrumentAndNotional(pol, order, inst, addCheck)

	// 12. Atomic shared rate gate (per-account + cross-broker entity across place/modify/cancel).
	// Only commit quota consumption if all preceding static checks passed!
	preChecksPassed := len(dec.ErrorCodes) == 0
	rateRes, err := e.limiter.CheckAndReserve(order, pol.Rules.RateWindows, hasAlgoReg, now, preChecksPassed)
	if err != nil {
		addCheck("rate.shared_gate", false, domain.CodeOf(err), err.Error(), pol.SourceIDs)
		return finalize()
	}
	dec.RateWindows = rateRes.Windows
	if !rateRes.Allowed {
		addCheck("rate.shared_gate", false, rateRes.ErrorCode, rateRes.Message, pol.SourceIDs)
	} else {
		addCheck("rate.shared_gate", true, "", "per-account and cross-broker shared rate budgets within limits", pol.SourceIDs)
	}

	// 13. Optional sandbox/paper enforcement ONLY when all compliance checks passed.
	if len(dec.ErrorCodes) == 0 && req.Dispatch {
		disp := e.dispatcher.Dispatch(ctx, order, now)
		dec.SandboxDispatch = &disp
		if !disp.Accepted {
			code := disp.ErrorCode
			if code == "" {
				code = domain.CodeSourceUnavailable
			}
			addCheck("execution.sandbox_dispatch", false, code, disp.Message, brokerCaps.SourceIDs)
		} else {
			addCheck("execution.sandbox_dispatch", true, "", disp.Message, brokerCaps.SourceIDs)
		}
	}

	return finalize()
}

func (e *Engine) checkAuth(
	pol domain.PolicyVersion,
	caps domain.BrokerCapabilities,
	order domain.OrderContext,
	authCtx *domain.AuthContext,
	now time.Time,
	addCheck func(string, bool, domain.ErrorCode, string, []string),
) {
	if !pol.Rules.RequireActiveAuth {
		addCheck("auth.session", true, "", "auth check disabled by policy", pol.SourceIDs)
		return
	}
	if authCtx == nil {
		addCheck("auth.session", false, domain.CodeAuthInvalid, "missing authentication context (fail-closed)", pol.SourceIDs)
		return
	}
	if authCtx.Status != "active" {
		addCheck("auth.session", false, domain.CodeAuthInvalid, fmt.Sprintf("auth session status is %q (require active)", authCtx.Status), pol.SourceIDs)
		return
	}
	if authCtx.ExpiresAt == nil {
		addCheck("auth.session", false, domain.CodeAuthInvalid, "auth token expiry is unknown (fail-closed)", pol.SourceIDs)
		return
	}
	if !now.Before(*authCtx.ExpiresAt) {
		addCheck("auth.session", false, domain.CodeAuthInvalid, fmt.Sprintf("auth token expired at %s", authCtx.ExpiresAt.UTC().Format(time.RFC3339)), pol.SourceIDs)
		return
	}
	if authCtx.Broker != order.Broker {
		addCheck("auth.session", false, domain.CodeAuthInvalid, fmt.Sprintf("auth broker %s does not match order broker %s", authCtx.Broker, order.Broker), pol.SourceIDs)
		return
	}
	if pol.Rules.RequireDailyAuthRefresh && caps.DailyLoginRequired == domain.TriTrue && authCtx.DailyLoginVerified != domain.TriTrue {
		addCheck("auth.daily_login", false, domain.CodeAuthInvalid,
			fmt.Sprintf("daily login verification is %q (require true)", authCtx.DailyLoginVerified),
			caps.SourceIDs,
		)
		return
	}
	if pol.Rules.RequireWriteScope && !slices.Contains(authCtx.Scopes, "orders.write") {
		addCheck("auth.write_scope", false, domain.CodePermissionDenied, "auth token lacks required orders.write scope", pol.SourceIDs)
		return
	}
	addCheck("auth.session", true, "", "active auth session, daily login, and orders.write scope verified", caps.SourceIDs)
}

func (e *Engine) checkStaticIP(
	pol domain.PolicyVersion,
	caps domain.BrokerCapabilities,
	order domain.OrderContext,
	authCtx *domain.AuthContext,
	addCheck func(string, bool, domain.ErrorCode, string, []string),
) {
	needStaticIP := pol.Rules.RequireStaticIP || caps.StaticIPRequiredForOrders == domain.TriTrue
	if !needStaticIP {
		addCheck("network.static_ip", true, "", "static IP not required", pol.SourceIDs)
		return
	}
	if strings.TrimSpace(order.SourceIP) == "" {
		addCheck("network.static_ip", false, domain.CodeStaticIPRequired, "source_ip is required by SEBI/broker static IP policy", caps.SourceIDs)
		return
	}
	if pol.Rules.RequireStaticIPVerified && order.StaticIPVerified != domain.TriTrue {
		addCheck("network.static_ip", false, domain.CodeStaticIPRequired,
			fmt.Sprintf("static_ip_verified is %q (require true; unknown fails closed)", order.StaticIPVerified),
			caps.SourceIDs,
		)
		return
	}
	if authCtx != nil && authCtx.RegisteredStaticIP != "" && authCtx.RegisteredStaticIP != order.SourceIP {
		addCheck("network.static_ip", false, domain.CodeStaticIPMismatch,
			fmt.Sprintf("order source_ip %s does not match broker-registered static IP %s",
				redact.MaskIP(order.SourceIP), redact.MaskIP(authCtx.RegisteredStaticIP)),
			caps.SourceIDs,
		)
		return
	}
	addCheck("network.static_ip", true, "", fmt.Sprintf("verified static IP %s matches registration", redact.MaskIP(order.SourceIP)), caps.SourceIDs)
}

func (e *Engine) checkInstrumentAndNotional(
	pol domain.PolicyVersion,
	order domain.OrderContext,
	inst *domain.InstrumentSpec,
	addCheck func(string, bool, domain.ErrorCode, string, []string),
) {
	if pol.Rules.EnforceTickAndLotValidation {
		if inst == nil {
			addCheck("instrument.master_lookup", false, domain.CodeSourceUnavailable,
				fmt.Sprintf("instrument %q unavailable in instrument master (fail-closed)", order.InstrumentID),
				pol.SourceIDs,
			)
		} else {
			if inst.Active != domain.TriTrue {
				addCheck("instrument.active", false, domain.CodeInstrumentInactive,
					fmt.Sprintf("instrument %s active=%s (fail-closed)", inst.Symbol, inst.Active),
					pol.SourceIDs,
				)
			} else {
				addCheck("instrument.active", true, "", fmt.Sprintf("instrument %s active", inst.Symbol), pol.SourceIDs)
			}
			if inst.LotUnits > 0 && order.Quantity%inst.LotUnits != 0 {
				addCheck("instrument.lot_size", false, domain.CodeLotSizeInvalid,
					fmt.Sprintf("quantity %d is not a multiple of lot_units %d", order.Quantity, inst.LotUnits),
					pol.SourceIDs,
				)
			} else {
				addCheck("instrument.lot_size", true, "", fmt.Sprintf("quantity %d valid for lot_units %d", order.Quantity, inst.LotUnits), pol.SourceIDs)
			}
			if order.PricePaise != nil && inst.TickSizePaise > 0 && int64(*order.PricePaise)%int64(inst.TickSizePaise) != 0 {
				addCheck("instrument.tick_size", false, domain.CodePriceTickInvalid,
					fmt.Sprintf("price %s INR is not a multiple of tick_size %s INR", order.PricePaise.FormatINR(), inst.TickSizePaise.FormatINR()),
					pol.SourceIDs,
				)
			} else {
				addCheck("instrument.tick_size", true, "", "price tick increment valid", pol.SourceIDs)
			}
		}
	}

	if pol.Rules.MaxSingleOrderNotionalPaise != nil {
		notional := order.EffectiveNotionalPaise()
		if notional == nil {
			// Unknown notional on a MARKET order without estimate fails closed when notional cap is enforced.
			addCheck("risk.max_notional", false, domain.CodeInvalidInput,
				"unable to compute exact order notional (provide price_paise or estimated_notional_paise)",
				pol.SourceIDs,
			)
		} else if *notional > *pol.Rules.MaxSingleOrderNotionalPaise {
			addCheck("risk.max_notional", false, domain.CodePermissionDenied,
				fmt.Sprintf("order notional %s INR exceeds max single-order ceiling %s INR",
					notional.FormatINR(), pol.Rules.MaxSingleOrderNotionalPaise.FormatINR()),
				pol.SourceIDs,
			)
		} else {
			addCheck("risk.max_notional", true, "",
				fmt.Sprintf("order notional %s INR within ceiling %s INR",
					notional.FormatINR(), pol.Rules.MaxSingleOrderNotionalPaise.FormatINR()),
				pol.SourceIDs,
			)
		}
	}
}

// HealthStatus summarizes operational health for /healthz and CLI diagnostics.
type HealthStatus struct {
	Status          string                   `json:"status"` // healthy | degraded
	CheckedAtUTC    time.Time                `json:"checked_at_utc"`
	CheckedAtIST    string                   `json:"checked_at_ist"`
	PoliciesLoaded  int                      `json:"policies_loaded"`
	SourceFreshness sources.FreshnessSummary `json:"source_freshness"`
	KillSwitch      domain.KillSwitchState   `json:"kill_switch"`
	AuditIntegrity  audit.VerificationReport `json:"audit_integrity"`
}

// Health evaluates operational readiness and audit integrity.
func (e *Engine) Health() HealthStatus {
	now := e.clock().UTC()
	fresh := e.sources.Freshness(now, e.sourceMaxAge)
	auditRep, _ := e.auditLog.Verify(now)
	ks := e.killSwitch.State()
	policiesCount := len(e.policies.List())

	status := "healthy"
	if !auditRep.Valid || policiesCount == 0 || fresh.FreshnessRatio < 1.0 {
		status = "degraded"
	}
	e.metrics.SetHealthGauges(fresh.FreshnessRatio, 0, ks.GlobalActive, e.auditLog.Count())

	return HealthStatus{
		Status:          status,
		CheckedAtUTC:    now,
		CheckedAtIST:    domain.FormatIST(now),
		PoliciesLoaded:  policiesCount,
		SourceFreshness: fresh,
		KillSwitch:      ks,
		AuditIntegrity:  auditRep,
	}
}

// KillSwitch exposes the kill-switch controller for administrative actions (with audit logging).
func (e *Engine) SetGlobalKillSwitch(active bool, reason, actor, correlationID string) (domain.KillSwitchState, error) {
	now := e.clock().UTC()
	var (
		st  domain.KillSwitchState
		err error
	)
	if active {
		st, err = e.killSwitch.ActivateGlobal(reason, actor, now)
	} else {
		st, err = e.killSwitch.DeactivateGlobal(reason, actor, now)
	}
	if err != nil {
		return domain.KillSwitchState{}, err
	}
	_, _ = e.auditLog.Append(domain.AuditRecord{
		TimestampUTC:  now,
		CorrelationID: correlationID,
		EventType:     "kill_switch_change",
		Summary:       fmt.Sprintf("global_active=%t actor=%s reason=%s", active, redact.Text(actor), redact.Text(reason)),
	})
	fresh := e.sources.Freshness(now, e.sourceMaxAge)
	e.metrics.SetHealthGauges(fresh.FreshnessRatio, 0, st.GlobalActive, e.auditLog.Count())
	return st, nil
}

// Sources returns the source register.
func (e *Engine) Sources() *sources.Register { return e.sources }

// Policies returns the policy store.
func (e *Engine) Policies() *policy.Store { return e.policies }

// AuditLog returns the immutable audit log.
func (e *Engine) AuditLog() *audit.Log { return e.auditLog }

// Metrics returns the Prometheus metrics registry.
func (e *Engine) Metrics() *metrics.Registry { return e.metrics }

// Limiter returns the atomic rate limiter.
func (e *Engine) Limiter() *ratelimit.Limiter { return e.limiter }

// KillSwitchController returns the kill-switch controller.
func (e *Engine) KillSwitchController() *killswitch.Controller { return e.killSwitch }

package policy

import (
	"fmt"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
)

// ReviewChange compares a baseline PolicyVersion against a candidate PolicyVersion
// and produces a structured compliance review report highlighting risk-increasing
// or regulatory-boundary changes (M5).
func ReviewChange(baseline, candidate domain.PolicyVersion, now time.Time) (domain.PolicyReviewReport, error) {
	baseDigest, err := baseline.CanonicalDigest()
	if err != nil {
		return domain.PolicyReviewReport{}, err
	}
	candDigest, err := candidate.CanonicalDigest()
	if err != nil {
		return domain.PolicyReviewReport{}, err
	}

	var changes []domain.PolicyChangeItem
	add := func(path, change, severity string, oldV, newV any, rationale string) {
		changes = append(changes, domain.PolicyChangeItem{
			Path:      path,
			Change:    change,
			Severity:  severity,
			OldValue:  oldV,
			NewValue:  newV,
			Rationale: rationale,
		})
	}

	// Effective dates
	if !baseline.EffectiveFrom.Equal(candidate.EffectiveFrom) {
		add("effective_from", "modified", "low",
			baseline.EffectiveFrom.UTC().Format(time.RFC3339),
			candidate.EffectiveFrom.UTC().Format(time.RFC3339),
			"Policy activation timestamp changed",
		)
	}
	oldExp := formatOptionalTime(baseline.EffectiveUntil)
	newExp := formatOptionalTime(candidate.EffectiveUntil)
	if oldExp != newExp {
		sev := "medium"
		if candidate.EffectiveUntil == nil {
			sev = "high"
		}
		add("effective_until", "modified", sev, oldExp, newExp, "Policy expiration boundary changed; removing expiry weakens fail-closed freshness guarantees")
	}

	// Boolean security controls (loosening = high, tightening = low)
	compareBoolControl := func(path string, oldB, newB bool, desc string) {
		if oldB == newB {
			return
		}
		sev := "low"
		rationale := desc + " tightened"
		if oldB && !newB {
			sev = "high"
			rationale = desc + " LOOSENED — requires compliance review"
		}
		add(path, "modified", sev, oldB, newB, rationale)
	}
	compareBoolControl("rules.require_active_auth", baseline.Rules.RequireActiveAuth, candidate.Rules.RequireActiveAuth, "Active auth requirement")
	compareBoolControl("rules.require_daily_auth_refresh", baseline.Rules.RequireDailyAuthRefresh, candidate.Rules.RequireDailyAuthRefresh, "Daily auth refresh requirement")
	compareBoolControl("rules.require_write_scope", baseline.Rules.RequireWriteScope, candidate.Rules.RequireWriteScope, "Write scope requirement")
	compareBoolControl("rules.require_static_ip", baseline.Rules.RequireStaticIP, candidate.Rules.RequireStaticIP, "Static IP requirement")
	compareBoolControl("rules.require_static_ip_verified", baseline.Rules.RequireStaticIPVerified, candidate.Rules.RequireStaticIPVerified, "Verified static IP requirement")
	compareBoolControl("rules.require_algo_tag", baseline.Rules.RequireAlgoTag, candidate.Rules.RequireAlgoTag, "Algo tag requirement")
	compareBoolControl("rules.require_algo_registration_for_all", baseline.Rules.RequireAlgoRegistrationForAll, candidate.Rules.RequireAlgoRegistrationForAll, "Universal algo registration requirement")
	compareBoolControl("rules.enforce_tick_and_lot_validation", baseline.Rules.EnforceTickAndLotValidation, candidate.Rules.EnforceTickAndLotValidation, "Tick/lot validation")
	compareBoolControl("rules.deny_live_read_only_writes", baseline.Rules.DenyLiveReadOnlyWrites, candidate.Rules.DenyLiveReadOnlyWrites, "live_read_only write block")
	compareBoolControl("rules.deny_unsupported_broker_sandbox", baseline.Rules.DenyUnsupportedBrokerSandbox, candidate.Rules.DenyUnsupportedBrokerSandbox, "Unsupported broker sandbox block")
	compareBoolControl("rules.enforce_ist_session_window", baseline.Rules.EnforceISTSessionWindow, candidate.Rules.EnforceISTSessionWindow, "IST session window check")

	// Segments and order types
	diffSet("rules.allowed_segments", toStrings(baseline.Rules.AllowedSegments), toStrings(candidate.Rules.AllowedSegments), &changes, "Expanding trading segments increases derivatives/market exposure", "Restricting trading segments")
	diffSet("rules.allowed_order_types", toStrings(baseline.Rules.AllowedOrderTypes), toStrings(candidate.Rules.AllowedOrderTypes), &changes, "Expanding allowed order types", "Restricting allowed order types")
	diffSet("rules.require_algo_reg_for_categories", toStrings(baseline.Rules.RequireAlgoRegForCategories), toStrings(candidate.Rules.RequireAlgoRegForCategories), &changes, "Adding algo category to registration list (tightening)", "Removing algo category from registration list (loosening)")

	// Max single order notional
	oldNotional := formatOptionalPaise(baseline.Rules.MaxSingleOrderNotionalPaise)
	newNotional := formatOptionalPaise(candidate.Rules.MaxSingleOrderNotionalPaise)
	if oldNotional != newNotional {
		sev := "medium"
		if candidate.Rules.MaxSingleOrderNotionalPaise == nil ||
			(baseline.Rules.MaxSingleOrderNotionalPaise != nil && *candidate.Rules.MaxSingleOrderNotionalPaise > *baseline.Rules.MaxSingleOrderNotionalPaise) {
			sev = "high"
		}
		add("rules.max_single_order_notional_paise", "modified", sev, oldNotional, newNotional, "Single-order notional ceiling changed")
	}

	// Staleness window
	if baseline.Rules.MaxInputStalenessSeconds != candidate.Rules.MaxInputStalenessSeconds {
		sev := "low"
		if candidate.Rules.MaxInputStalenessSeconds > baseline.Rules.MaxInputStalenessSeconds {
			sev = "medium"
		}
		add("rules.max_input_staleness_seconds", "modified", sev,
			baseline.Rules.MaxInputStalenessSeconds, candidate.Rules.MaxInputStalenessSeconds,
			"Input freshness staleness window changed",
		)
	}

	// Rate windows
	baseWin := indexWindows(baseline.Rules.RateWindows)
	candWin := indexWindows(candidate.Rules.RateWindows)
	allWinNames := unionKeys(baseWin, candWin)
	for _, wn := range allWinNames {
		bw, okB := baseWin[wn]
		cw, okC := candWin[wn]
		switch {
		case !okB && okC:
			add("rules.rate_windows."+wn, "added", "medium", nil, cw, "New rate window added")
		case okB && !okC:
			add("rules.rate_windows."+wn, "removed", "high", bw, nil, "Rate window removed — weakens OPS throttle")
		default:
			if bw.PerAccountLimitOps != cw.PerAccountLimitOps {
				sev := "low"
				if cw.PerAccountLimitOps > bw.PerAccountLimitOps {
					sev = "high"
				}
				add("rules.rate_windows."+wn+".per_account_limit_ops", "modified", sev,
					bw.PerAccountLimitOps, cw.PerAccountLimitOps,
					"Per-account OPS limit changed",
				)
			}
			if bw.CrossBrokerEntityLimitOps != cw.CrossBrokerEntityLimitOps {
				sev := "low"
				if cw.CrossBrokerEntityLimitOps > bw.CrossBrokerEntityLimitOps {
					sev = "high"
				}
				add("rules.rate_windows."+wn+".cross_broker_entity_limit_ops", "modified", sev,
					bw.CrossBrokerEntityLimitOps, cw.CrossBrokerEntityLimitOps,
					"Cross-broker aggregate OPS limit changed",
				)
			}
			oldReg := formatOptionalInt(bw.RequireAlgoRegAboveOps)
			newReg := formatOptionalInt(cw.RequireAlgoRegAboveOps)
			if oldReg != newReg {
				sev := "low"
				if cw.RequireAlgoRegAboveOps == nil || (bw.RequireAlgoRegAboveOps != nil && *cw.RequireAlgoRegAboveOps > *bw.RequireAlgoRegAboveOps) {
					sev = "high"
				}
				add("rules.rate_windows."+wn+".require_algo_reg_above_ops", "modified", sev,
					oldReg, newReg, "OPS threshold requiring exchange algo registration changed",
				)
			}
			oldActs := strings.Join(toStrings(bw.SharedActions), ",")
			newActs := strings.Join(toStrings(cw.SharedActions), ",")
			if oldActs != newActs {
				add("rules.rate_windows."+wn+".shared_actions", "modified", "high",
					oldActs, newActs, "Actions sharing the rate budget changed (place/modify/cancel must share applicable budget)",
				)
			}
		}
	}

	highest := "none"
	for _, ch := range changes {
		if severityRank(ch.Severity) > severityRank(highest) {
			highest = ch.Severity
		}
	}
	requiresSignoff := highest == "high" || highest == "medium"

	summary := fmt.Sprintf(
		"Compared %s -> %s: %d change(s), highest_severity=%s, compliance_signoff_required=%t",
		baseline.ID, candidate.ID, len(changes), highest, requiresSignoff,
	)

	return domain.PolicyReviewReport{
		SchemaVersion:             domain.SchemaPolicyReview,
		ReviewID:                  domain.StableID("rev", baseline.ID, baseDigest, candidate.ID, candDigest),
		GeneratedAtUTC:            now.UTC(),
		BaselinePolicyID:          baseline.ID,
		BaselineDigest:            baseDigest,
		CandidatePolicyID:         candidate.ID,
		CandidateDigest:           candDigest,
		RequiresComplianceSignoff: requiresSignoff,
		HighestSeverity:           highest,
		Changes:                   changes,
		Summary:                   summary,
	}, nil
}

func severityRank(s string) int {
	switch s {
	case "high":
		return 3
	case "medium":
		return 2
	case "low":
		return 1
	default:
		return 0
	}
}

func diffSet(path string, oldS, newS []string, out *[]domain.PolicyChangeItem, addRationale, remRationale string) {
	for _, item := range newS {
		if !slices.Contains(oldS, item) {
			sev := "high"
			if strings.Contains(path, "require_algo_reg") {
				sev = "low"
			}
			*out = append(*out, domain.PolicyChangeItem{
				Path:      path,
				Change:    "added",
				Severity:  sev,
				NewValue:  item,
				Rationale: addRationale,
			})
		}
	}
	for _, item := range oldS {
		if !slices.Contains(newS, item) {
			sev := "low"
			if strings.Contains(path, "require_algo_reg") {
				sev = "high"
			}
			*out = append(*out, domain.PolicyChangeItem{
				Path:      path,
				Change:    "removed",
				Severity:  sev,
				OldValue:  item,
				Rationale: remRationale,
			})
		}
	}
}

func toStrings[T ~string](in []T) []string {
	out := make([]string, len(in))
	for i, v := range in {
		out[i] = string(v)
	}
	sort.Strings(out)
	return out
}

func indexWindows(ws []domain.RatePolicySpec) map[string]domain.RatePolicySpec {
	m := make(map[string]domain.RatePolicySpec, len(ws))
	for _, w := range ws {
		m[w.WindowName] = w
	}
	return m
}

func unionKeys(a, b map[string]domain.RatePolicySpec) []string {
	seen := make(map[string]struct{}, len(a)+len(b))
	for k := range a {
		seen[k] = struct{}{}
	}
	for k := range b {
		seen[k] = struct{}{}
	}
	keys := make([]string, 0, len(seen))
	for k := range seen {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func formatOptionalTime(t *time.Time) string {
	if t == nil {
		return "none"
	}
	return t.UTC().Format(time.RFC3339)
}

func formatOptionalPaise(p *domain.Paise) string {
	if p == nil {
		return "none"
	}
	return p.FormatINR() + " INR"
}

func formatOptionalInt(v *int) string {
	if v == nil {
		return "none"
	}
	return fmt.Sprintf("%d", *v)
}

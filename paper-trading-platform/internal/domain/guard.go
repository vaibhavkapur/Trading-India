package domain

import (
	"fmt"
	"os"
	"sort"
	"strings"
)

// ForbiddenLiveEnvVars lists environment variables that indicate live broker execution credentials.
// The paper trading platform MUST fail closed if any of these are populated.
var ForbiddenLiveEnvVars = []string{
	"KITE_API_KEY",
	"KITE_API_SECRET",
	"KITE_ACCESS_TOKEN",
	"ZERODHA_API_KEY",
	"ZERODHA_API_SECRET",
	"ZERODHA_ACCESS_TOKEN",
	"UPSTOX_API_SECRET",
	"UPSTOX_ACCESS_TOKEN",
	"UPSTOX_LIVE_TOKEN",
	"DHAN_ACCESS_TOKEN",
	"DHAN_CLIENT_ID",
	"GROWW_API_KEY",
	"GROWW_API_SECRET",
	"GROWW_ACCESS_TOKEN",
	"BROKER_ORDER_TOKEN",
	"BROKER_LIVE_KEY",
	"LIVE_EXECUTION_ENABLED",
}

// ForbiddenLivePrefixes catches any ad-hoc live broker execution secret variables.
var ForbiddenLivePrefixes = []string{
	"LIVE_BROKER_",
	"PROD_BROKER_",
	"REAL_ORDER_",
}

// CredentialGuardResult summarizes the credential isolation audit (never contains secret values).
type CredentialGuardResult struct {
	Passed                bool     `json:"passed"`
	CheckedVariablesCount int      `json:"checked_variables_count"`
	DetectedViolations    []string `json:"detected_violations"`
	Mode                  string   `json:"mode"`
	LiveExecutionIsolated bool     `json:"live_execution_isolated"`
}

// CheckNoLiveCredentials inspects an environment map (e.g. from os.Environ()) and fails closed
// if any live broker execution credential variable is present and non-empty.
func CheckNoLiveCredentials(env map[string]string, mode TradingMode) (CredentialGuardResult, error) {
	res := CredentialGuardResult{
		Passed:                true,
		CheckedVariablesCount: len(ForbiddenLiveEnvVars),
		DetectedViolations:    []string{},
		Mode:                  string(mode),
		LiveExecutionIsolated: true,
	}

	forbiddenSet := make(map[string]struct{}, len(ForbiddenLiveEnvVars))
	for _, k := range ForbiddenLiveEnvVars {
		forbiddenSet[k] = struct{}{}
	}

	var violations []string
	for k, v := range env {
		upper := strings.ToUpper(strings.TrimSpace(k))
		if strings.TrimSpace(v) == "" {
			continue
		}
		if _, banned := forbiddenSet[upper]; banned {
			violations = append(violations, upper)
			continue
		}
		for _, prefix := range ForbiddenLivePrefixes {
			if strings.HasPrefix(upper, prefix) {
				violations = append(violations, upper)
				break
			}
		}
	}

	sort.Strings(violations)
	if len(violations) > 0 {
		res.Passed = false
		res.LiveExecutionIsolated = false
		res.DetectedViolations = violations
		return res, NewError(
			ErrCodeForbiddenLiveCredential,
			fmt.Sprintf("live broker execution credentials detected in environment (%s); refusing to start paper trading engine", strings.Join(violations, ", ")),
			map[string]string{"violation_count": fmt.Sprintf("%d", len(violations))},
		)
	}
	return res, nil
}

// CurrentEnvMap converts os.Environ() into a key->value map.
func CurrentEnvMap() map[string]string {
	out := make(map[string]string)
	for _, kv := range os.Environ() {
		parts := strings.SplitN(kv, "=", 2)
		if len(parts) == 2 {
			out[parts[0]] = parts[1]
		}
	}
	return out
}

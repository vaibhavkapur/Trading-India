// Package ratelimit implements M3 atomic per-account and cross-broker
// shared rate windows for place/modify/cancel operations.
package ratelimit

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
)

type bucketKey struct {
	WindowName string `json:"window_name"`
	ScopeType  string `json:"scope_type"`
	ScopeHash  string `json:"scope_hash"`
	Slot       int64  `json:"slot"`
}

type persistedState struct {
	SchemaVersion string           `json:"schema_version"`
	UpdatedAtUTC  time.Time        `json:"updated_at_utc"`
	Counts        map[string]int   `json:"counts"`
	Expiries      map[string]int64 `json:"expiries_unix_ms"`
}

// Limiter enforces atomic shared rate limits across per-account and
// cross-broker investor-entity scopes, preventing cross-broker limit evasion.
type Limiter struct {
	mu        sync.Mutex
	counts    map[string]int
	expiries  map[string]int64
	statePath string
}

// New creates a Limiter. When statePath is non-empty, active window counts are
// loaded on boot and persisted atomically across restarts.
func New(statePath string) (*Limiter, error) {
	l := &Limiter{
		counts:    make(map[string]int),
		expiries:  make(map[string]int64),
		statePath: statePath,
	}
	if statePath != "" {
		if err := l.loadLocked(); err != nil {
			return nil, err
		}
	}
	return l, nil
}

// EvaluationResult reports the atomic rate-gate outcome and window snapshots.
type EvaluationResult struct {
	Allowed                bool
	ErrorCode              domain.ErrorCode
	Message                string
	AlgoRegRequiredByRate  bool
	AlgoRegThresholdWindow string
	Windows                []domain.RateWindow
}

// CheckAndReserve atomically inspects every applicable RatePolicySpec for both
// per-account (broker + account_ref_id) and cross-broker (investor_entity_id)
// scopes. If the operation exceeds any limit OR crosses a registration-required
// threshold without algo registration evidence, NO counts are incremented.
// When commit is false, it performs a dry-run check without mutating counters.
func (l *Limiter) CheckAndReserve(
	order domain.OrderContext,
	specs []domain.RatePolicySpec,
	hasAlgoRegistration bool,
	now time.Time,
	commit bool,
) (EvaluationResult, error) {
	l.mu.Lock()
	defer l.mu.Unlock()

	nowMS := now.UTC().UnixMilli()
	l.pruneExpiredLocked(nowMS)

	acctHash := redact.HashIdentifier("acct", string(order.Broker)+":"+order.AccountRefID)
	entityHash := redact.HashIdentifier("entity", order.InvestorEntityID)

	type candidate struct {
		key      string
		expiryMS int64
		window   domain.RateWindow
		isCross  bool
		regAbove *int
		nextUsed int
	}

	var candidates []candidate
	var firstCode domain.ErrorCode
	var firstMsg string
	regRequired := false
	regWindow := ""

	for _, spec := range specs {
		if !slices.Contains(spec.SharedActions, order.Action) {
			continue
		}
		durMS := spec.WindowDurationMS
		slot := nowMS / durMS
		winStart := time.UnixMilli(slot * durMS).UTC()
		winEnd := time.UnixMilli((slot + 1) * durMS).UTC()
		expiryMS := (slot + 1) * durMS

		// 1) Per-account window (broker + account)
		acctKey := fmt.Sprintf("%s|per_account|%s|%d", spec.WindowName, acctHash, slot)
		acctUsed := l.counts[acctKey]
		acctNext := acctUsed + 1
		acctExceeded := acctNext > spec.PerAccountLimitOps
		acctWin := domain.RateWindow{
			SchemaVersion:    domain.SchemaRateWindow,
			ID:               domain.StableID("rw", acctKey),
			WindowName:       spec.WindowName,
			ScopeType:        "per_account",
			ScopeKeyHash:     acctHash,
			WindowDurationMS: durMS,
			LimitOps:         spec.PerAccountLimitOps,
			UsedOps:          acctUsed,
			RemainingOps:     maxInt(0, spec.PerAccountLimitOps-acctUsed),
			SharedActions:    append([]domain.OrderAction(nil), spec.SharedActions...),
			WindowStartUTC:   winStart,
			WindowEndUTC:     winEnd,
			Exceeded:         acctExceeded,
		}
		candidates = append(candidates, candidate{
			key:      acctKey,
			expiryMS: expiryMS,
			window:   acctWin,
			isCross:  false,
			regAbove: spec.RequireAlgoRegAboveOps,
			nextUsed: acctNext,
		})

		// 2) Cross-broker entity aggregate window (prevents splitting orders across brokers)
		entKey := fmt.Sprintf("%s|cross_broker_entity|%s|%d", spec.WindowName, entityHash, slot)
		entUsed := l.counts[entKey]
		entNext := entUsed + 1
		entExceeded := entNext > spec.CrossBrokerEntityLimitOps
		entWin := domain.RateWindow{
			SchemaVersion:    domain.SchemaRateWindow,
			ID:               domain.StableID("rw", entKey),
			WindowName:       spec.WindowName,
			ScopeType:        "cross_broker_entity",
			ScopeKeyHash:     entityHash,
			WindowDurationMS: durMS,
			LimitOps:         spec.CrossBrokerEntityLimitOps,
			UsedOps:          entUsed,
			RemainingOps:     maxInt(0, spec.CrossBrokerEntityLimitOps-entUsed),
			SharedActions:    append([]domain.OrderAction(nil), spec.SharedActions...),
			WindowStartUTC:   winStart,
			WindowEndUTC:     winEnd,
			Exceeded:         entExceeded,
		}
		candidates = append(candidates, candidate{
			key:      entKey,
			expiryMS: expiryMS,
			window:   entWin,
			isCross:  true,
			regAbove: spec.RequireAlgoRegAboveOps,
			nextUsed: entNext,
		})
	}

	// Evaluate limits & dynamic registration thresholds atomically before any write.
	for _, c := range candidates {
		if c.window.Exceeded && firstCode == "" {
			if c.isCross {
				firstCode = domain.CodeCrossBrokerLimitExceeded
				firstMsg = fmt.Sprintf(
					"cross-broker entity rate limit exceeded on window %q (%d/%d ops used across shared place/modify/cancel budget)",
					c.window.WindowName, c.window.UsedOps, c.window.LimitOps,
				)
			} else {
				firstCode = domain.CodeRateLimitExceeded
				firstMsg = fmt.Sprintf(
					"per-account rate limit exceeded on window %q (%d/%d ops used across shared place/modify/cancel budget)",
					c.window.WindowName, c.window.UsedOps, c.window.LimitOps,
				)
			}
		}
		if c.regAbove != nil && c.nextUsed > *c.regAbove && !hasAlgoRegistration {
			regRequired = true
			if regWindow == "" {
				regWindow = c.window.WindowName
			}
		}
	}

	// If rate limit exceeded, deny without mutating counters.
	if firstCode != "" {
		windows := make([]domain.RateWindow, 0, len(candidates))
		for _, c := range candidates {
			windows = append(windows, c.window)
		}
		return EvaluationResult{
			Allowed:   false,
			ErrorCode: firstCode,
			Message:   firstMsg,
			Windows:   windows,
		}, nil
	}

	// If crossing algo registration threshold without registration evidence, deny fail-closed without mutating counters.
	if regRequired {
		windows := make([]domain.RateWindow, 0, len(candidates))
		for _, c := range candidates {
			windows = append(windows, c.window)
		}
		return EvaluationResult{
			Allowed:                false,
			ErrorCode:              domain.CodeAlgoRegistrationRequired,
			Message:                fmt.Sprintf("order rate crosses registration threshold on window %q without algo_registration_id evidence", regWindow),
			AlgoRegRequiredByRate:  true,
			AlgoRegThresholdWindow: regWindow,
			Windows:                windows,
		}, nil
	}

	// All windows passed — atomically commit counters if requested.
	windows := make([]domain.RateWindow, 0, len(candidates))
	for _, c := range candidates {
		w := c.window
		if commit {
			l.counts[c.key] = c.nextUsed
			l.expiries[c.key] = c.expiryMS
			w.UsedOps = c.nextUsed
			w.RemainingOps = maxInt(0, w.LimitOps-c.nextUsed)
		}
		windows = append(windows, w)
	}

	if commit && l.statePath != "" {
		if err := l.persistLocked(now); err != nil {
			// Roll back in-memory mutation if durable persistence fails (fail-closed).
			for _, c := range candidates {
				if l.counts[c.key] > 1 {
					l.counts[c.key]--
				} else {
					delete(l.counts, c.key)
					delete(l.expiries, c.key)
				}
			}
			return EvaluationResult{}, err
		}
	}

	return EvaluationResult{
		Allowed: true,
		Windows: windows,
	}, nil
}

// Reset clears all in-memory and persisted window counters (used for local reset/tests).
func (l *Limiter) Reset() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.counts = make(map[string]int)
	l.expiries = make(map[string]int64)
	if l.statePath != "" {
		if err := os.Remove(l.statePath); err != nil && !os.IsNotExist(err) {
			return domain.WrapError(domain.CodeSourceUnavailable, err, "remove rate state file")
		}
	}
	return nil
}

func (l *Limiter) pruneExpiredLocked(nowMS int64) {
	for k, exp := range l.expiries {
		if nowMS >= exp {
			delete(l.counts, k)
			delete(l.expiries, k)
		}
	}
}

func (l *Limiter) loadLocked() error {
	raw, err := os.ReadFile(l.statePath)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "read rate state %s", l.statePath)
	}
	var st persistedState
	if err := json.Unmarshal(raw, &st); err != nil {
		return domain.WrapError(domain.CodeInvalidInput, err, "decode rate state %s", l.statePath)
	}
	if st.Counts != nil {
		l.counts = st.Counts
	}
	if st.Expiries != nil {
		l.expiries = st.Expiries
	}
	return nil
}

func (l *Limiter) persistLocked(now time.Time) error {
	if err := os.MkdirAll(filepath.Dir(l.statePath), 0o755); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "create state dir")
	}
	st := persistedState{
		SchemaVersion: "sace.rate_state/v1",
		UpdatedAtUTC:  now.UTC(),
		Counts:        l.counts,
		Expiries:      l.expiries,
	}
	data, err := json.MarshalIndent(st, "", "  ")
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "marshal rate state")
	}
	tmp := l.statePath + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "write temp rate state")
	}
	if err := os.Rename(tmp, l.statePath); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "atomic rename rate state")
	}
	return nil
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

// Package fault implements deterministic fault injection plans for strategy and gateway resilience testing.
package fault

import (
	"encoding/json"
	"fmt"
	"os"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// Kind enumerates supported deterministic fault actions.
type Kind string

const (
	KindDrop          Kind = "drop"
	KindDelay         Kind = "delay"
	KindDuplicate     Kind = "duplicate"
	KindDisconnectGap Kind = "disconnect_gap"
)

// Rule targets a specific recording ordinal (and optional source/instrument filter) to inject a fault.
type Rule struct {
	ID            string `json:"id"`
	Kind          Kind   `json:"kind"`
	TargetOrdinal uint64 `json:"target_ordinal"`
	Source        string `json:"source,omitempty"`
	Instrument    string `json:"instrument,omitempty"`
	DelayMS       int64  `json:"delay_ms,omitempty"`
	EmitGap       bool   `json:"emit_gap,omitempty"`
	Details       string `json:"details,omitempty"`
}

// Plan is a versioned collection of deterministic fault injection rules.
type Plan struct {
	SchemaVersion string `json:"schema_version"`
	PlanID        string `json:"plan_id"`
	Seed          int64  `json:"seed"`
	Rules         []Rule `json:"rules"`
}

// LoadPlan loads and validates a FaultPlan JSON file.
func LoadPlan(path string) (Plan, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return Plan{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to read fault plan", err)
	}
	var p Plan
	if err := json.Unmarshal(raw, &p); err != nil {
		return Plan{}, domain.WrapError(domain.ErrInvalidInput, "malformed fault plan JSON", err)
	}
	if err := p.Validate(); err != nil {
		return Plan{}, err
	}
	return p, nil
}

// Validate checks schema version and rule invariants.
func (p Plan) Validate() error {
	if p.SchemaVersion != domain.SchemaFaultPlanV1 {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("unsupported fault plan schema_version %q", p.SchemaVersion))
	}
	if p.PlanID == "" {
		return domain.NewError(domain.ErrInvalidInput, "fault plan_id is required")
	}
	for i, r := range p.Rules {
		if r.ID == "" || r.TargetOrdinal == 0 {
			return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("fault rule %d requires id and target_ordinal >= 1", i))
		}
		switch r.Kind {
		case KindDrop, KindDuplicate, KindDisconnectGap:
		case KindDelay:
			if r.DelayMS <= 0 {
				return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("delay fault rule %q requires delay_ms > 0", r.ID))
			}
		default:
			return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("unknown fault kind %q", r.Kind))
		}
	}
	return nil
}

// Match returns all fault rules applying to ev, preserving rule order.
func (p Plan) Match(ev domain.RecordedEvent) []Rule {
	if len(p.Rules) == 0 {
		return nil
	}
	var matched []Rule
	for _, r := range p.Rules {
		if r.TargetOrdinal != ev.Ordinal {
			continue
		}
		if r.Source != "" && r.Source != ev.Source {
			continue
		}
		if r.Instrument != "" && r.Instrument != ev.Instrument {
			continue
		}
		matched = append(matched, r)
	}
	return matched
}

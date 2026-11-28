// Package sources implements the M1 source register for SEBI circulars,
// exchange implementation notices, and per-broker capability matrices.
package sources

import (
	"encoding/json"
	"os"
	"slices"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
)

// FreshnessSummary reports source register coverage and freshness health.
type FreshnessSummary struct {
	RegisterID     string   `json:"register_id"`
	TotalSources   int      `json:"total_sources"`
	FreshSources   int      `json:"fresh_sources"`
	StaleSourceIDs []string `json:"stale_source_ids,omitempty"`
	FreshnessRatio float64  `json:"freshness_ratio"`
	BrokersCovered int      `json:"brokers_covered"`
}

// Register provides validated read access to regulatory sources and broker capabilities.
type Register struct {
	data         domain.SourceRegister
	sourcesByID  map[string]domain.SourceRecord
	capsByBroker map[domain.Broker]domain.BrokerCapabilities
}

// LoadFromFile loads and validates a versioned SourceRegister JSON fixture.
func LoadFromFile(path string) (*Register, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, domain.WrapError(domain.CodeSourceUnavailable, err, "read source register %s", path)
	}
	var reg domain.SourceRegister
	if err := json.Unmarshal(raw, &reg); err != nil {
		return nil, domain.WrapError(domain.CodeInvalidInput, err, "decode source register %s", path)
	}
	return New(reg)
}

// New validates and indexes a SourceRegister.
func New(reg domain.SourceRegister) (*Register, error) {
	if err := reg.Validate(); err != nil {
		return nil, err
	}
	byID := make(map[string]domain.SourceRecord, len(reg.Sources))
	for _, s := range reg.Sources {
		byID[s.ID] = s
	}
	byBroker := make(map[domain.Broker]domain.BrokerCapabilities, len(reg.Capabilities))
	for _, c := range reg.Capabilities {
		byBroker[c.Broker] = c
	}
	return &Register{
		data:         reg,
		sourcesByID:  byID,
		capsByBroker: byBroker,
	}, nil
}

// Raw returns a copy of the underlying SourceRegister.
func (r *Register) Raw() domain.SourceRegister {
	return r.data
}

// Source returns a regulatory or broker SourceRecord by ID.
func (r *Register) Source(id string) (domain.SourceRecord, bool) {
	s, ok := r.sourcesByID[id]
	return s, ok
}

// Capabilities returns the dated capability record for a broker.
func (r *Register) Capabilities(broker domain.Broker) (domain.BrokerCapabilities, error) {
	c, ok := r.capsByBroker[broker]
	if !ok {
		return domain.BrokerCapabilities{}, domain.NewError(
			domain.CodeMissingCapability,
			"no broker capability entry registered for %q", broker,
		)
	}
	return c, nil
}

// SupportsSegment reports whether the broker supports the requested segment.
func (r *Register) SupportsSegment(broker domain.Broker, seg domain.Segment) (bool, error) {
	c, err := r.Capabilities(broker)
	if err != nil {
		return false, err
	}
	return slices.Contains(c.SupportedSegments, seg), nil
}

// SupportsOrderType reports whether the broker supports the requested order type.
func (r *Register) SupportsOrderType(broker domain.Broker, ot domain.OrderType) (bool, error) {
	c, err := r.Capabilities(broker)
	if err != nil {
		return false, err
	}
	return slices.Contains(c.SupportedOrderTypes, ot), nil
}

// ValidateSourceRefs verifies that every source_id referenced by a policy exists in the register.
func (r *Register) ValidateSourceRefs(sourceIDs []string) error {
	for _, id := range sourceIDs {
		if _, ok := r.sourcesByID[id]; !ok {
			return domain.NewError(domain.CodeSourceUnavailable, "policy references unknown source_id %q", id)
		}
	}
	return nil
}

// Freshness computes the ratio of sources verified within maxAge of now.
func (r *Register) Freshness(now time.Time, maxAge time.Duration) FreshnessSummary {
	total := len(r.data.Sources)
	fresh := 0
	var stale []string
	for _, s := range r.data.Sources {
		if maxAge <= 0 || now.Sub(s.LastVerifiedAt) <= maxAge {
			fresh++
		} else {
			stale = append(stale, s.ID)
		}
	}
	ratio := 0.0
	if total > 0 {
		ratio = float64(fresh) / float64(total)
	}
	return FreshnessSummary{
		RegisterID:     r.data.RegisterID,
		TotalSources:   total,
		FreshSources:   fresh,
		StaleSourceIDs: stale,
		FreshnessRatio: ratio,
		BrokersCovered: len(r.capsByBroker),
	}
}

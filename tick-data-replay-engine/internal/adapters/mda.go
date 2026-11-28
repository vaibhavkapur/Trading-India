// Package adapters bridges prerequisite fixture contracts (market-data-aggregator and
// instrument-master-service) and defines fail-closed capability guards for optional integrations.
package adapters

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// InstrumentMapping mirrors mda.instrument_map/v1 and instrument-master-service effective-dated rows.
type InstrumentMapping struct {
	Source     string `json:"source"`
	Key        string `json:"key"`
	Instrument string `json:"instrument"`
	ValidFrom  string `json:"valid_from"`
	ValidUntil string `json:"valid_until"`
	TickPaise  int64  `json:"tick_paise,omitempty"`
	LotShares  int64  `json:"lot_shares,omitempty"`
}

// InstrumentRegistry holds versioned, effective-dated instrument mappings.
type InstrumentRegistry struct {
	SchemaVersion string              `json:"schema_version"`
	Mappings      []InstrumentMapping `json:"mappings"`
}

// LoadInstrumentRegistry loads and validates a fixture instrument registry JSON file.
func LoadInstrumentRegistry(path string) (InstrumentRegistry, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return InstrumentRegistry{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to read instrument registry", err)
	}
	var reg InstrumentRegistry
	if err := json.Unmarshal(raw, &reg); err != nil {
		return InstrumentRegistry{}, domain.WrapError(domain.ErrInvalidInput, "malformed instrument registry JSON", err)
	}
	if err := reg.Validate(); err != nil {
		return InstrumentRegistry{}, err
	}
	return reg, nil
}

// Validate checks schema version, date ranges, canonical instrument IDs, and non-overlapping mappings.
func (r InstrumentRegistry) Validate() error {
	if r.SchemaVersion != domain.SchemaMDAMapV1 || len(r.Mappings) == 0 {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("unsupported or empty instrument registry %q", r.SchemaVersion))
	}
	for i, m := range r.Mappings {
		if m.Source == "" || m.Key == "" || !domain.ValidInstrumentID(m.Instrument) {
			return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid instrument mapping at index %d", i))
		}
		if !domain.ValidEffectiveDate(m.ValidFrom) || !domain.ValidEffectiveDate(m.ValidUntil) || m.ValidFrom >= m.ValidUntil {
			return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid effective date range at index %d", i))
		}
		for _, prior := range r.Mappings[:i] {
			if prior.Source == m.Source && prior.Key == m.Key && prior.ValidFrom < m.ValidUntil && m.ValidFrom < prior.ValidUntil {
				return domain.NewError(domain.ErrInvalidInput, "overlapping effective-dated instrument mappings")
			}
		}
	}
	return nil
}

// Resolve checks whether an instrument is active on the given IST effective date for source.
func (r InstrumentRegistry) Resolve(source, instrument, effectiveDate string) (InstrumentMapping, bool) {
	for _, m := range r.Mappings {
		if m.Source == source && m.Instrument == instrument && m.ValidFrom <= effectiveDate && effectiveDate < m.ValidUntil {
			return m, true
		}
	}
	return InstrumentMapping{}, false
}

// MDAEvent mirrors mda.market_event/v1 produced by trading-india/market-data-aggregator.
type MDAEvent struct {
	SchemaVersion string        `json:"schema_version"`
	ID            string        `json:"id"`
	Mode          string        `json:"mode"`
	Source        string        `json:"source"`
	Instrument    string        `json:"instrument"`
	EffectiveDate string        `json:"mapping_effective_date"`
	Received      time.Time     `json:"receive_ts"`
	Ingested      time.Time     `json:"ingest_ts"`
	Sequence      *uint64       `json:"sequence"`
	BidPaise      *int64        `json:"bid_paise"`
	AskPaise      *int64        `json:"ask_paise"`
	ProviderKey   string        `json:"provider_key"`
	Product       string        `json:"product"`
	LastPaise     int64         `json:"last_paise"`
	ExchangeTS    *time.Time    `json:"exchange_ts"`
	LastTradeTS   *time.Time    `json:"last_trade_ts"`
	ProviderTS    *time.Time    `json:"provider_ts"`
	Depth         *domain.Depth `json:"depth"`
}

// ConvertMDAEvent adapts a validated mda.market_event/v1 payload into a canonical RecordedEvent.
// Optional timestamps and sequence numbers are preserved faithfully and never invented.
func ConvertMDAEvent(ev MDAEvent, ordinal uint64, reg *InstrumentRegistry, prov domain.Provenance) (domain.RecordedEvent, error) {
	if ev.SchemaVersion != domain.SchemaMDAEventV1 {
		return domain.RecordedEvent{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("expected %s, got %q", domain.SchemaMDAEventV1, ev.SchemaVersion))
	}
	if ev.LastPaise <= 0 {
		return domain.RecordedEvent{}, domain.NewError(domain.ErrInvalidInput, "mda event last_paise must be positive")
	}
	mode := domain.ExecutionMode(ev.Mode)
	if !domain.ValidExecutionMode(mode) {
		return domain.RecordedEvent{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("unsupported mda mode %q", ev.Mode))
	}
	if reg != nil {
		if _, ok := reg.Resolve(ev.Source, ev.Instrument, ev.EffectiveDate); !ok {
			return domain.RecordedEvent{}, domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("instrument %s not active for %s on %s", ev.Instrument, ev.Source, ev.EffectiveDate))
		}
	}
	// Preserve exchange/observation timestamp precedence without fabricating one if all absent.
	var eventTS *time.Time
	for _, ts := range []*time.Time{ev.ExchangeTS, ev.ProviderTS, ev.LastTradeTS} {
		if ts != nil && !ts.IsZero() {
			eventTS = domain.PtrTime(*ts)
			break
		}
	}
	kind := domain.KindQuote
	if ev.Depth != nil && (len(ev.Depth.Bids) > 0 || len(ev.Depth.Asks) > 0) {
		kind = domain.KindDepth
	}
	p := prov
	if p.SourceSchemaVersion == "" {
		p.SourceSchemaVersion = ev.SchemaVersion
	}
	last := ev.LastPaise
	rec := domain.RecordedEvent{
		SchemaVersion: domain.SchemaEventV1,
		Ordinal:       ordinal,
		EventTS:       eventTS,
		ReceiveTS:     ev.Received.UTC(),
		IngestTS:      ev.Ingested.UTC(),
		SourceSeq:     ev.Sequence,
		Source:        strings.ToLower(ev.Source),
		Instrument:    ev.Instrument,
		EffectiveDate: ev.EffectiveDate,
		ExecutionMode: mode,
		Kind:          kind,
		Provenance:    p,
		Payload: &domain.MarketPayload{
			Currency:  "INR",
			PriceUnit: "paise",
			QtyUnit:   "shares",
			LastPaise: &last,
			BidPaise:  ev.BidPaise,
			AskPaise:  ev.AskPaise,
			Depth:     ev.Depth,
		},
	}
	if err := rec.Validate(false); err != nil {
		return domain.RecordedEvent{}, err
	}
	return rec, nil
}
